"""ERP Phase 6: financial statements, AR/AP aging and sales / purchase analysis.

All GL figures are computed from posted journal lines (status posted or reversed; a
reversal is its own posted entry, so both sides are counted) filtered by entry date.
There are no year-end closing entries: the Balance Sheet rolls income/expense from
before the fiscal year into Retained Earnings and shows the current year as Net Income.

Branches (Phase 1 part 2d): every report takes the request ``BranchScope`` (one branch, the
user's allowed set, or all branches for ``branches:all``) and filters journal lines by
``journal_lines.branch_id`` and documents by their ``branch_id``. The GL engine refuses any
journal that does not balance per branch (inter-branch transfer receipts and cross-branch
manual journals post through Inter-branch Clearing 1495), so a single branch's trial
balance balances. **v1 reports branch P&L only: the balance sheet is
consolidated** and is refused (422) unless 'All branches' is selected (which needs
``branches:all``) or the company has a single branch (then that branch is the whole
company). Payloads carry ``branch_scope`` so the UI can label them.
"""

import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    AccountType,
    ExpenseStatus,
    JournalStatus,
    PurchaseReturnStatus,
    SalesInvoiceStatus,
    SalesReturnStatus,
    VendorBillStatus,
)
from app.models.accounting import Account, FiscalYear, JournalEntry, JournalLine
from app.models.branch import Branch
from app.models.catalogue import InventoryItem
from app.models.payables import (
    Expense,
    PurchaseReturn,
    PurchaseReturnLine,
    VendorBill,
    VendorPayment,
    VendorPaymentAllocation,
)
from app.models.sales import SalesInvoice, SalesInvoiceLine, SalesReturn, SalesReturnLine
from app.models.shipment import Recipient
from app.schemas.financial_reports import (
    AccountLedgerOut,
    AgingDocument,
    AgingReportOut,
    AgingRow,
    BalanceSheetOut,
    LedgerLine,
    ProfitAndLossOut,
    PurchasesByVendorRow,
    SalesByCustomerRow,
    SalesByItemRow,
    StatementLine,
    StatementSection,
    TrialBalanceLine,
    TrialBalanceOut,
)
from app.services.accounting_service import bootstrap_accounting_defaults, quantize_money
from app.services.branch_guard import describe_scope

ZERO = Decimal("0")
POSTED_JOURNAL = (JournalStatus.POSTED.value, JournalStatus.REVERSED.value)
LIVE_INVOICE = (
    SalesInvoiceStatus.POSTED.value,
    SalesInvoiceStatus.PARTIALLY_PAID.value,
    SalesInvoiceStatus.PAID.value,
)
LIVE_BILL = (
    VendorBillStatus.POSTED.value,
    VendorBillStatus.PARTIALLY_PAID.value,
    VendorBillStatus.PAID.value,
)
BALANCE_SHEET_CONSOLIDATED = (
    "The balance sheet is consolidated (all branches) in v1; select 'All branches' to view it"
)
CREDIT_NORMAL_TYPES = {
    AccountType.LIABILITY.value,
    AccountType.EQUITY.value,
    AccountType.INCOME.value,
}


def _q(v: Decimal | int | None) -> Decimal:
    return quantize_money(Decimal(v or 0))


def _check_range(start: date, end: date) -> None:
    if start > end:
        raise ValidationDomainError("Start date must be on or before end date")


