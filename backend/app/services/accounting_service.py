"""Core double-entry General Ledger, Chart of Accounts, and Fiscal Period service."""

import calendar
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    AccountType,
    DrawerSessionStatus,
    JournalSourceType,
    JournalStatus,
    NormalBalance,
    PaymentModeKind,
    PeriodStatus,
)
from app.domain.pricing import business_today
from app.models.accounting import (
    Account,
    AccountingPeriod,
    FiscalYear,
    JournalEntry,
    JournalLine,
)
from app.models.branch import Branch
from app.models.cash import Counter, DrawerSession, PaymentMode
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance
from app.schemas.accounting import (
    AccountCreateRequest,
    AccountLedgerDiscrepancy,
    AccountUpdateRequest,
    BranchLedgerImbalance,
    FiscalYearCreateRequest,
    FiscalYearOut,
    GlReconciliationOut,
    JournalEntryCreateRequest,
    JournalEntryOut,
    JournalEntryReverseRequest,
    JournalLineInput,
    JournalLineOut,
)
from app.services.audit_service import record_audit
from app.services.cash_guard import ReversalPlan, check_cash_lines, redirect_reversal
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings


def quantize_money(value: Decimal) -> Decimal:
    """Round monetary ledger amounts deterministically to 4 decimal places."""
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


DEFAULT_ACCOUNTS_SPEC: tuple[
    tuple[str, str, AccountType, AccountSubtype, NormalBalance, str], ...
] = (
    (
        "1000",
        "Cash on Hand",
        AccountType.ASSET,
        AccountSubtype.CASH_BANK,
        NormalBalance.DEBIT,
        "default_bank_account_id",
    ),
    (
        "1010",
        "Operating Bank Account",
        AccountType.ASSET,
        AccountSubtype.CASH_BANK,
        NormalBalance.DEBIT,
        "",
    ),
    (
        "1100",
        "Accounts Receivable",
        AccountType.ASSET,
        AccountSubtype.ACCOUNTS_RECEIVABLE,
        NormalBalance.DEBIT,
        "default_ar_account_id",
    ),
    (
        "1200",
        "Inventory Asset",
        AccountType.ASSET,
        AccountSubtype.INVENTORY,
        NormalBalance.DEBIT,
        "default_inventory_account_id",
    ),
    (
        "1210",
        "Inventory In-Transit",
        AccountType.ASSET,
        AccountSubtype.INVENTORY_IN_TRANSIT,
        NormalBalance.DEBIT,
        "default_inventory_in_transit_account_id",
    ),
    (
        "1300",
        "Unreceived Billed Clearing",
        AccountType.ASSET,
        AccountSubtype.PREPAID_UNRECEIVED,
        NormalBalance.DEBIT,
        "default_unbilled_clearing_account_id",
    ),
    (
        "1400",
        "Shipped Not Invoiced",
        AccountType.ASSET,
        AccountSubtype.SHIPPED_NOT_INVOICED,
        NormalBalance.DEBIT,
        "default_sni_account_id",
    ),
    (
        "1450",
        "Advances to Vendors",
        AccountType.ASSET,
        AccountSubtype.VENDOR_ADVANCE,
        NormalBalance.DEBIT,
        "",
    ),
    (
        "1495",
        "Inter-branch Clearing",
        AccountType.ASSET,
        AccountSubtype.INTERBRANCH_CLEARING,
        NormalBalance.DEBIT,
        "default_interbranch_clearing_account_id",
    ),
    (
        "1500",
        "Fixed Assets",
        AccountType.ASSET,
        AccountSubtype.FIXED_ASSET,
        NormalBalance.DEBIT,
        "",
    ),
    (
        "1550",
        "Accumulated Depreciation",
        AccountType.ASSET,
        AccountSubtype.ACCUMULATED_DEPRECIATION,
        NormalBalance.CREDIT,
        "",
    ),
    (
        "2000",
        "Accounts Payable",
        AccountType.LIABILITY,
        AccountSubtype.ACCOUNTS_PAYABLE,
        NormalBalance.CREDIT,
        "default_ap_account_id",
    ),
    (
        "2100",
        "Goods Received Not Invoiced (GRNI)",
        AccountType.LIABILITY,
        AccountSubtype.GRNI,
        NormalBalance.CREDIT,
        "default_grni_account_id",
    ),
    (
        "3000",
        "Opening Balance Equity",
        AccountType.EQUITY,
        AccountSubtype.OPENING_BALANCE_EQUITY,
        NormalBalance.CREDIT,
        "default_opening_equity_account_id",
    ),
    (
        "3100",
        "Retained Earnings",
        AccountType.EQUITY,
        AccountSubtype.RETAINED_EARNINGS,
        NormalBalance.CREDIT,
        "default_retained_earnings_account_id",
    ),
    (
        "4000",
        "Sales Revenue",
        AccountType.INCOME,
        AccountSubtype.SALES_REVENUE,
        NormalBalance.CREDIT,
        "default_sales_account_id",
    ),
    (
        "4200",
        "Sales Returns & Allowances",
        AccountType.INCOME,
        AccountSubtype.SALES_RETURNS,
        NormalBalance.CREDIT,
        "default_sales_returns_account_id",
    ),
    (
        "4900",
        "Gain / Loss on Asset Disposal",
        AccountType.INCOME,
        AccountSubtype.OTHER_INCOME,
        NormalBalance.CREDIT,
        "",
    ),
    (
        "5000",
        "Cost of Goods Sold",
        AccountType.COGS,
        AccountSubtype.COGS,
        NormalBalance.DEBIT,
        "default_cogs_account_id",
    ),
    (
        "5050",
        "Negative Stock Cost Difference",
        AccountType.COGS,
        AccountSubtype.COGS,
        NormalBalance.DEBIT,
        "default_negative_stock_account_id",
    ),
    (
        "5100",
        "Inventory Adjustment & Shrinkage",
        AccountType.EXPENSE,
        AccountSubtype.INVENTORY_ADJUSTMENT,
        NormalBalance.DEBIT,
        "default_inventory_adj_account_id",
    ),
    (
        "5200",
        "Purchase Price Variance",
        AccountType.EXPENSE,
        AccountSubtype.PURCHASE_PRICE_VARIANCE,
        NormalBalance.DEBIT,
        "default_ppv_account_id",
    ),
    (
        "6000",
        "Operating Expenses",
        AccountType.EXPENSE,
        AccountSubtype.OPERATING_EXPENSE,
        NormalBalance.DEBIT,
        "",
    ),
    (
        "6100",
        "Bank Service Charges",
        AccountType.EXPENSE,
        AccountSubtype.BANK_CHARGES,
        NormalBalance.DEBIT,
        "",
    ),
    (
        "6200",
        "Depreciation Expense",
        AccountType.EXPENSE,
        AccountSubtype.DEPRECIATION_EXPENSE,
        NormalBalance.DEBIT,
        "",
    ),
    (
        "6300",
        "Samples & Promotion",
        AccountType.EXPENSE,
        AccountSubtype.OPERATING_EXPENSE,
        NormalBalance.DEBIT,
        "default_samples_account_id",
    ),
    (
        "6110",
        "Payment Charges",
        AccountType.EXPENSE,
        AccountSubtype.BANK_CHARGES,
        NormalBalance.DEBIT,
        "default_payment_charge_account_id",
    ),
    (
        "6400",
        "Cash Over / Short",
        AccountType.EXPENSE,
        AccountSubtype.OPERATING_EXPENSE,
        NormalBalance.DEBIT,
        "default_cash_over_short_account_id",
    ),
)

