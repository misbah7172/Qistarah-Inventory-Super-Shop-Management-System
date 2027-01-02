"""Cash book and bank book: money in and out of the money accounts, from the posted journals.

A book is one account, or all accounts of a group together. It has one row per journal entry with
the net change, so cash that goes from a drawer to the safe is in the book of each, but not in the
book of all cash. Everything follows the branch of the journal lines. Nothing is written here.
"""

import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Subquery, func, select
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from app.core.exceptions import NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import AccountSubtype, PaymentModeKind
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.auth import User
from app.models.banking import BankTransaction
from app.models.branch import Branch
from app.models.cash import Counter, PaymentMode
from app.models.payables import Expense, VendorPayment
from app.models.sales import (
    CustomerPayment,
    CustomerPaymentAllocation,
    CustomerRefund,
    SalesInvoice,
)
from app.models.shipment import Recipient
from app.models.vendor_advances import VendorAdvance
from app.schemas.cash_book import (
    BookAccountOut,
    BookDayOut,
    BookEntryOut,
    BookGroup,
    BookGroupOut,
    BookKindOut,
    CashBookOut,
    CashBookOverviewOut,
)
from app.services.accounting_service import bootstrap_accounting_defaults, quantize_money
from app.services.banking_service import EFFECTIVE_JOURNAL_STATUSES
from app.services.branch_guard import branch_codes, describe_scope
from app.services.cash_guard import shop_day

ZERO = Decimal("0")
MAX_DAYS = 366
MAX_PAGE = 1000
PORTION = 20_000
# The seeded "Cash on Hand" account (``is_system``).
CASH_ON_HAND = "1000"


@dataclass(frozen=True)
class MoneyAccount:
    account: Account
    group: BookGroup
    drawer: Counter | None
    # A safe of other branches only: shown when this scope has entries on it.
    foreign_safe: bool


def _money_accounts(db: Session, scope: BranchScope) -> dict[uuid.UUID, MoneyAccount]:
    """Money accounts of the scope. The group comes from the setup of counters, safes and payment
    methods, never from the name of an account."""
    bootstrap_accounting_defaults(db)
    drawers = {c.cash_account_id: c for c in db.scalars(select(Counter))}
    safes: dict[uuid.UUID, list[uuid.UUID]] = {}
    for branch_id, safe_id in db.execute(
        select(Branch.id, Branch.safe_account_id).where(Branch.safe_account_id.is_not(None))
    ).tuples():
        assert safe_id is not None
        safes.setdefault(safe_id, []).append(branch_id)
    kinds: dict[uuid.UUID, set[str]] = {}
    for settlement_id, kind in db.execute(
        select(PaymentMode.settlement_account_id, PaymentMode.kind).where(
            PaymentMode.settlement_account_id.is_not(None)
        )
    ).tuples():
        assert settlement_id is not None
        kinds.setdefault(settlement_id, set()).add(kind)

    out: dict[uuid.UUID, MoneyAccount] = {}
    for acc in db.scalars(
        select(Account)
        .where(Account.account_subtype == AccountSubtype.CASH_BANK.value)
        .order_by(Account.code)
    ):
        drawer = drawers.get(acc.id)
        if drawer is not None and not scope.is_visible(drawer.branch_id):
            continue
        owners = safes.get(acc.id, [])
        seeded_cash = acc.is_system and acc.code == CASH_ON_HAND
        if drawer is not None or owners or seeded_cash:
            group = BookGroup.CASH
        elif kinds.get(acc.id) == {PaymentModeKind.MFS.value}:
            group = BookGroup.WALLET
        else:
            group = BookGroup.BANK
        out[acc.id] = MoneyAccount(
            account=acc,
            group=group,
            drawer=drawer,
            foreign_safe=bool(owners) and not any(scope.is_visible(b) for b in owners),
        )
    return out


def _range(db: Session, start: date | None, end: date | None) -> tuple[date, date]:
    """Without dates: the shop day of now."""
    last = end or (max(start, shop_day(db)) if start else shop_day(db))
    first = start or last
    if first > last:
        raise ValidationDomainError("The first day must be on or before the last day")
    if (last - first).days >= MAX_DAYS:
        raise ValidationDomainError("Choose at most one year")
    return first, last


NET = JournalLine.debit - JournalLine.credit