def _movements(
    db: Session, *, start: date | None, end: date, scope: BranchScope
) -> dict[uuid.UUID, tuple[Decimal, Decimal]]:
    """Sum of (debit, credit) per account for posted journal lines of the scope's branches
    dated within [start, end]."""
    stmt = (
        select(
            JournalLine.account_id,
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
        .where(JournalEntry.status.in_(POSTED_JOURNAL), JournalEntry.entry_date <= end)
        .group_by(JournalLine.account_id)
    )
    stmt = scope.filter(stmt, JournalLine.branch_id)
    if start is not None:
        stmt = stmt.where(JournalEntry.entry_date >= start)
    return {aid: (_q(d), _q(c)) for aid, d, c in db.execute(stmt).tuples().all()}


def _natural(acc: Account, debit: Decimal, credit: Decimal) -> Decimal:
    """Balance in the account type's natural sign (assets/expenses debit, others credit)."""
    if acc.account_type in CREDIT_NORMAL_TYPES:
        return _q(credit - debit)
    return _q(debit - credit)


def _accounts(db: Session) -> list[Account]:
    bootstrap_accounting_defaults(db)
    return list(db.scalars(select(Account).order_by(Account.code)).all())


def _fiscal_year_start(db: Session, as_of: date) -> date:
    fy = db.scalar(
        select(FiscalYear).where(FiscalYear.start_date <= as_of, FiscalYear.end_date >= as_of)
    )
    return fy.start_date if fy is not None else date(as_of.year, 1, 1)


def _net_income(
    accounts: list[Account], mv: dict[uuid.UUID, tuple[Decimal, Decimal]]
) -> Decimal:
    total = ZERO
    for acc in accounts:
        d, c = mv.get(acc.id, (ZERO, ZERO))
        if acc.account_type == AccountType.INCOME.value:
            total += c - d
        elif acc.account_type in (AccountType.COGS.value, AccountType.EXPENSE.value):
            total -= d - c
    return _q(total)


# ------------------------------------------------------------------ statements


def profit_and_loss(
    db: Session, start: date, end: date, *, scope: BranchScope
) -> ProfitAndLossOut:
    _check_range(start, end)
    accounts = _accounts(db)
    mv = _movements(db, start=start, end=end, scope=scope)
    groups: dict[str, list[StatementLine]] = defaultdict(list)
    for acc in accounts:
        if acc.id not in mv:
            continue
        d, c = mv[acc.id]
        if acc.account_type == AccountType.INCOME.value:
            key = "other_income" if acc.account_subtype == AccountSubtype.OTHER_INCOME.value else (
                "income"
            )
        elif acc.account_type == AccountType.COGS.value:
            key = "cogs"
        elif acc.account_type == AccountType.EXPENSE.value:
            key = "expenses"
        else:
            continue
        amount = _natural(acc, d, c)
        if amount == ZERO:
            continue
        groups[key].append(
            StatementLine(
                account_id=acc.id, code=acc.code, name=acc.name,
                account_subtype=acc.account_subtype, amount=amount,
            )
        )

    def total(key: str) -> Decimal:
        return _q(sum((ln.amount for ln in groups[key]), ZERO))

    titles = {
        "income": "Income",
        "cogs": "Cost of Goods Sold",
        "expenses": "Expenses",
        "other_income": "Other Income / (Expense)",
    }
    sections = [
        StatementSection(key=k, title=t, lines=groups[k], total=total(k))
        for k, t in titles.items()
    ]
    income, cogs, expenses, other = (total(k) for k in titles)
    gross = _q(income - cogs)
    operating = _q(gross - expenses)
    return ProfitAndLossOut(
        start_date=start,
        end_date=end,
        sections=sections,
        total_income=income,
        total_cogs=cogs,
        gross_profit=gross,
        total_expenses=expenses,
        operating_profit=operating,
        total_other_income=other,
        net_income=_q(operating + other),
        branch_scope=describe_scope(db, scope),
    )


def balance_sheet(db: Session, as_of: date, *, scope: BranchScope) -> BalanceSheetOut:
    """Consolidated balance sheet: only under 'All branches', or for a single-branch company
    (422 otherwise)."""
    if not scope.is_all and (db.scalar(select(func.count(Branch.id))) or 0) > 1:
        raise ValidationDomainError(BALANCE_SHEET_CONSOLIDATED)
    accounts = _accounts(db)
    mv = _movements(db, start=None, end=as_of, scope=scope)
    fy_start = _fiscal_year_start(db, as_of)
    before_fy = _movements(
        db, start=None, end=date.fromordinal(fy_start.toordinal() - 1), scope=scope
    )
    prior_earnings = _net_income(accounts, before_fy)
    current_earnings = _q(_net_income(accounts, mv) - prior_earnings)

    groups: dict[str, list[StatementLine]] = defaultdict(list)
    re_line: StatementLine | None = None
    for acc in accounts:
        if acc.account_type not in (
            AccountType.ASSET.value, AccountType.LIABILITY.value, AccountType.EQUITY.value
        ):
            continue
        d, c = mv.get(acc.id, (ZERO, ZERO))
        amount = _natural(acc, d, c)
        line = StatementLine(
            account_id=acc.id, code=acc.code, name=acc.name,
            account_subtype=acc.account_subtype, amount=amount,
        )
        if acc.account_subtype == AccountSubtype.RETAINED_EARNINGS.value and re_line is None:
            re_line = line
            line.amount = _q(amount + prior_earnings)
            groups["equity"].append(line)
            continue
        if amount == ZERO:
            continue
        groups[acc.account_type].append(line)
    if re_line is None and prior_earnings != ZERO:
        groups["equity"].append(StatementLine(name="Retained Earnings", amount=prior_earnings))
    if re_line is not None and re_line.amount == ZERO:
        groups["equity"].remove(re_line)
    groups["equity"].append(
        StatementLine(name="Net Income (current year)", amount=current_earnings)
    )

    def total(key: str) -> Decimal:
        return _q(sum((ln.amount for ln in groups[key]), ZERO))

    assets, liabilities, equity = total("asset"), total("liability"), total("equity")
    return BalanceSheetOut(
        as_of=as_of,
        fiscal_year_start=fy_start,
        sections=[
            StatementSection(key="assets", title="Assets", lines=groups["asset"], total=assets),
            StatementSection(
                key="liabilities", title="Liabilities", lines=groups["liability"],
                total=liabilities,
            ),
            StatementSection(key="equity", title="Equity", lines=groups["equity"], total=equity),
        ],
        total_assets=assets,
        total_liabilities=liabilities,
        total_equity=equity,
        total_liabilities_and_equity=_q(liabilities + equity),
        is_balanced=assets == _q(liabilities + equity),
        branch_scope=describe_scope(db, scope),
    )


def trial_balance(db: Session, as_of: date, *, scope: BranchScope) -> TrialBalanceOut:
    """Trial balance of the scope's journal lines; balances per branch as well."""
    accounts = _accounts(db)
    mv = _movements(db, start=None, end=as_of, scope=scope)
    lines: list[TrialBalanceLine] = []
    for acc in accounts:
        d, c = mv.get(acc.id, (ZERO, ZERO))
        net = _q(d - c)
        if net == ZERO:
            continue
        lines.append(
            TrialBalanceLine(
                account_id=acc.id, code=acc.code, name=acc.name,
                account_type=acc.account_type,
                debit=net if net > ZERO else ZERO,
                credit=-net if net < ZERO else ZERO,
            )
        )
    td = _q(sum((ln.debit for ln in lines), ZERO))
    tc = _q(sum((ln.credit for ln in lines), ZERO))
    return TrialBalanceOut(
        as_of=as_of, lines=lines, total_debit=td, total_credit=tc, is_balanced=td == tc,
        branch_scope=describe_scope(db, scope),
    )


def account_ledger(
    db: Session, account_id: uuid.UUID, start: date, end: date, *, scope: BranchScope
) -> AccountLedgerOut:
    _check_range(start, end)
    bootstrap_accounting_defaults(db)
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError("Account not found")
    debit_normal = acc.normal_balance == "debit"
    before = _movements(
        db, start=None, end=date.fromordinal(start.toordinal() - 1), scope=scope
    )
    od, oc = before.get(acc.id, (ZERO, ZERO))
    balance = _q(od - oc if debit_normal else oc - od)
    opening = balance
    rows = db.execute(
        scope.filter(
            select(JournalLine, JournalEntry)
            .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
            .where(
                JournalLine.account_id == acc.id,
                JournalEntry.status.in_(POSTED_JOURNAL),
                JournalEntry.entry_date >= start,
                JournalEntry.entry_date <= end,
            )
            .order_by(JournalEntry.entry_date, JournalEntry.entry_number, JournalLine.line_no),
            JournalLine.branch_id,
        )
    ).tuples().all()
    lines: list[LedgerLine] = []
    td = tc = ZERO
    for ln, je in rows:
        balance = _q(balance + (ln.debit - ln.credit if debit_normal else ln.credit - ln.debit))
        td += ln.debit
        tc += ln.credit
        lines.append(
            LedgerLine(
                journal_entry_id=je.id, entry_number=je.entry_number, entry_date=je.entry_date,
                source_type=je.source_type, source_reference=je.source_reference, memo=je.memo,
                description=ln.description, debit=ln.debit, credit=ln.credit, balance=balance,
            )
        )
    return AccountLedgerOut(
        account_id=acc.id, code=acc.code, name=acc.name, normal_balance=acc.normal_balance,
        start_date=start, end_date=end, opening_balance=opening, total_debit=_q(td),
        total_credit=_q(tc), closing_balance=balance, lines=lines,
        branch_scope=describe_scope(db, scope),
    )


# ----------------------------------------------------------------------- aging

BUCKETS = ("current", "days_1_30", "days_31_60", "days_61_90", "days_over_90")


def _bucket(days: int) -> str:
    if days <= 0:
        return "current"
    if days <= 30:
        return "days_1_30"
    if days <= 60:
        return "days_31_60"
    if days <= 90:
        return "days_61_90"
    return "days_over_90"


def _empty_row(pid: uuid.UUID, name: str) -> dict[str, Any]:
    row: dict[str, Any] = {b: ZERO for b in BUCKETS}
    row.update(party_id=pid, party_name=name, unapplied_credits=ZERO, documents=[])
    return row


def _row_for(
    rows: dict[uuid.UUID, dict[str, Any]], pid: uuid.UUID, names: dict[uuid.UUID, str]
) -> dict[str, Any]:
    if pid not in rows:
        rows[pid] = _empty_row(pid, names.get(pid, "?"))
    return rows[pid]


def _finish_aging(
    db: Session,
    kind: str,
    as_of: date,
    rows: dict[uuid.UUID, dict[str, Any]],
    gl_balance: Decimal,
    scope: BranchScope,
) -> AgingReportOut:
    out_rows: list[AgingRow] = []
    totals = _empty_row(uuid.UUID(int=0), "Total")
    for r in sorted(rows.values(), key=lambda x: str(x["party_name"]).lower()):
        r["total"] = _q(sum((r[b] for b in BUCKETS), ZERO) - r["unapplied_credits"])
        for k in (*BUCKETS, "unapplied_credits"):
            r[k] = _q(r[k])
            totals[k] += r[k]
        r["documents"].sort(key=lambda d: (d.due_date or d.document_date))
        out_rows.append(AgingRow.model_validate(r))
    totals["total"] = _q(sum((totals[b] for b in BUCKETS), ZERO) - totals["unapplied_credits"])
    totals["documents"] = []
    total_row = AgingRow.model_validate(
        {k: (_q(v) if isinstance(v, Decimal) else v) for k, v in totals.items()}
    )
    gl = _q(gl_balance)
    return AgingReportOut(
        kind=kind, as_of=as_of, rows=out_rows, totals=total_row,
        control_account_balance=gl, ties_to_gl=total_row.total == gl,
        branch_scope=describe_scope(db, scope),
    )


def _control_balance(db: Session, subtype: str, scope: BranchScope) -> Decimal:
    """Control-account balance (natural sign) of the scope's branches: the accounts' running
    balance under 'All branches', else the sum of the branches' posted journal lines."""
    if scope.is_all:
        return _q(
            db.scalar(
                select(func.coalesce(func.sum(Account.current_balance), 0)).where(
                    Account.account_subtype == subtype
                )
            )
        )
    debit, credit = db.execute(
        scope.filter(
            select(
                func.coalesce(func.sum(JournalLine.debit), 0),
                func.coalesce(func.sum(JournalLine.credit), 0),
            )
            .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
            .join(Account, Account.id == JournalLine.account_id)
            .where(
                Account.account_subtype == subtype,
                JournalEntry.status.in_(POSTED_JOURNAL),
            ),
            JournalLine.branch_id,
        )
    ).one()
    if subtype == AccountSubtype.ACCOUNTS_PAYABLE.value:
        return _q(Decimal(credit) - Decimal(debit))
    return _q(Decimal(debit) - Decimal(credit))


def receivables_aging(db: Session, as_of: date, *, scope: BranchScope) -> AgingReportOut:
    """Open customer balances (current state) of the scope's branches, bucketed by days past
    due at ``as_of``; tied to the AR lines of the same branches."""
    bootstrap_accounting_defaults(db)
    names = dict(db.execute(select(Recipient.id, Recipient.name)).tuples().all())
    rows: dict[uuid.UUID, dict[str, Any]] = {}
    for inv in db.scalars(
        scope.filter(
            select(SalesInvoice).where(SalesInvoice.status.in_(LIVE_INVOICE)),
            SalesInvoice.branch_id,
        )
    ):
        bal = _q(inv.total - inv.amount_paid - inv.amount_credited)
        if bal <= ZERO:
            continue
        days = (as_of - inv.due_date).days
        b = _bucket(days)
        row = _row_for(rows, inv.customer_id, names)
        row[b] += bal
        row["documents"].append(
            AgingDocument(
                document_id=inv.id, document_number=inv.invoice_number, document_type="invoice",
                document_date=inv.invoice_date, due_date=inv.due_date,
                days_past_due=max(days, 0), bucket=b, balance=bal,
            )
        )
    for ret in db.scalars(
        scope.filter(
            select(SalesReturn).where(SalesReturn.status == SalesReturnStatus.POSTED.value),
            SalesReturn.branch_id,
        )
    ):
        credit = _q(ret.total_amount - ret.credit_applied_to_invoice)
        if credit <= ZERO:
            continue
        row = _row_for(rows, ret.customer_id, names)
        row["unapplied_credits"] += credit
        row["documents"].append(
            AgingDocument(
                document_id=ret.id, document_number=ret.return_number, document_type="credit",
                document_date=ret.return_date, due_date=None, days_past_due=0,
                bucket="credit", balance=-credit,
            )
        )
    return _finish_aging(
        db,
        "receivables",
        as_of,
        rows,
        _control_balance(db, AccountSubtype.ACCOUNTS_RECEIVABLE.value, scope),
        scope,
    )


def payables_aging(db: Session, as_of: date, *, scope: BranchScope) -> AgingReportOut:
    """Open vendor balances of the scope's branches; tied to the AP lines of those branches."""
    bootstrap_accounting_defaults(db)
    names = dict(db.execute(select(Recipient.id, Recipient.name)).tuples().all())
    rows: dict[uuid.UUID, dict[str, Any]] = {}
    for bill in db.scalars(
        scope.filter(
            select(VendorBill).where(VendorBill.status.in_(LIVE_BILL)), VendorBill.branch_id
        )
    ):
        bal = _q(bill.total - bill.amount_paid - bill.amount_credited)
        if bal <= ZERO:
            continue
        days = (as_of - bill.due_date).days
        b = _bucket(days)
        row = _row_for(rows, bill.vendor_id, names)
        row[b] += bal
        row["documents"].append(
            AgingDocument(
                document_id=bill.id, document_number=bill.bill_number, document_type="bill",
                document_date=bill.bill_date, due_date=bill.due_date,
                days_past_due=max(days, 0), bucket=b, balance=bal,
            )
        )
    credits = db.execute(
        scope.filter(
            select(PurchaseReturn, func.sum(PurchaseReturnLine.line_total))
            .join(PurchaseReturnLine, PurchaseReturnLine.purchase_return_id == PurchaseReturn.id)
            .where(
                PurchaseReturn.status == PurchaseReturnStatus.POSTED.value,
                PurchaseReturn.vendor_bill_id.is_(None),
                PurchaseReturnLine.credit_target == "ap",
            )
            .group_by(PurchaseReturn.id),
            PurchaseReturn.branch_id,
        )
    ).tuples().all()
    for ret, amount in credits:
        credit = _q(amount)
        if credit <= ZERO:
            continue
        row = _row_for(rows, ret.vendor_id, names)
        row["unapplied_credits"] += credit
        row["documents"].append(
            AgingDocument(
                document_id=ret.id, document_number=ret.return_number, document_type="credit",
                document_date=ret.return_date, due_date=None, days_past_due=0,
                bucket="credit", balance=-credit,
            )
        )
    return _finish_aging(
        db,
        "payables",
        as_of,
        rows,
        _control_balance(db, AccountSubtype.ACCOUNTS_PAYABLE.value, scope),
        scope,
    )


# -------------------------------------------------------------- sales/purchases


def _margin(profit: Decimal, sales: Decimal) -> Decimal | None:
    if sales == ZERO:
        return None
    return (profit / sales * 100).quantize(Decimal("0.01"))


def sales_by_customer(
    db: Session, start: date, end: date, *, scope: BranchScope
) -> list[SalesByCustomerRow]:
    _check_range(start, end)
    names = dict(db.execute(select(Recipient.id, Recipient.name)).tuples().all())
    agg: dict[uuid.UUID, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "sales": ZERO, "returns": ZERO, "cogs": ZERO}
    )
    for cid, cnt, total, cogs in db.execute(
        select(
            SalesInvoice.customer_id, func.count(SalesInvoice.id),
            func.coalesce(func.sum(SalesInvoice.total), 0),
            func.coalesce(func.sum(SalesInvoice.total_cogs), 0),
        )
        .where(
            SalesInvoice.status.in_(LIVE_INVOICE),
            SalesInvoice.invoice_date >= start, SalesInvoice.invoice_date <= end,
            scope.clause(SalesInvoice.branch_id),
        )
        .group_by(SalesInvoice.customer_id)
    ).tuples().all():
        a = agg[cid]
        a["count"], a["sales"], a["cogs"] = cnt, _q(total), _q(cogs)
    for cid, ret_total, ret_cogs in db.execute(
        select(
            SalesReturn.customer_id,
            func.coalesce(func.sum(SalesReturnLine.line_total), 0),
            func.coalesce(func.sum(SalesReturnLine.cogs_total), 0),
        )
        .join(SalesReturnLine, SalesReturnLine.sales_return_id == SalesReturn.id)
        .where(
            SalesReturn.status == SalesReturnStatus.POSTED.value,
            SalesReturn.return_date >= start, SalesReturn.return_date <= end,
            scope.clause(SalesReturn.branch_id),
        )
        .group_by(SalesReturn.customer_id)
    ).tuples().all():
        a = agg[cid]
        a["returns"] = _q(ret_total)
        a["cogs"] = _q(a["cogs"] - _q(ret_cogs))
    rows = []
    for cid, a in agg.items():
        net = _q(a["sales"] - a["returns"])
        gp = _q(net - a["cogs"])
        rows.append(
            SalesByCustomerRow(
                customer_id=cid, customer_name=names.get(cid, "?"), invoice_count=a["count"],
                gross_sales=a["sales"], returns=a["returns"], net_sales=net, cogs=a["cogs"],
                gross_profit=gp, margin_percent=_margin(gp, net),
            )
        )
    return sorted(rows, key=lambda r: r.net_sales, reverse=True)