# (code, name, name_bn, kind, needs a transaction id). Only cash is ready to use; the others are
# switched on with their account by the shop. Never guess an account from its name.
DEFAULT_PAYMENT_MODES: tuple[tuple[str, str, str, PaymentModeKind, bool], ...] = (
    ("cash", "Cash", "নগদ", PaymentModeKind.CASH, False),
    ("card", "Card", "কার্ড", PaymentModeKind.CARD, False),
    ("bank", "Bank transfer", "ব্যাংক ট্রান্সফার", PaymentModeKind.BANK, False),
    ("bkash", "bKash", "বিকাশ", PaymentModeKind.MFS, True),
    ("nagad", "Nagad", "নগদ (Nagad)", PaymentModeKind.MFS, True),
    ("rocket", "Rocket", "রকেট", PaymentModeKind.MFS, True),
)


CONTROL_ACCOUNT_SUBTYPES = frozenset(
    {
        AccountSubtype.INVENTORY.value,
        AccountSubtype.INVENTORY_IN_TRANSIT.value,
        AccountSubtype.SHIPPED_NOT_INVOICED.value,
        AccountSubtype.ACCOUNTS_RECEIVABLE.value,
        AccountSubtype.ACCOUNTS_PAYABLE.value,
        AccountSubtype.GRNI.value,
        AccountSubtype.PREPAID_UNRECEIVED.value,
        AccountSubtype.VENDOR_ADVANCE.value,
        AccountSubtype.OPENING_BALANCE_EQUITY.value,
        AccountSubtype.INTERBRANCH_CLEARING.value,
    }
)

# Control accounts carried by a subledger (open invoices / bills / stock / advances /
# transfers). Their opening balances come from opening documents or the stock import, never
# from a bare GL opening line; Opening Balance Equity is the import's own offset.
SUBLEDGER_CONTROL_SUBTYPES = CONTROL_ACCOUNT_SUBTYPES - {
    AccountSubtype.OPENING_BALANCE_EQUITY.value
}

INTERBRANCH_CLEARING_MEMO = "Inter-branch clearing"

# Journals that may be reversed directly from the GL screen. Every other source type
# belongs to a subledger document (bill, invoice, receipt, transfer...) which must be
# reversed through its own workflow so the document and the GL stay in sync.
DIRECTLY_REVERSIBLE_SOURCE_TYPES = frozenset(
    {
        JournalSourceType.MANUAL_JOURNAL.value,
        JournalSourceType.OPENING_BALANCE.value,
    }
)


# Settings of accounts added after the first release (1495, 5050, 6110, 6300, 6400).
LATER_ACCOUNT_SETTINGS = frozenset(
    {
        "default_interbranch_clearing_account_id",
        "default_negative_stock_account_id",
        "default_samples_account_id",
        "default_payment_charge_account_id",
        "default_cash_over_short_account_id",
    }
)


def validate_non_control_account(db: Session, account_id: uuid.UUID) -> Account:
    """Ensure selected GL offset account exists, is active, and is not a system control account."""
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError(f"GL account {account_id} not found")
    if not acc.is_active:
        raise ConflictError(f"GL account '{acc.code} - {acc.name}' is inactive")
    if acc.account_subtype in CONTROL_ACCOUNT_SUBTYPES:
        raise ValidationDomainError(
            f"Control account '{acc.code} - {acc.name}' cannot be selected directly; "
            "choose a non-control expense, shrinkage, COGS, or clearing account"
        )
    return acc


def validate_adjustment_offset_account(
    db: Session, account_id: uuid.UUID, *, only_increases: bool
) -> Account:
    """Account on the other side of a stock adjustment: an expense or cost of sales account, or
    other income when every line adds stock. Money, assets, debts, equity and sales are not the
    other side of a stock difference."""
    acc = validate_non_control_account(db, account_id)
    if acc.account_type in (AccountType.EXPENSE.value, AccountType.COGS.value) or (
        only_increases and acc.account_subtype == AccountSubtype.OTHER_INCOME.value
    ):
        return acc
    raise ValidationDomainError(
        f"GL account '{acc.code} - {acc.name}' cannot take a stock adjustment; choose an expense "
        "or cost of goods sold account (or other income when stock is only added)"
    )


def default_normal_balance_for_type(
    account_type: AccountType, account_subtype: AccountSubtype
) -> NormalBalance:
    if account_subtype == AccountSubtype.ACCUMULATED_DEPRECIATION:
        return NormalBalance.CREDIT
    if account_type in {AccountType.ASSET, AccountType.COGS, AccountType.EXPENSE}:
        return NormalBalance.DEBIT
    return NormalBalance.CREDIT