def _lines_of(ids: Collection[uuid.UUID], scope: BranchScope) -> tuple[ColumnElement[bool], ...]:
    return (
        JournalLine.account_id.in_(ids),
        JournalEntry.status.in_(EFFECTIVE_JOURNAL_STATUSES),
        scope.clause(JournalLine.branch_id),
    )


def _opening(
    db: Session, ids: Collection[uuid.UUID], first: date, scope: BranchScope
) -> dict[uuid.UUID, Decimal]:
    rows = db.execute(
        select(JournalLine.account_id, func.sum(NET))
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(*_lines_of(ids, scope), JournalEntry.entry_date < first)
        .group_by(JournalLine.account_id)
    ).tuples()
    return {account_id: Decimal(total or 0) for account_id, total in rows}


def _per_entry(
    ids: Collection[uuid.UUID], first: date, last: date, scope: BranchScope,
    key: InstrumentedAttribute[Any] | None = None,
) -> Subquery:
    """Net change per journal entry (and ``key``) of these accounts together."""
    keys = [] if key is None else [key.label("key")]
    return (
        select(
            *keys,
            JournalEntry.id.label("entry_id"),
            JournalEntry.entry_date.label("day"),
            JournalEntry.entry_number.label("number"),
            JournalEntry.source_type.label("source_type"),
            func.sum(NET).label("net"),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(*_lines_of(ids, scope), JournalEntry.entry_date.between(first, last))
        .group_by(*([] if key is None else [key]), JournalEntry.id)
        .subquery()
    )


def _in_out(nets: Subquery) -> tuple[ColumnElement[Decimal], ColumnElement[Decimal]]:
    net = nets.c.net
    return (
        func.coalesce(func.sum(net).filter(net > 0), 0),
        func.coalesce(-func.sum(net).filter(net < 0), 0),
    )


def _whole_company(db: Session, scope: BranchScope) -> bool:
    return all(scope.is_visible(branch_id) for branch_id in db.scalars(select(Branch.id)))


# ---------------------------------------------------------------------------- all accounts


def cash_book_overview(
    db: Session, start: date | None, end: date | None, *, scope: BranchScope
) -> CashBookOverviewOut:
    first, last = _range(db, start, end)
    found = _money_accounts(db, scope)
    opening = _opening(db, found, first, scope)
    by_account = _per_entry(found, first, last, scope, JournalLine.account_id)
    moved = {
        key: (Decimal(a), Decimal(b))
        for key, a, b in db.execute(
            select(by_account.c.key, *_in_out(by_account)).group_by(by_account.c.key)
        ).tuples()
    }
    codes = branch_codes(db)
    accounts: list[BookAccountOut] = []
    for account_id, m in found.items():
        used = opening.get(account_id, ZERO) != ZERO or account_id in moved
        if not used and (m.foreign_safe or not m.account.is_active):
            continue
        start_sum = opening.get(account_id, ZERO)
        money_in, money_out = moved.get(account_id, (ZERO, ZERO))
        accounts.append(
            BookAccountOut(
                account_id=account_id, code=m.account.code, name=m.account.name, group=m.group,
                drawer_branch=codes.get(m.drawer.branch_id) if m.drawer is not None else None,
                is_active=m.account.is_active,
                opening=quantize_money(start_sum), money_in=quantize_money(money_in),
                money_out=quantize_money(money_out),
                closing=quantize_money(start_sum + money_in - money_out),
            )
        )

    groups: list[BookGroupOut] = []
    for group in BookGroup:
        ids = [a for a, m in found.items() if m.group is group]
        if not any(a.group is group for a in accounts):
            continue
        money_in, money_out = db.execute(
            select(*_in_out(_per_entry(ids, first, last, scope)))
        ).one()
        start_sum = sum((opening.get(a, ZERO) for a in ids), ZERO)
        groups.append(
            BookGroupOut(
                group=group, opening=quantize_money(start_sum),
                money_in=quantize_money(Decimal(money_in)),
                money_out=quantize_money(Decimal(money_out)),
                closing=quantize_money(start_sum + Decimal(money_in) - Decimal(money_out)),
            )
        )
    return CashBookOverviewOut(
        today=shop_day(db), date_from=first, date_to=last, accounts=accounts, groups=groups,
        whole_company=_whole_company(db, scope), branch_scope=describe_scope(db, scope),
    )


# -------------------------------------------------------------------------------- one book


@dataclass
class _Document:
    party: str | None = None
    reference: str | None = None


def _documents(db: Session, source_ids: Iterable[str]) -> dict[str, _Document]:
    """Who and which reference, from the document of an entry. A reversal has the id of the
    document it takes back, so both read the same."""
    ids: list[uuid.UUID] = []
    for value in source_ids:
        try:
            ids.append(uuid.UUID(value))
        except ValueError:
            continue
    out: dict[str, _Document] = {}
    if not ids:
        return out
    sources: tuple[tuple[Any, Any, Any], ...] = (
        (CustomerPayment, CustomerPayment.customer_id, None),
        (CustomerRefund, CustomerRefund.customer_id, None),
        (VendorPayment, VendorPayment.vendor_id, None),
        (VendorAdvance, VendorAdvance.vendor_id, None),
        (Expense, Expense.vendor_id, Expense.payee_name),
        (BankTransaction, BankTransaction.recipient_id, BankTransaction.payee_name),
    )
    for model, party_id, typed_name in sources:
        name = Recipient.name if typed_name is None else func.coalesce(typed_name, Recipient.name)
        for doc_id, party, reference in db.execute(
            select(model.id, name, model.reference_number)
            .outerjoin(Recipient, Recipient.id == party_id)
            .where(model.id.in_(ids))
        ).tuples():
            out[str(doc_id)] = _Document(party=party, reference=reference)
    return out


def _bills(db: Session, source_ids: Iterable[str], known: dict[str, _Document]) -> dict[
    str, list[str]
]:
    ids = [uuid.UUID(value) for value in source_ids if value in known]
    out: dict[str, list[str]] = {}
    if ids:
        for payment_id, number in db.execute(
            select(CustomerPaymentAllocation.payment_id, SalesInvoice.invoice_number)
            .join(SalesInvoice, SalesInvoice.id == CustomerPaymentAllocation.invoice_id)
            .where(CustomerPaymentAllocation.payment_id.in_(ids))
            .order_by(SalesInvoice.invoice_number)
        ).tuples():
            out.setdefault(str(payment_id), []).append(number)
    return out


def _note(
    db: Session, entry_ids: Collection[uuid.UUID], ids: Collection[uuid.UUID], scope: BranchScope
) -> dict[uuid.UUID, str]:
    """Words of the (first) line on the book."""
    return {
        entry_id: text
        for entry_id, text in db.execute(
            select(JournalLine.journal_entry_id, JournalLine.description)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(*_lines_of(ids, scope), JournalLine.journal_entry_id.in_(entry_ids))
            .order_by(JournalLine.journal_entry_id, JournalLine.line_no.desc())
        ).tuples()
        if text
    }


def _branches_of(
    db: Session, entry_ids: Collection[uuid.UUID], ids: Collection[uuid.UUID], scope: BranchScope
) -> dict[uuid.UUID, str]:
    return {
        entry_id: ", ".join(codes)
        for entry_id, codes in db.execute(
            select(
                JournalLine.journal_entry_id,
                func.array_agg(func.distinct(Branch.code)),
            )
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .join(Branch, Branch.id == JournalLine.branch_id)
            .where(*_lines_of(ids, scope), JournalLine.journal_entry_id.in_(entry_ids))
            .group_by(JournalLine.journal_entry_id)
        ).tuples()
    }


def cash_book(
    db: Session,
    *,
    account_id: uuid.UUID | None,
    group: BookGroup | None,
    start: date | None,
    end: date | None,
    scope: BranchScope,
    page: int = 1,
    page_size: int | None = 200,
) -> CashBookOut:
    """The book of one account or of a group. ``page_size`` None: every entry (CSV)."""
    if (account_id is None) == (group is None):
        raise ValidationDomainError("Choose one account or one group")
    first, last = _range(db, start, end)
    found = _money_accounts(db, scope)
    account: Account | None = None
    if account_id is not None:
        chosen = found.get(account_id)
        if chosen is None:
            raise NotFoundError("This account was not found")
        account, group, ids = chosen.account, chosen.group, [account_id]
    else:
        ids = [a for a, m in found.items() if m.group is group]
    assert group is not None

    opening = sum(_opening(db, ids, first, scope).values(), ZERO)
    nets = _per_entry(ids, first, last, scope)
    days: list[BookDayOut] = []
    balance = opening
    total_in = total_out = ZERO
    for day, a, b in db.execute(
        select(nets.c.day, *_in_out(nets)).group_by(nets.c.day).order_by(nets.c.day)
    ).tuples():
        day_in, day_out = Decimal(a), Decimal(b)
        if day_in == ZERO and day_out == ZERO:
            continue
        balance += day_in - day_out
        total_in += day_in
        total_out += day_out
        days.append(
            BookDayOut(
                day=day, money_in=quantize_money(day_in), money_out=quantize_money(day_out),
                balance=quantize_money(balance),
            )
        )
    kinds = [
        BookKindOut(
            source_type=kind, money_in=quantize_money(Decimal(a)),
            money_out=quantize_money(Decimal(b)),
        )
        for kind, a, b in db.execute(
            select(nets.c.source_type, *_in_out(nets))
            .where(nets.c.net != 0)
            .group_by(nets.c.source_type)
            .order_by(nets.c.source_type)
        ).tuples()
    ]
    total, left_out = db.execute(
        select(
            func.count().filter(nets.c.net != 0), func.count().filter(nets.c.net == 0)
        ).select_from(nets)
    ).one()

    order = (nets.c.day, func.length(nets.c.number), nets.c.number)
    running = (
        select(
            nets.c.entry_id,
            nets.c.net,
            func.sum(nets.c.net).over(order_by=order, rows=(None, 0)).label("running"),
            func.row_number().over(order_by=order).label("position"),
        )
        .where(nets.c.net != 0)
        .subquery()
    )
    original = aliased(JournalEntry)
    stmt = (
        select(
            JournalEntry, running.c.net, running.c.running, User.full_name, original.source_type
        )
        .join(running, running.c.entry_id == JournalEntry.id)
        .outerjoin(User, User.id == JournalEntry.created_by)
        .outerjoin(original, original.id == JournalEntry.reversed_entry_id)
        .order_by(running.c.position)
    )
    if page_size is not None:
        stmt = stmt.limit(page_size).offset((page - 1) * page_size)
    rows = db.execute(stmt).tuples().all()
    documents: dict[str, _Document] = {}
    bills: dict[str, list[str]] = {}
    notes: dict[uuid.UUID, str] = {}
    branches: dict[uuid.UUID, str] = {}
    # In portions: a statement takes at most 65,535 values (CSV of a year).
    for at in range(0, len(rows), PORTION):
        part = [je for je, *_ in rows[at : at + PORTION]]
        found_here = _documents(db, {je.source_id for je in part})
        documents.update(found_here)
        bills.update(_bills(db, {je.source_id for je in part}, found_here))
        entry_ids = [je.id for je in part]
        notes.update(_note(db, entry_ids, ids, scope))
        branches.update(_branches_of(db, entry_ids, ids, scope))
    nothing = _Document()
    return CashBookOut(
        account_id=account_id, group=group,
        code=account.code if account is not None else None,
        name=account.name if account is not None else None,
        today=shop_day(db), date_from=first, date_to=last,
        opening=quantize_money(opening), money_in=quantize_money(total_in),
        money_out=quantize_money(total_out), closing=quantize_money(balance),
        left_out=left_out, kinds=kinds, days=days,
        entries=[
            BookEntryOut(
                journal_entry_id=je.id, entry_number=je.entry_number, entry_date=je.entry_date,
                made_at=je.created_at, made_by=maker or "",
                branch_code=branches.get(je.id, ""),
                source_type=je.source_type, undoes=undoes, document=je.source_reference,
                bills=bills.get(je.source_id, []),
                party=documents.get(je.source_id, nothing).party,
                reference=documents.get(je.source_id, nothing).reference,
                note=notes.get(je.id) or je.memo,
                money_in=quantize_money(max(net, ZERO)),
                money_out=quantize_money(max(-net, ZERO)),
                balance=quantize_money(opening + Decimal(run)),
            )
            for je, net, run, maker, undoes in rows
        ],
        total=total, page=page, page_size=page_size or total,
        whole_company=_whole_company(db, scope), branch_scope=describe_scope(db, scope),
    )