def sales_by_item(
    db: Session, start: date, end: date, *, scope: BranchScope
) -> list[SalesByItemRow]:
    _check_range(start, end)
    items = {
        i.id: (i.sku, i.name)
        for i in db.scalars(select(InventoryItem)).all()
    }
    agg: dict[uuid.UUID, dict[str, Decimal]] = defaultdict(
        lambda: {"qty": ZERO, "rqty": ZERO, "sales": ZERO, "returns": ZERO, "cogs": ZERO}
    )
    for iid, qty, total, cogs in db.execute(
        select(
            SalesInvoiceLine.item_id,
            func.coalesce(func.sum(SalesInvoiceLine.quantity), 0),
            func.coalesce(func.sum(SalesInvoiceLine.line_total), 0),
            func.coalesce(func.sum(SalesInvoiceLine.cogs_total), 0),
        )
        .join(SalesInvoice, SalesInvoiceLine.invoice_id == SalesInvoice.id)
        .where(
            SalesInvoice.status.in_(LIVE_INVOICE),
            SalesInvoice.invoice_date >= start, SalesInvoice.invoice_date <= end,
            scope.clause(SalesInvoice.branch_id),
        )
        .group_by(SalesInvoiceLine.item_id)
    ).tuples().all():
        a = agg[iid]
        a["qty"], a["sales"], a["cogs"] = Decimal(qty), _q(total), _q(cogs)
    for iid, qty, total, cogs in db.execute(
        select(
            SalesReturnLine.item_id,
            func.coalesce(func.sum(SalesReturnLine.quantity), 0),
            func.coalesce(func.sum(SalesReturnLine.line_total), 0),
            func.coalesce(func.sum(SalesReturnLine.cogs_total), 0),
        )
        .join(SalesReturn, SalesReturnLine.sales_return_id == SalesReturn.id)
        .where(
            SalesReturn.status == SalesReturnStatus.POSTED.value,
            SalesReturn.return_date >= start, SalesReturn.return_date <= end,
            scope.clause(SalesReturn.branch_id),
        )
        .group_by(SalesReturnLine.item_id)
    ).tuples().all():
        a = agg[iid]
        a["rqty"], a["returns"] = Decimal(qty), _q(total)
        a["cogs"] = _q(a["cogs"] - _q(cogs))
    rows = []
    for iid, a in agg.items():
        sku, name = items.get(iid, ("?", "?"))
        net = _q(a["sales"] - a["returns"])
        gp = _q(net - a["cogs"])
        rows.append(
            SalesByItemRow(
                item_id=iid, sku=sku, item_name=name, quantity_sold=a["qty"],
                quantity_returned=a["rqty"], net_quantity=a["qty"] - a["rqty"],
                gross_sales=a["sales"], returns=a["returns"], net_sales=net, cogs=a["cogs"],
                gross_profit=gp, margin_percent=_margin(gp, net),
            )
        )
    return sorted(rows, key=lambda r: r.net_sales, reverse=True)