def _create_fiscal_year_periods(
    db: Session, *, start_year: int, start_month: int, name: str | None
) -> FiscalYear:
    fy_start = date(start_year, start_month, 1)
    end_year = start_year + (1 if start_month > 1 else 0)
    end_month = 12 if start_month == 1 else start_month - 1
    end_last_day = calendar.monthrange(end_year, end_month)[1]
    fy_end = date(end_year, end_month, end_last_day)
    fy_name = (
        name.strip()
        if name and name.strip()
        else (f"FY {start_year}" if start_month == 1 else f"FY {start_year}-{end_year}")
    )

    fy = FiscalYear(
        name=fy_name,
        start_date=fy_start,
        end_date=fy_end,
        status=PeriodStatus.OPEN.value,
    )
    db.add(fy)
    db.flush()

    for idx in range(12):
        total_m = (start_month - 1) + idx
        m_year = start_year + (total_m // 12)
        m_num = (total_m % 12) + 1
        last_day = calendar.monthrange(m_year, m_num)[1]
        p_start = date(m_year, m_num, 1)
        p_end = date(m_year, m_num, last_day)
        p_name = f"{m_year}-{m_num:02d} ({calendar.month_abbr[m_num]} {m_year})"
        db.add(
            AccountingPeriod(
                fiscal_year_id=fy.id,
                period_number=idx + 1,
                name=p_name,
                start_date=p_start,
                end_date=p_end,
                status=PeriodStatus.OPEN.value,
            )
        )
    db.flush()
    return fy


def ensure_fiscal_year_of_today(db: Session) -> None:
    """Add the fiscal years after the last one until today is covered, so that nobody is stopped
    on the first day of a new year. Never commits: it may run in the middle of a posting."""
    today = business_today()
    last_end = select(func.max(FiscalYear.end_date))
    last = db.scalar(last_end)
    if last is None or last >= today:
        return
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_fiscal_year'))"))
    last = db.scalar(last_end)  # somebody else may have added it meanwhile
    while last is not None and last < today:
        start = last + timedelta(days=1)
        fy = _create_fiscal_year_periods(
            db, start_year=start.year, start_month=start.month, name=None
        )
        record_audit(
            db,
            actor_id=None,
            action="fiscal_year.create",
            entity_type="fiscal_year",
            entity_id=str(fy.id),
            details={
                "name": fy.name,
                "start_date": fy.start_date.isoformat(),
                "end_date": fy.end_date.isoformat(),
                "automatic": True,
            },
        )
        last = fy.end_date


def bootstrap_accounting_defaults(db: Session) -> None:
    """Idempotently seed default QuickBooks-style Chart of Accounts and active Fiscal Year."""
    existing_accounts = {
        a.code: a for a in db.scalars(select(Account)).all()
    }
    sys_settings = get_system_settings(db)
    dirty = False

    for code, name, acc_type, subtype, norm, settings_attr in DEFAULT_ACCOUNTS_SPEC:
        acc = existing_accounts.get(code)
        if acc is None:
            acc = Account(
                code=code,
                name=name,
                account_type=acc_type.value,
                account_subtype=subtype.value,
                normal_balance=norm.value,
                is_system=True,
                is_active=True,
            )
            db.add(acc)
            db.flush()
            existing_accounts[code] = acc
            dirty = True
        if (
            settings_attr
            and getattr(sys_settings, settings_attr) is None
            # Never wire an account a user made earlier with the code of a later-added system
            # account into its setting, whatever its type.
            and (settings_attr not in LATER_ACCOUNT_SETTINGS or acc.is_system)
        ):
            setattr(sys_settings, settings_attr, acc.id)
            dirty = True

    if sys_settings.default_bank_account_id is None and "1010" in existing_accounts:
        sys_settings.default_bank_account_id = existing_accounts["1010"].id
        dirty = True

    fy_count = db.scalar(select(func.count()).select_from(FiscalYear)) or 0
    if fy_count == 0:
        today = date.today()
        start_month = sys_settings.fiscal_year_start_month or 1
        start_year = today.year if today.month >= start_month else today.year - 1
        _create_fiscal_year_periods(
            db, start_year=start_year, start_month=start_month, name=None
        )
        dirty = True

    known_modes = set(db.scalars(select(PaymentMode.code)))
    for order, (code, name, name_bn, kind, needs_ref) in enumerate(DEFAULT_PAYMENT_MODES, start=1):
        if code not in known_modes:
            db.add(
                PaymentMode(
                    code=code,
                    name=name,
                    name_bn=name_bn,
                    kind=kind.value,
                    requires_reference=needs_ref,
                    is_active=kind is PaymentModeKind.CASH,
                    sort_order=order * 10,
                )
            )
            dirty = True

    if dirty:
        db.commit()


def list_accounts(
    db: Session, *, include_inactive: bool = False, account_type: AccountType | None = None
) -> list[Account]:
    bootstrap_accounting_defaults(db)
    stmt = select(Account).order_by(Account.code.asc())
    if not include_inactive:
        stmt = stmt.where(Account.is_active.is_(True))
    if account_type is not None:
        stmt = stmt.where(Account.account_type == account_type.value)
    return list(db.scalars(stmt).all())


def scoped_account_balances(db: Session, scope: BranchScope) -> dict[uuid.UUID, Decimal]:
    """Account balances (normal-balance sign) from the posted lines of the scope's branches.

    ``accounts.current_balance`` is the company-wide figure; a single-branch view must not
    see it, so ``GET /accounting/accounts`` uses this unless "All branches" is selected."""
    posted_statuses = (JournalStatus.POSTED.value, JournalStatus.REVERSED.value)
    rows = db.execute(
        select(
            JournalLine.account_id,
            Account.normal_balance,
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
        .join(Account, JournalLine.account_id == Account.id)
        .where(JournalEntry.status.in_(posted_statuses), scope.clause(JournalLine.branch_id))
        .group_by(JournalLine.account_id, Account.normal_balance)
    ).all()
    out: dict[uuid.UUID, Decimal] = {}
    for account_id, normal, debit, credit in rows:
        d, c = Decimal(debit), Decimal(credit)
        out[account_id] = quantize_money(d - c if normal == NormalBalance.DEBIT.value else c - d)
    return out


def create_account(
    db: Session, payload: AccountCreateRequest, *, actor_id: uuid.UUID
) -> Account:
    bootstrap_accounting_defaults(db)
    clean_code = payload.code.strip().upper()
    existing = db.scalar(select(Account).where(func.upper(Account.code) == clean_code))
    if existing is not None:
        raise ConflictError(f"Account code '{clean_code}' already exists")

    if payload.parent_id is not None:
        parent = db.get(Account, payload.parent_id)
        if parent is None:
            raise NotFoundError("Parent account not found")
        if parent.account_type != payload.account_type.value:
            raise ValidationDomainError(
                f"Parent account '{parent.code}' has type '{parent.account_type}', "
                f"must match '{payload.account_type.value}'"
            )

    norm = default_normal_balance_for_type(payload.account_type, payload.account_subtype)
    acc = Account(
        code=clean_code,
        name=payload.name.strip(),
        account_type=payload.account_type.value,
        account_subtype=payload.account_subtype.value,
        normal_balance=norm.value,
        parent_id=payload.parent_id,
        description=payload.description.strip() if payload.description else None,
        is_system=False,
        is_active=True,
    )
    db.add(acc)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="account.create",
        entity_type="account",
        entity_id=str(acc.id),
        details={"code": acc.code, "name": acc.name, "type": acc.account_type},
    )
    db.commit()
    db.refresh(acc)
    return acc


def _refuse_account_in_use(db: Session, acc: Account) -> None:
    """The safe of a branch and the account of a payment method stay active. The lock makes a
    person who is choosing this account right now wait (or this request wait for them)."""
    lock_accounts(db, [acc.id])
    branch = db.scalar(select(Branch.code).where(Branch.safe_account_id == acc.id).limit(1))
    if branch is not None:
        raise ConflictError(f"Account '{acc.code}' is the safe of branch {branch}")
    mode = db.scalar(
        select(PaymentMode.name).where(PaymentMode.settlement_account_id == acc.id).limit(1)
    )
    if mode is not None:
        raise ConflictError(f"Account '{acc.code}' receives {mode} payments")


def update_account(
    db: Session,
    account_id: uuid.UUID,
    payload: AccountUpdateRequest,
    *,
    actor_id: uuid.UUID,
) -> Account:
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError("Account not found")

    if payload.name is not None:
        acc.name = payload.name.strip()
    if "parent_id" in payload.model_fields_set:
        if payload.parent_id == acc.id:
            raise ValidationDomainError("Account cannot be its own parent")
        if payload.parent_id is not None and db.get(Account, payload.parent_id) is None:
            raise NotFoundError("Parent account not found")
        acc.parent_id = payload.parent_id
    if "description" in payload.model_fields_set:
        acc.description = payload.description.strip() if payload.description else None
    if payload.is_active is not None:
        if acc.is_system and not payload.is_active:
            raise ConflictError("Core system control accounts cannot be deactivated")
        if not payload.is_active:
            _refuse_account_in_use(db, acc)
        acc.is_active = payload.is_active

    record_audit(
        db,
        actor_id=actor_id,
        action="account.update",
        entity_type="account",
        entity_id=str(acc.id),
        details={"code": acc.code, "name": acc.name, "is_active": acc.is_active},
    )
    db.commit()
    db.refresh(acc)
    return acc


def delete_account(
    db: Session, account_id: uuid.UUID, *, actor_id: uuid.UUID
) -> None:
    """Delete an unused non-system account; reject if referenced by any journal line."""
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError("Account not found")
    if acc.is_system:
        raise ConflictError(f"System control account '{acc.code}' cannot be deleted")
    if db.scalar(
        select(JournalLine.id).where(JournalLine.account_id == account_id).limit(1)
    ):
        raise ConflictError(
            f"Account '{acc.code}' has journal activity and cannot be deleted; "
            "deactivate it instead"
        )
    if db.scalar(select(Account.id).where(Account.parent_id == account_id).limit(1)):
        raise ConflictError(f"Account '{acc.code}' has sub-accounts")

    _refuse_account_in_use(db, acc)
    code = acc.code
    db.delete(acc)
    record_audit(
        db,
        actor_id=actor_id,
        action="account.delete",
        entity_type="account",
        entity_id=str(account_id),
        details={"code": code},
    )
    db.commit()


def list_fiscal_years(db: Session) -> list[FiscalYearOut]:
    bootstrap_accounting_defaults(db)
    rows = (
        db.scalars(
            select(FiscalYear)
            .options(joinedload(FiscalYear.periods))
            .order_by(FiscalYear.start_date.desc())
        )
        .unique()
        .all()
    )
    return [FiscalYearOut.model_validate(fy) for fy in rows]


def create_fiscal_year(
    db: Session, payload: FiscalYearCreateRequest, *, actor_id: uuid.UUID
) -> FiscalYearOut:
    bootstrap_accounting_defaults(db)
    fy_start = date(payload.year, payload.start_month, 1)
    end_year = payload.year + (1 if payload.start_month > 1 else 0)
    end_month = 12 if payload.start_month == 1 else payload.start_month - 1
    fy_end = date(end_year, end_month, calendar.monthrange(end_year, end_month)[1])

    overlap = db.scalar(
        select(FiscalYear.name).where(
            FiscalYear.start_date <= fy_end,
            FiscalYear.end_date >= fy_start,
        )
    )
    if overlap is not None:
        raise ConflictError(f"Date range overlaps existing fiscal year '{overlap}'")

    fy = _create_fiscal_year_periods(
        db, start_year=payload.year, start_month=payload.start_month, name=payload.name
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="fiscal_year.create",
        entity_type="fiscal_year",
        entity_id=str(fy.id),
        details={
            "name": fy.name,
            "start_date": fy_start.isoformat(),
            "end_date": fy_end.isoformat(),
        },
    )
    db.commit()
    reloaded = db.scalar(
        select(FiscalYear)
        .options(joinedload(FiscalYear.periods))
        .where(FiscalYear.id == fy.id)
    )
    assert reloaded is not None
    return FiscalYearOut.model_validate(reloaded)


def close_accounting_period(
    db: Session, period_id: uuid.UUID, *, reason: str, actor_id: uuid.UUID
) -> FiscalYearOut:
    period = db.scalar(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period_id)
        .with_for_update()
    )
    if period is None:
        raise NotFoundError("Accounting period not found")
    if period.status == PeriodStatus.CLOSED.value:
        raise ConflictError(f"Period '{period.name}' is already closed")

    draft_count = db.scalar(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.period_id == period.id,
            JournalEntry.status == JournalStatus.DRAFT.value,
        )
    )
    if (draft_count or 0) > 0:
        raise ConflictError(
            f"Cannot close period '{period.name}': {draft_count} draft journal entry(ies) remain"
        )
    # Opening a drawer holds this period shared, so none can be opened while this looks.
    open_drawer = db.scalar(
        select(DrawerSession.number)
        .where(
            DrawerSession.status == DrawerSessionStatus.OPEN.value,
            DrawerSession.business_date.between(period.start_date, period.end_date),
        )
        .limit(1)
    )
    if open_drawer is not None:
        raise ConflictError(
            f"Cannot close period '{period.name}': cash drawer {open_drawer} is still open"
        )

    period.status = PeriodStatus.CLOSED.value
    period.closed_by = actor_id
    period.closed_at = datetime.now(UTC)

    # Auto-close parent FiscalYear if every period in it is now closed
    open_siblings = db.scalar(
        select(func.count(AccountingPeriod.id)).where(
            AccountingPeriod.fiscal_year_id == period.fiscal_year_id,
            AccountingPeriod.id != period.id,
            AccountingPeriod.status != PeriodStatus.CLOSED.value,
        )
    )
    fy = db.get(FiscalYear, period.fiscal_year_id)
    if fy is not None and (open_siblings or 0) == 0:
        fy.status = PeriodStatus.CLOSED.value
        fy.closed_by = actor_id
        fy.closed_at = period.closed_at

    record_audit(
        db,
        actor_id=actor_id,
        action="accounting_period.close",
        entity_type="accounting_period",
        entity_id=str(period.id),
        details={"period_name": period.name, "reason": reason},
    )
    db.commit()
    reloaded = db.scalar(
        select(FiscalYear)
        .options(joinedload(FiscalYear.periods))
        .where(FiscalYear.id == period.fiscal_year_id)
    )
    assert reloaded is not None
    return FiscalYearOut.model_validate(reloaded)


def reopen_accounting_period(
    db: Session, period_id: uuid.UUID, *, reason: str, actor_id: uuid.UUID
) -> FiscalYearOut:
    period = db.scalar(
        select(AccountingPeriod)
        .where(AccountingPeriod.id == period_id)
        .with_for_update()
    )
    if period is None:
        raise NotFoundError("Accounting period not found")
    if period.status == PeriodStatus.OPEN.value:
        raise ConflictError(f"Period '{period.name}' is already open")

    period.status = PeriodStatus.OPEN.value
    period.closed_by = None
    period.closed_at = None

    fy = db.get(FiscalYear, period.fiscal_year_id)
    if fy is not None and fy.status == PeriodStatus.CLOSED.value:
        fy.status = PeriodStatus.OPEN.value
        fy.closed_by = None
        fy.closed_at = None

    record_audit(
        db,
        actor_id=actor_id,
        action="accounting_period.reopen",
        entity_type="accounting_period",
        entity_id=str(period.id),
        details={"period_name": period.name, "reason": reason},
    )
    db.commit()
    reloaded = db.scalar(
        select(FiscalYear)
        .options(joinedload(FiscalYear.periods))
        .where(FiscalYear.id == period.fiscal_year_id)
    )
    assert reloaded is not None
    return FiscalYearOut.model_validate(reloaded)


def resolve_open_period_for_date(db: Session, entry_date: date) -> AccountingPeriod:
    """Return the active OPEN AccountingPeriod covering `entry_date`, enforcing period locks."""
    bootstrap_accounting_defaults(db)
    ensure_fiscal_year_of_today(db)
    return find_open_period(db, entry_date)


def find_open_period(db: Session, entry_date: date) -> AccountingPeriod:
    """``resolve_open_period_for_date`` that never writes, for checks."""
    period = db.scalar(
        select(AccountingPeriod)
        .options(joinedload(AccountingPeriod.fiscal_year))
        .where(
            AccountingPeriod.start_date <= entry_date,
            AccountingPeriod.end_date >= entry_date,
        )
    )
    if period is None:
        raise ValidationDomainError(
            f"No accounting period exists for {entry_date.isoformat()}. "
            "Create the fiscal year first under Accounting -> Fiscal Periods."
        )
    if (
        period.status != PeriodStatus.OPEN.value
        or period.fiscal_year.status != PeriodStatus.OPEN.value
    ):
        raise ConflictError(
            f"Accounting period '{period.name}' is CLOSED and cannot accept transactions "
            f"dated {entry_date.isoformat()}."
        )
    return period