def purchases_by_vendor(
    db: Session, start: date, end: date, *, scope: BranchScope
) -> list[PurchasesByVendorRow]:
    _check_range(start, end)
    names = dict(db.execute(select(Recipient.id, Recipient.name)).tuples().all())
    agg: dict[uuid.UUID, dict[str, Any]] = defaultdict(
        lambda: {"bills": 0, "bills_total": ZERO, "exp": 0, "exp_total": ZERO,
                 "returns": ZERO, "paid": ZERO, "open": ZERO}
    )
    for vid, cnt, total in db.execute(
        select(VendorBill.vendor_id, func.count(VendorBill.id),
               func.coalesce(func.sum(VendorBill.total), 0))
        .where(VendorBill.status.in_(LIVE_BILL),
               VendorBill.bill_date >= start, VendorBill.bill_date <= end,
               scope.clause(VendorBill.branch_id))
        .group_by(VendorBill.vendor_id)
    ).tuples().all():
        agg[vid]["bills"], agg[vid]["bills_total"] = cnt, _q(total)
    for evid, cnt, total in db.execute(
        select(Expense.vendor_id, func.count(Expense.id),
               func.coalesce(func.sum(Expense.total_amount), 0))
        .where(Expense.status == ExpenseStatus.POSTED.value, Expense.vendor_id.is_not(None),
               Expense.expense_date >= start, Expense.expense_date <= end,
               scope.clause(Expense.branch_id))
        .group_by(Expense.vendor_id)
    ).tuples().all():
        if evid is not None:
            agg[evid]["exp"], agg[evid]["exp_total"] = cnt, _q(total)
    for vid, total in db.execute(
        select(PurchaseReturn.vendor_id, func.coalesce(func.sum(PurchaseReturn.total_amount), 0))
        .where(PurchaseReturn.status == PurchaseReturnStatus.POSTED.value,
               PurchaseReturn.return_date >= start, PurchaseReturn.return_date <= end,
               scope.clause(PurchaseReturn.branch_id))
        .group_by(PurchaseReturn.vendor_id)
    ).tuples().all():
        agg[vid]["returns"] = _q(total)
    for vid, total in db.execute(
        select(VendorPayment.vendor_id,
               func.coalesce(func.sum(VendorPaymentAllocation.amount_applied), 0))
        .join(VendorPaymentAllocation, VendorPaymentAllocation.payment_id == VendorPayment.id)
        .where(VendorPayment.status == "posted",
               VendorPayment.payment_date >= start, VendorPayment.payment_date <= end,
               scope.clause(VendorPayment.branch_id))
        .group_by(VendorPayment.vendor_id)
    ).tuples().all():
        agg[vid]["paid"] = _q(total)
    for bill in db.scalars(
        scope.filter(
            select(VendorBill).where(VendorBill.status.in_(LIVE_BILL)), VendorBill.branch_id
        )
    ):
        if bill.vendor_id in agg:
            agg[bill.vendor_id]["open"] += _q(bill.total - bill.amount_paid - bill.amount_credited)
    rows = [
        PurchasesByVendorRow(
            vendor_id=vid, vendor_name=names.get(vid, "?"), bill_count=a["bills"],
            bills_total=a["bills_total"], expense_count=a["exp"], expenses_total=a["exp_total"],
            returns_total=a["returns"],
            net_purchases=_q(a["bills_total"] + a["exp_total"] - a["returns"]),
            paid_in_period=a["paid"], open_balance=_q(a["open"]),
        )
        for vid, a in agg.items()
    ]
    return sorted(rows, key=lambda r: r.net_purchases, reverse=True)