def _journal_visible_clause(scope: BranchScope) -> Any:
    """A journal is visible when its header branch or any of its line branches is in scope."""
    return scope.clause(JournalEntry.branch_id) | JournalEntry.id.in_(
        select(JournalLine.journal_entry_id).where(scope.clause(JournalLine.branch_id))
    )


def _to_journal_out(
    je: JournalEntry,
    users_by_id: dict[uuid.UUID, str],
    scope: BranchScope | None = None,
) -> JournalEntryOut:
    """Outside "All branches" only the lines of visible branches are returned; the rest is
    summarised as ``hidden_lines_count`` / ``hidden_total`` (each branch balances, so the
    hidden lines' debits equal their credits)."""
    lines = list(je.lines)
    hidden_count = 0
    hidden_total = Decimal("0")
    if scope is not None and not scope.is_all:
        visible = [ln for ln in lines if scope.is_visible(ln.branch_id)]
        hidden = [ln for ln in lines if not scope.is_visible(ln.branch_id)]
        hidden_count = len(hidden)
        hidden_total = quantize_money(sum((ln.debit for ln in hidden), Decimal("0")))
        lines = visible
    return JournalEntryOut(
        id=je.id,
        entry_number=je.entry_number,
        entry_date=je.entry_date,
        branch_id=je.branch_id,
        period_id=je.period_id,
        period_name=je.period.name if je.period else "",
        status=je.status,
        source_type=je.source_type,
        source_id=je.source_id,
        source_reference=je.source_reference,
        reversed_entry_id=je.reversed_entry_id,
        is_opening=je.is_opening,
        memo=je.memo,
        total_debit=je.total_debit,
        total_credit=je.total_credit,
        created_by=je.created_by,
        created_by_username=users_by_id.get(je.created_by, ""),
        posted_by=je.posted_by,
        posted_by_username=users_by_id.get(je.posted_by) if je.posted_by else None,
        posted_at=je.posted_at,
        created_at=je.created_at,
        hidden_lines_count=hidden_count,
        hidden_total=hidden_total,
        lines=[
            JournalLineOut(
                id=ln.id,
                line_no=ln.line_no,
                account_id=ln.account_id,
                account_code=ln.account.code,
                account_name=ln.account.name,
                account_type=ln.account.account_type,
                recipient_id=ln.recipient_id,
                location_id=ln.location_id,
                item_id=ln.item_id,
                branch_id=ln.branch_id,
                description=ln.description,
                debit=ln.debit,
                credit=ln.credit,
            )
            for ln in lines
        ],
    )


def _load_journal(
    db: Session, entry_id: uuid.UUID, scope: BranchScope | None = None
) -> JournalEntryOut:
    je = db.scalar(
        select(JournalEntry)
        .options(
            joinedload(JournalEntry.period),
            joinedload(JournalEntry.lines).joinedload(JournalLine.account),
        )
        .where(JournalEntry.id == entry_id)
    )
    if je is None:
        raise NotFoundError("Journal entry not found")
    if scope is not None and not (
        scope.is_visible(je.branch_id) or any(scope.is_visible(ln.branch_id) for ln in je.lines)
    ):
        raise NotFoundError("Journal entry not found")
    user_ids = {uid for uid in (je.created_by, je.posted_by) if uid is not None}
    from app.models.auth import User

    users = {
        u.id: u.username
        for u in db.scalars(select(User).where(User.id.in_(list(user_ids)))).all()
    }
    return _to_journal_out(je, users, scope)


def _validate_posting_branches(db: Session, branch_ids: set[uuid.UUID]) -> None:
    """Every branch a journal posts to must exist and be active (422 otherwise)."""
    found = {
        b.id: b for b in db.scalars(select(Branch).where(Branch.id.in_(list(branch_ids)))).all()
    }
    for bid in sorted(branch_ids, key=str):
        branch = found.get(bid)
        if branch is None:
            raise ValidationDomainError(f"Branch {bid} not found for journal posting")
        if not branch.is_active:
            raise ValidationDomainError(
                f"Branch '{branch.code}' is inactive; journals cannot post to it"
            )


def _branch_nets(
    rows: list[tuple[uuid.UUID, Decimal, Decimal]],
) -> dict[uuid.UUID, Decimal]:
    """Net (debit - credit) per line branch, non-zero branches only."""
    nets: dict[uuid.UUID, Decimal] = {}
    for bid, debit, credit in rows:
        nets[bid] = quantize_money(nets.get(bid, Decimal("0")) + debit - credit)
    return {bid: net for bid, net in nets.items() if net != Decimal("0")}


def _assert_balanced_per_branch(
    db: Session, rows: list[tuple[uuid.UUID, Decimal, Decimal]]
) -> None:
    """Every branch's share of a journal must balance on its own (422 otherwise).

    Cross-branch postings balance through Inter-branch Clearing (1495): transfer receipts
    build those lines themselves, manual journals get them from
    ``_with_interbranch_clearing``.
    """
    nets = _branch_nets(rows)
    if not nets:
        return
    codes = {
        b.id: b.code
        for b in db.scalars(select(Branch).where(Branch.id.in_(list(nets)))).all()
    }
    detail = ", ".join(
        f"{codes.get(bid, str(bid))} {net:+}" for bid, net in sorted(nets.items(), key=str)
    )
    raise ValidationDomainError(
        f"Journal is not balanced per branch (debits - credits: {detail}); "
        "cross-branch postings must go through Inter-branch Clearing"
    )


def _with_interbranch_clearing(
    db: Session, lines: list[JournalLineInput], header_branch_id: uuid.UUID
) -> list[JournalLineInput]:
    """Manual journals: add system clearing lines so each branch balances.

    For every non-header branch with net N = debits - credits != 0 add a line on that branch
    to Inter-branch Clearing for -N and the opposite line on the header branch for +N.
    """
    nets = _branch_nets(
        [
            (
                ln.branch_id or header_branch_id,
                quantize_money(ln.debit),
                quantize_money(ln.credit),
            )
            for ln in lines
            if (ln.branch_id or header_branch_id) != header_branch_id
        ]
    )
    if not nets:
        return list(lines)
    clearing_id = get_system_settings(db).default_interbranch_clearing_account_id
    if clearing_id is None:
        raise ValidationDomainError(
            "Default Inter-branch Clearing account (1495) is not configured"
        )
    zero = Decimal("0")
    out = list(lines)
    for bid in sorted(nets, key=str):
        net = nets[bid]
        out.append(
            JournalLineInput(
                account_id=clearing_id,
                debit=-net if net < zero else zero,
                credit=net if net > zero else zero,
                branch_id=bid,
                description=INTERBRANCH_CLEARING_MEMO,
            )
        )
        out.append(
            JournalLineInput(
                account_id=clearing_id,
                debit=net if net > zero else zero,
                credit=-net if net < zero else zero,
                branch_id=header_branch_id,
                description=INTERBRANCH_CLEARING_MEMO,
            )
        )
    return out


def lock_accounts(
    db: Session, account_ids: Iterable[uuid.UUID | None]
) -> dict[uuid.UUID, Account]:
    """Lock accounts in id order and read them again.

    A document that takes a number of its own, or posts more than one journal, locks every
    account it needs with this first: accounts come before number sequences everywhere, and an
    account locked after a journal could deadlock on the journal number.
    """
    # Read again under the lock: callers have often loaded an account already, and adding to an
    # old balance would lose a posting that was committed since.
    db.flush()
    return {
        account.id: account
        for account in db.scalars(
            select(Account)
            .where(Account.id.in_({a for a in account_ids if a is not None}))
            .order_by(Account.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    }


def create_and_post_journal_entry(
    db: Session,
    *,
    entry_date: date,
    memo: str,
    lines: list[JournalLineInput],
    source_type: JournalSourceType,
    source_id: str,
    actor_id: uuid.UUID,
    branch_id: uuid.UUID,
    source_reference: str | None = None,
    is_opening: bool = False,
    post_immediately: bool = True,
    reversed_entry_id: uuid.UUID | None = None,
    also_lock: Iterable[uuid.UUID | None] = (),
    commit: bool = True,
) -> JournalEntry:
    """Validate, balance, and create a draft or posted JournalEntry atomically.

    ``branch_id`` is the document's branch (journal header); lines default to it and may
    carry their own branch (inter-branch transfers). A posted journal must balance in total
    **and per line branch** (422 otherwise). ``also_lock``: accounts a later journal of the same
    transaction needs, locked together with those of the lines. Lines on a cash drawer or a safe
    are checked by ``cash_guard``.
    """
    if len(lines) < 2:
        raise ValidationDomainError("A double-entry journal requires at least 2 lines")

    period = resolve_open_period_for_date(db, entry_date)
    _validate_posting_branches(
        db, {branch_id} | {ln.branch_id for ln in lines if ln.branch_id is not None}
    )

    cash_plan: ReversalPlan | None = None
    if reversed_entry_id is not None:
        # Central guard: a journal can be reversed only once and only while POSTED,
        # whichever document workflow triggers the reversal.
        db.flush()
        reversed_original = db.scalar(
            select(JournalEntry)
            .where(JournalEntry.id == reversed_entry_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if reversed_original is None:
            raise NotFoundError("Journal entry being reversed was not found")
        if reversed_original.status != JournalStatus.POSTED.value:
            raise ConflictError(
                f"Journal '{reversed_original.entry_number}' has status "
                f"'{reversed_original.status}' and cannot be reversed again"
            )
        if reversed_original.branch_id != branch_id:
            raise ValidationDomainError(
                f"A reversal must post on the branch of journal '{reversed_original.entry_number}'"
            )
        lines, cash_plan = redirect_reversal(db, lines, reversed_entry_id)

    locked_accounts = lock_accounts(db, [*(ln.account_id for ln in lines), *also_lock])

    total_debit = Decimal("0")
    total_credit = Decimal("0")
    prepared_lines: list[JournalLine] = []

    for idx, line_in in enumerate(lines, start=1):
        found_acc = locked_accounts.get(line_in.account_id)
        if found_acc is None:
            raise NotFoundError(f"Account {line_in.account_id} not found")
        if not found_acc.is_active:
            raise ConflictError(
                f"Account '{found_acc.code} — {found_acc.name}' is inactive"
            )

        d = quantize_money(line_in.debit)
        c = quantize_money(line_in.credit)
        if (d > Decimal("0") and c > Decimal("0")) or (d == Decimal("0") and c == Decimal("0")):
            raise ValidationDomainError(
                f"Line {idx} must have strictly positive debit OR credit"
            )
        total_debit += d
        total_credit += c
        prepared_lines.append(
            JournalLine(
                line_no=idx,
                account_id=found_acc.id,
                recipient_id=line_in.recipient_id,
                location_id=line_in.location_id,
                item_id=line_in.item_id,
                branch_id=line_in.branch_id or branch_id,
                description=line_in.description.strip() if line_in.description else None,
                debit=d,
                credit=c,
            )
        )

    total_debit = quantize_money(total_debit)
    total_credit = quantize_money(total_credit)
    if post_immediately and total_debit != total_credit:
        raise ValidationDomainError(
            f"Unbalanced journal entry: total debits ({total_debit}) != "
            f"total credits ({total_credit})"
        )
    if post_immediately:
        _assert_balanced_per_branch(
            db, [(ln.branch_id, ln.debit, ln.credit) for ln in prepared_lines]
        )

    check_cash_lines(
        db,
        lines=prepared_lines,
        accounts=locked_accounts,
        source_type=source_type.value,
        entry_date=entry_date,
        actor_id=actor_id,
        plan=cash_plan,
        posting=post_immediately,
    )

    entry_number = next_sequence_codes(db, prefix="JE", count=1, width=6)[0]
    now = datetime.now(UTC)
    je = JournalEntry(
        entry_number=entry_number,
        entry_date=entry_date,
        branch_id=branch_id,
        period_id=period.id,
        status=JournalStatus.POSTED.value if post_immediately else JournalStatus.DRAFT.value,
        source_type=source_type.value,
        source_id=source_id,
        source_reference=source_reference,
        reversed_entry_id=reversed_entry_id,
        is_opening=is_opening,
        memo=memo.strip(),
        total_debit=total_debit,
        total_credit=total_credit,
        created_by=actor_id,
        posted_by=actor_id if post_immediately else None,
        posted_at=now if post_immediately else None,
        lines=prepared_lines,
    )
    db.add(je)
    db.flush()

    if post_immediately:
        for je_line in prepared_lines:
            post_acc = locked_accounts[je_line.account_id]
            if post_acc.normal_balance == NormalBalance.DEBIT.value:
                post_acc.current_balance = quantize_money(
                    post_acc.current_balance + je_line.debit - je_line.credit
                )
            else:
                post_acc.current_balance = quantize_money(
                    post_acc.current_balance + je_line.credit - je_line.debit
                )

        record_audit(
            db,
            actor_id=actor_id,
            action="journal_entry.post",
            entity_type="journal_entry",
            entity_id=str(je.id),
            details={
                "entry_number": je.entry_number,
                "branch_id": str(branch_id),
                "source_type": je.source_type,
                "source_id": je.source_id,
                "total_debit": str(total_debit),
                "total_credit": str(total_credit),
            },
        )
    else:
        record_audit(
            db,
            actor_id=actor_id,
            action="journal_entry.draft",
            entity_type="journal_entry",
            entity_id=str(je.id),
            details={"entry_number": je.entry_number},
        )

    if commit:
        db.commit()
    return je


def _assert_journal_write_access(scope: BranchScope | None, branch_id: uuid.UUID) -> None:
    """Mutations need one active branch and the journal must belong to it (404 otherwise)."""
    if scope is None:
        return
    scope.require_write_branch()
    scope.assert_visible(branch_id, "Journal entry not found")


def create_manual_journal_entry(
    db: Session,
    payload: JournalEntryCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> JournalEntryOut:
    """Manual journal on the request's active branch.

    Lines may name another branch only when the user can access it (inter-branch adjustment);
    each such branch is balanced by system-generated Inter-branch Clearing lines (the user
    still cannot name the clearing account directly).
    """
    branch_id = scope.require_write_branch()
    for idx, line in enumerate(payload.lines, start=1):
        if (
            line.branch_id is not None
            and line.branch_id != branch_id
            and not scope.is_group
            and line.branch_id not in scope.allowed_ids
        ):
            raise ValidationDomainError(f"Line {idx}: you do not have access to that branch")
    if db.scalar(
        select(Account.id)
        .where(
            Account.id.in_([ln.account_id for ln in payload.lines]),
            Account.account_subtype == AccountSubtype.INTERBRANCH_CLEARING.value,
        )
        .limit(1)
    ):
        raise ValidationDomainError(
            "The Inter-branch Clearing account is posted only by inter-branch transfers; "
            "it cannot be used in a manual journal"
        )
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="manual_journal", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return JournalEntryOut.model_validate(cached)

    # Lines on other branches are balanced per branch through system clearing lines.
    lines = _with_interbranch_clearing(db, list(payload.lines), branch_id)
    je = create_and_post_journal_entry(
        db,
        entry_date=payload.entry_date,
        memo=payload.memo,
        lines=lines,
        source_type=(
            JournalSourceType.OPENING_BALANCE
            if payload.is_opening
            else JournalSourceType.MANUAL_JOURNAL
        ),
        source_id=payload.source_reference or "manual",
        source_reference=payload.source_reference,
        actor_id=actor_id,
        branch_id=branch_id,
        is_opening=payload.is_opening,
        post_immediately=payload.post_immediately,
        commit=False,
    )
    out = _load_journal(db, je.id)
    store_idempotency_result(
        db,
        scope="manual_journal",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out


def post_draft_journal_entry(
    db: Session,
    entry_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> JournalEntryOut:
    je = db.scalar(
        select(JournalEntry)
        .options(joinedload(JournalEntry.lines))
        .where(JournalEntry.id == entry_id)
        .with_for_update(of=JournalEntry)
    )
    if je is None:
        raise NotFoundError("Journal entry not found")
    _assert_journal_write_access(scope, je.branch_id)
    if je.status != JournalStatus.DRAFT.value:
        raise ConflictError(f"Journal entry '{je.entry_number}' is '{je.status}', not draft")
    if je.total_debit != je.total_credit:
        raise ValidationDomainError("Cannot post unbalanced journal entry")
    _assert_balanced_per_branch(db, [(ln.branch_id, ln.debit, ln.credit) for ln in je.lines])

    resolve_open_period_for_date(db, je.entry_date)
    _validate_posting_branches(db, {je.branch_id} | {ln.branch_id for ln in je.lines})
    locked_accounts = lock_accounts(db, (ln.account_id for ln in je.lines))
    check_cash_lines(
        db,
        lines=je.lines,
        accounts=locked_accounts,
        source_type=je.source_type,
        entry_date=je.entry_date,
        actor_id=actor_id,
    )
    for ln in je.lines:
        acc = locked_accounts[ln.account_id]
        if not acc.is_active:
            raise ConflictError(f"Account '{acc.code}' is inactive")
        if acc.normal_balance == NormalBalance.DEBIT.value:
            acc.current_balance = quantize_money(acc.current_balance + ln.debit - ln.credit)
        else:
            acc.current_balance = quantize_money(acc.current_balance + ln.credit - ln.debit)

    je.status = JournalStatus.POSTED.value
    je.posted_by = actor_id
    je.posted_at = datetime.now(UTC)
    record_audit(
        db,
        actor_id=actor_id,
        action="journal_entry.post",
        entity_type="journal_entry",
        entity_id=str(je.id),
        details={"entry_number": je.entry_number},
    )
    db.commit()
    return _load_journal(db, je.id, scope)


def delete_draft_journal_entry(
    db: Session,
    entry_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> None:
    """Allow deleting DRAFT entries only; posted/reversed journals are strictly immutable."""
    je = db.scalar(
        select(JournalEntry).where(JournalEntry.id == entry_id).with_for_update()
    )
    if je is None:
        raise NotFoundError("Journal entry not found")
    _assert_journal_write_access(scope, je.branch_id)
    if je.status != JournalStatus.DRAFT.value:
        raise ConflictError(
            f"Posted journal '{je.entry_number}' cannot be deleted; use Reversal instead."
        )
    num = je.entry_number
    db.delete(je)
    record_audit(
        db,
        actor_id=actor_id,
        action="journal_entry.delete_draft",
        entity_type="journal_entry",
        entity_id=str(entry_id),
        details={"entry_number": num},
    )
    db.commit()


def reverse_journal_entry(
    db: Session,
    entry_id: uuid.UUID,
    payload: JournalEntryReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> JournalEntryOut:
    """Create a balanced compensating reversal JE and mark original REVERSED."""
    original = db.scalar(
        select(JournalEntry)
        .options(joinedload(JournalEntry.lines))
        .where(JournalEntry.id == entry_id)
        .with_for_update(of=JournalEntry)
    )
    if original is None:
        raise NotFoundError("Journal entry not found")
    _assert_journal_write_access(scope, original.branch_id)
    if original.status != JournalStatus.POSTED.value:
        raise ConflictError(
            f"Journal '{original.entry_number}' has status '{original.status}' "
            "and cannot be reversed"
        )
    if original.source_type not in DIRECTLY_REVERSIBLE_SOURCE_TYPES:
        raise ConflictError(
            f"Journal '{original.entry_number}' was posted by a "
            f"'{original.source_type}' document; reverse that document instead so "
            "its subledger stays in sync with the general ledger"
        )
    if db.scalar(
        select(JournalEntry.id)
        .where(JournalEntry.reversed_entry_id == original.id)
        .limit(1)
    ):
        raise ConflictError(f"Journal '{original.entry_number}' has already been reversed")

    rev_date = payload.reversal_date or business_today()
    rev_lines = [
        JournalLineInput(
            account_id=ln.account_id,
            debit=ln.credit,
            credit=ln.debit,
            recipient_id=ln.recipient_id,
            location_id=ln.location_id,
            item_id=ln.item_id,
            branch_id=ln.branch_id,
            description=f"Reversal of {original.entry_number}: {ln.description or ''}".strip(),
        )
        for ln in original.lines
    ]
    rev_je = create_and_post_journal_entry(
        db,
        entry_date=rev_date,
        memo=f"Reversal of {original.entry_number}: {payload.reason.strip()}",
        lines=rev_lines,
        source_type=JournalSourceType.REVERSAL,
        source_id=str(original.id),
        source_reference=original.entry_number,
        reversed_entry_id=original.id,
        actor_id=actor_id,
        branch_id=original.branch_id,
        post_immediately=True,
        commit=False,
    )
    original.status = JournalStatus.REVERSED.value
    record_audit(
        db,
        actor_id=actor_id,
        action="journal_entry.reverse",
        entity_type="journal_entry",
        entity_id=str(original.id),
        details={
            "original_entry": original.entry_number,
            "reversal_entry": rev_je.entry_number,
            "reason": payload.reason.strip(),
        },
    )
    db.commit()
    return _load_journal(db, rev_je.id, scope)


def list_journal_entries(
    db: Session,
    *,
    account_id: uuid.UUID | None = None,
    source_type: str | None = None,
    status_filter: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 100,
    scope: BranchScope | None = None,
) -> list[JournalEntryOut]:
    bootstrap_accounting_defaults(db)
    stmt = (
        select(JournalEntry)
        .options(
            joinedload(JournalEntry.period),
            joinedload(JournalEntry.lines).joinedload(JournalLine.account),
        )
        .order_by(JournalEntry.entry_date.desc(), JournalEntry.created_at.desc())
        .limit(limit)
    )
    if scope is not None and not (scope.is_all and scope.is_group):
        stmt = stmt.where(_journal_visible_clause(scope))
    if status_filter:
        stmt = stmt.where(JournalEntry.status == status_filter)
    if source_type:
        stmt = stmt.where(JournalEntry.source_type == source_type)
    if date_from:
        stmt = stmt.where(JournalEntry.entry_date >= date_from)
    if date_to:
        stmt = stmt.where(JournalEntry.entry_date <= date_to)
    if account_id is not None:
        sub = select(JournalLine.journal_entry_id).where(
            JournalLine.account_id == account_id
        )
        stmt = stmt.where(JournalEntry.id.in_(sub))

    entries = list(db.scalars(stmt).unique().all())
    user_ids: set[uuid.UUID] = set()
    for je in entries:
        user_ids.add(je.created_by)
        if je.posted_by:
            user_ids.add(je.posted_by)

    from app.models.auth import User

    users = (
        {
            u.id: u.username
            for u in db.scalars(select(User).where(User.id.in_(list(user_ids)))).all()
        }
        if user_ids
        else {}
    )
    return [_to_journal_out(je, users, scope) for je in entries]


def get_journal_entry(
    db: Session, entry_id: uuid.UUID, scope: BranchScope | None = None
) -> JournalEntryOut:
    return _load_journal(db, entry_id, scope)


def _drawer_discrepancies(db: Session) -> list[AccountLedgerDiscrepancy]:
    """A drawer account holds exactly the lines of its open session, and nothing when closed."""
    in_session = dict(
        db.execute(
            select(
                DrawerSession.counter_id, func.sum(JournalLine.debit - JournalLine.credit)
            )
            .join(JournalLine, JournalLine.drawer_session_id == DrawerSession.id)
            .where(DrawerSession.status == DrawerSessionStatus.OPEN.value)
            .group_by(DrawerSession.counter_id)
        )
        .tuples()
        .all()
    )
    out: list[AccountLedgerDiscrepancy] = []
    for counter, acc in db.execute(
        select(Counter, Account)
        .join(Account, Account.id == Counter.cash_account_id)
        .order_by(Account.code)
        .execution_options(populate_existing=True)
    ).tuples():
        expected = quantize_money(Decimal(in_session.get(counter.id, 0)))
        if acc.current_balance != expected:
            out.append(
                AccountLedgerDiscrepancy(
                    account_id=acc.id,
                    account_code=acc.code,
                    account_name=acc.name,
                    projected_balance=acc.current_balance,
                    ledger_balance=expected,
                    difference=acc.current_balance - expected,
                )
            )
    return out


def reconcile_general_ledger(db: Session) -> GlReconciliationOut:
    """Verify Debits == Credits, account balances vs. lines, and Inventory GL alignment."""
    bootstrap_accounting_defaults(db)
    posted_statuses = (JournalStatus.POSTED.value, JournalStatus.REVERSED.value)

    totals = db.execute(
        select(
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
        .where(JournalEntry.status.in_(posted_statuses))
    ).one()
    total_debits = quantize_money(Decimal(totals[0]))
    total_credits = quantize_money(Decimal(totals[1]))

    # Every journal balances per branch, so every branch's ledger must balance as well.
    branch_imbalances: list[BranchLedgerImbalance] = []
    for bid, code, b_debit, b_credit in db.execute(
        select(
            JournalLine.branch_id,
            Branch.code,
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
        .join(Branch, JournalLine.branch_id == Branch.id)
        .where(JournalEntry.status.in_(posted_statuses))
        .group_by(JournalLine.branch_id, Branch.code)
        .order_by(Branch.code.asc())
    ).all():
        b_d = quantize_money(Decimal(b_debit))
        b_c = quantize_money(Decimal(b_credit))
        if b_d != b_c:
            branch_imbalances.append(
                BranchLedgerImbalance(
                    branch_id=bid,
                    branch_code=code,
                    total_debits=b_d,
                    total_credits=b_c,
                    difference=quantize_money(b_d - b_c),
                )
            )

    by_account_rows = db.execute(
        select(
            JournalLine.account_id,
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
        .where(JournalEntry.status.in_(posted_statuses))
        .group_by(JournalLine.account_id)
    ).all()
    ledger_dc: dict[uuid.UUID, tuple[Decimal, Decimal]] = {
        row[0]: (Decimal(row[1]), Decimal(row[2])) for row in by_account_rows
    }

    accounts = db.scalars(select(Account).order_by(Account.code.asc())).all()
    discrepancies: list[AccountLedgerDiscrepancy] = []
    inventory_gl_balance = Decimal("0")

    for acc in accounts:
        d, c = ledger_dc.get(acc.id, (Decimal("0"), Decimal("0")))
        expected = quantize_money(
            (d - c) if acc.normal_balance == NormalBalance.DEBIT.value else (c - d)
        )
        if acc.current_balance != expected:
            discrepancies.append(
                AccountLedgerDiscrepancy(
                    account_id=acc.id,
                    account_code=acc.code,
                    account_name=acc.name,
                    projected_balance=acc.current_balance,
                    ledger_balance=expected,
                    difference=acc.current_balance - expected,
                )
            )
        if acc.account_subtype == AccountSubtype.INVENTORY.value:
            inventory_gl_balance += acc.current_balance

    subledger_raw = db.scalar(
        select(
            func.coalesce(
                func.sum(InventoryBalance.quantity_on_hand * InventoryBalance.unit_cost), 0
            )
        )
        .join(InventoryItem, InventoryBalance.item_id == InventoryItem.id)
        .where(InventoryItem.item_type != "service")
    )
    subledger_val = quantize_money(Decimal(subledger_raw or 0))
    inventory_gl_balance = quantize_money(inventory_gl_balance)
    variance = quantize_money(subledger_val - inventory_gl_balance)

    drawer_discrepancies = _drawer_discrepancies(db)

    _ = Location
    return GlReconciliationOut(
        is_balanced=(total_debits == total_credits and not branch_imbalances),
        total_posted_debits=total_debits,
        total_posted_credits=total_credits,
        branch_imbalances=branch_imbalances,
        accounts_reconciled=len(discrepancies) == 0,
        account_discrepancies=discrepancies,
        inventory_subledger_value=subledger_val,
        inventory_gl_balance=inventory_gl_balance,
        inventory_gl_variance=variance,
        drawer_discrepancies=drawer_discrepancies,
    )


def get_settings_for_account_resolution(db: Session) -> dict[str, Any]:
    bootstrap_accounting_defaults(db)
    s = get_system_settings(db)
    return {
        "inventory": s.default_inventory_account_id,
        "inventory_in_transit": s.default_inventory_in_transit_account_id,
        "grni": s.default_grni_account_id,
        "ap": s.default_ap_account_id,
        "ar": s.default_ar_account_id,
        "sales": s.default_sales_account_id,
        "cogs": s.default_cogs_account_id,
        "opening_equity": s.default_opening_equity_account_id,
        "retained_earnings": s.default_retained_earnings_account_id,
        "inventory_adj": s.default_inventory_adj_account_id,
        "bank": s.default_bank_account_id,
        "ppv": s.default_ppv_account_id,
        "unbilled_clearing": s.default_unbilled_clearing_account_id,
        "sni": s.default_sni_account_id,
        "sales_returns": s.default_sales_returns_account_id,
        "interbranch_clearing": s.default_interbranch_clearing_account_id,
        "negative_stock": s.default_negative_stock_account_id,
        "samples": s.default_samples_account_id,
        "payment_charges": s.default_payment_charge_account_id,
        "cash_over_short": s.default_cash_over_short_account_id,
    }
