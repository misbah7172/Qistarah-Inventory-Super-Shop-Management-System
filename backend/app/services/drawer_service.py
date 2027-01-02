"""Cash drawers: open with counted change money, move cash to and from the safe, count and close.

Lock order: idempotency key, ``lock_branch_cash``, counter, drawer session, accounts, numbers. The
session is locked ``FOR NO KEY UPDATE`` when it closes: an expense that holds the drawer account
needs a key-share lock on the session for its foreign key, and a full lock would deadlock with it.

Closing books everything to the safe, so a closed drawer always has the balance 0. A difference
goes to Cash Over / Short.
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain import pricing
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    BankTransactionType,
    DrawerSessionStatus,
    JournalSourceType,
    JournalStatus,
    PeriodStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.models.accounting import Account, AccountingPeriod, JournalEntry, JournalLine
from app.models.auth import User
from app.models.branch import Branch
from app.models.cash import Counter, DrawerSession, PaymentMode
from app.models.sales import CustomerPayment, CustomerRefund
from app.schemas.accounting import JournalLineInput
from app.schemas.banking import BankTransactionCreateRequest
from app.schemas.cash import (
    CashMoveOut,
    CashMoveRequest,
    CurrentDrawerOut,
    DrawerCloseRequest,
    DrawerFlowOut,
    DrawerOpenRequest,
    DrawerSessionOut,
    MethodTotalOut,
)
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    ensure_fiscal_year_of_today,
    find_open_period,
    lock_accounts,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.banking_service import create_bank_transaction
from app.services.branch_guard import assert_record_in_scope, branch_codes
from app.services.cash_guard import (
    OPEN,
    branch_uses_drawers,
    last_closed_day,
    lock_branch_cash,
    open_session_of,
    shop_day,
)
from app.services.counter_service import SAFE_FIRST
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings

DRAWER_PREFIX = "QST-DRW"
DAY_CLOSE = "pos:day_close"
NOT_FOUND = "Cash drawer not found"
ZERO = Decimal("0")
CLOSED = DrawerSessionStatus.CLOSED.value


def require_key(key: str | None) -> str:
    """These requests move cash, so a retry must be recognised."""
    if key is None or not key.strip():
        raise ValidationDomainError("The Idempotency-Key header is required")
    return key.strip()


# ---------------------------------------------------------------------------------- output


def method_totals(
    db: Session,
    *,
    session_id: uuid.UUID | None = None,
    branch_id: uuid.UUID | None = None,
    day: date | None = None,
) -> list[MethodTotalOut]:
    """Posted customer payments and refunds per payment method, of a drawer or of a branch day.
    Older payments without a method go together."""
    if session_id is not None:
        conditions = [CustomerPayment.drawer_session_id == session_id]
        returned = [CustomerRefund.drawer_session_id == session_id]
    else:
        conditions = [CustomerPayment.branch_id == branch_id, CustomerPayment.payment_date == day]
        returned = [CustomerRefund.branch_id == branch_id, CustomerRefund.refund_date == day]
    rows = db.execute(
        select(
            CustomerPayment.payment_mode_id,
            func.coalesce(PaymentMode.name, "Without a payment method"),
            func.count(),
            func.sum(CustomerPayment.total_amount),
            func.sum(CustomerPayment.charge_amount),
        )
        .outerjoin(PaymentMode, PaymentMode.id == CustomerPayment.payment_mode_id)
        .where(CustomerPayment.status == "posted", *conditions)
        .group_by(CustomerPayment.payment_mode_id, PaymentMode.name, PaymentMode.sort_order)
        .order_by(PaymentMode.sort_order.nulls_last())
    ).all()
    out = [
        MethodTotalOut(payment_mode_id=mode, name=name, count=count, amount=amount, charge=charge)
        for mode, name, count, amount, charge in rows
    ]
    refunds = db.execute(
        select(CustomerRefund.payment_mode_id, PaymentMode.name, func.sum(CustomerRefund.amount))
        .join(PaymentMode, PaymentMode.id == CustomerRefund.payment_mode_id)
        .where(CustomerRefund.status == "posted", *returned)
        .group_by(CustomerRefund.payment_mode_id, PaymentMode.name, PaymentMode.sort_order)
        .order_by(PaymentMode.sort_order)
    ).all()
    for mode, name, amount in refunds:
        row = next((m for m in out if m.payment_mode_id == mode), None)
        if row is None:
            row = MethodTotalOut(
                payment_mode_id=mode, name=name, count=0, amount=Decimal("0"), charge=Decimal("0")
            )
            out.append(row)
        row.refunded = amount
    return out


def _flows(db: Session, session: DrawerSession) -> list[DrawerFlowOut]:
    """Cash in and out of the drawer by kind of document, without the closing."""
    skip = {session.opening_journal_entry_id, session.closing_journal_entry_id} - {None}
    stmt = (
        select(JournalEntry.source_type, func.sum(JournalLine.debit - JournalLine.credit))
        .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
        .where(JournalLine.drawer_session_id == session.id)
        .group_by(JournalEntry.source_type)
        .order_by(JournalEntry.source_type)
    )
    # A reopened drawer has a closing and its reversal; both leave the picture together.
    closings = select(JournalEntry.id).where(
        JournalEntry.source_type == JournalSourceType.DRAWER_SESSION.value,
        JournalEntry.source_id == str(session.id),
    )
    stmt = stmt.where(
        JournalEntry.id.not_in(closings),
        JournalEntry.reversed_entry_id.is_(None) | JournalEntry.reversed_entry_id.not_in(closings),
    )
    if skip:
        stmt = stmt.where(JournalEntry.id.not_in(skip))
    return [DrawerFlowOut(kind=kind, amount=amount) for kind, amount in db.execute(stmt).all()]


def session_out(
    db: Session,
    session: DrawerSession,
    *,
    viewer: PermissionHolder,
    codes: dict[uuid.UUID, str] | None = None,
    details: bool = False,
) -> DrawerSessionOut:
    """``expected_cash`` stays hidden while the drawer is open: the cashier counts first."""
    manager = has_permission(viewer, DAY_CLOSE)
    is_open = session.status == OPEN
    expected = session.expected_cash
    if is_open:
        expected = (
            db.scalar(
                select(Account.current_balance).where(
                    Account.id == session.counter.cash_account_id
                )
            )
            if manager
            else None
        )
    counted = session.counted_cash
    return DrawerSessionOut(
        id=session.id,
        number=session.number,
        counter_id=session.counter_id,
        counter_code=session.counter.code,
        counter_name=session.counter.name,
        cash_account_id=session.counter.cash_account_id,
        branch_id=session.branch_id,
        branch_code=(codes if codes is not None else branch_codes(db)).get(session.branch_id, ""),
        business_date=session.business_date,
        status=DrawerSessionStatus(session.status),
        opened_by=session.opened_by,
        opened_by_name=session.opener.full_name,
        opened_at=session.opened_at,
        opening_float=session.opening_float,
        expected_cash=expected,
        counted_cash=counted,
        difference=(
            quantize_money(counted - expected)
            if not is_open and counted is not None and expected is not None
            else None
        ),
        denominations=session.denominations,
        note=session.note,
        closed_by_name=session.closer.full_name if session.closer else None,
        closed_at=session.closed_at,
        is_day_over=is_open and shop_day(db) > session.business_date,
        flows=_flows(db, session) if details and manager else None,
        methods=(
            method_totals(db, session_id=session.id)
            if details and (manager or not is_open)
            else None
        ),
    )


def _query() -> Any:
    return select(DrawerSession).options(
        joinedload(DrawerSession.counter),
        joinedload(DrawerSession.opener),
        joinedload(DrawerSession.closer),
    )


def _load(db: Session, session_id: uuid.UUID) -> DrawerSession:
    session: DrawerSession | None = db.scalar(
        _query().where(DrawerSession.id == session_id).execution_options(populate_existing=True)
    )
    if session is None:
        raise NotFoundError(NOT_FOUND)
    return session


def _assert_may_see(
    db: Session,
    session_id: uuid.UUID,
    *,
    actor: User,
    scope: BranchScope,
    for_write: bool,
) -> uuid.UUID:
    """The branch of a session that the user may use: the own one, or any of the branch with
    ``pos:day_close``. Everything else reads like "not found"."""
    row = db.execute(
        select(DrawerSession.branch_id, DrawerSession.opened_by).where(
            DrawerSession.id == session_id
        )
    ).first()
    assert_record_in_scope(
        scope, row.branch_id if row else None, for_write=for_write, message=NOT_FOUND
    )
    assert row is not None
    if row.opened_by != actor.id and not has_permission(actor, DAY_CLOSE):
        raise NotFoundError(NOT_FOUND)
    branch_id: uuid.UUID = row.branch_id
    return branch_id


def get_session(
    db: Session, session_id: uuid.UUID, *, actor: User, scope: BranchScope
) -> DrawerSessionOut:
    _assert_may_see(db, session_id, actor=actor, scope=scope, for_write=False)
    return session_out(db, _load(db, session_id), viewer=actor, details=True)


def list_sessions(
    db: Session,
    *,
    actor: User,
    scope: BranchScope,
    date_from: date | None = None,
    date_to: date | None = None,
    counter_id: uuid.UUID | None = None,
    limit: int = 100,
) -> list[DrawerSessionOut]:
    stmt = scope.filter(_query(), DrawerSession.branch_id)
    if not has_permission(actor, DAY_CLOSE):
        stmt = stmt.where(DrawerSession.opened_by == actor.id)
    if date_from is not None:
        stmt = stmt.where(DrawerSession.business_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(DrawerSession.business_date <= date_to)
    if counter_id is not None:
        stmt = stmt.where(DrawerSession.counter_id == counter_id)
    stmt = stmt.order_by(DrawerSession.opened_at.desc()).limit(limit)
    codes = branch_codes(db)
    return [session_out(db, s, viewer=actor, codes=codes) for s in db.scalars(stmt)]


def current_drawer(db: Session, *, actor: User, scope: BranchScope) -> CurrentDrawerOut:
    """The own open drawer. It is shown in every branch, because it blocks opening another."""
    session = open_session_of(db, actor.id)
    return CurrentDrawerOut(
        session=session_out(db, session, viewer=actor) if session is not None else None,
        branch_uses_drawers=(
            scope.active_branch_id is not None
            and branch_uses_drawers(db, scope.active_branch_id)
        ),
        shop_day=shop_day(db),
        shop_day_ends_at=get_system_settings(db).shop_day_ends_at,
    )


# -------------------------------------------------------------------------------- locking


def _lock_session(db: Session, session_id: uuid.UUID, *, shared: bool = False) -> DrawerSession:
    """``shared``: a cash move, which only has to keep the drawer open."""
    db.flush()
    stmt = select(DrawerSession.id).where(DrawerSession.id == session_id)
    db.execute(
        stmt.with_for_update(read=True) if shared else stmt.with_for_update(key_share=True)
    )
    return _load(db, session_id)


def _hold_open_period(db: Session, day: date) -> None:
    """The accounting period of the day is open and stays open until the commit: closing a
    period looks for open drawers under the full lock of the same row."""
    ensure_fiscal_year_of_today(db)
    period = find_open_period(db, day)
    status = db.scalar(
        select(AccountingPeriod.status)
        .where(AccountingPeriod.id == period.id)
        .with_for_update(read=True)
    )
    if status != PeriodStatus.OPEN.value:
        raise ConflictError(f"Accounting period '{period.name}' was just closed")


def _hold_branch(db: Session, branch_id: uuid.UUID) -> uuid.UUID:
    """The safe of an active branch; the branch cannot be switched off until the commit."""
    row = db.execute(
        select(Branch.is_active, Branch.safe_account_id)
        .where(Branch.id == branch_id)
        .with_for_update(read=True)
    ).one()
    if not row.is_active:
        raise ConflictError("This branch is switched off")
    if row.safe_account_id is None:
        raise ConflictError(SAFE_FIRST, code="safe_missing")
    safe_id: uuid.UUID = row.safe_account_id
    return safe_id


def _day_to_open(db: Session, branch_id: uuid.UUID) -> date:
    """The shop day now. When it is closed already (somebody works after the day close), the date
    of today counts, if it is later."""
    day, closed = shop_day(db), last_closed_day(db, branch_id)
    if closed is None or day > closed:
        return day
    today = pricing.business_today()
    if today > closed:
        return today
    raise ConflictError(
        f"The day {closed.isoformat()} is closed already. Reopen it, or open the drawer again "
        "tomorrow",
        code="day_closed",
    )


# ---------------------------------------------------------------------------------- open


def open_drawer(
    db: Session,
    payload: DrawerOpenRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> DrawerSessionOut:
    """Take the counted change money from the safe into the drawer."""
    key = require_key(idempotency_key)
    branch_id = scope.require_write_branch()
    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    guard = "drawer_open"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return DrawerSessionOut.model_validate(cached)

    lock_branch_cash(db, branch_id)
    counter = db.scalar(
        select(Counter)
        .where(Counter.id == payload.counter_id, Counter.branch_id == branch_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if counter is None:
        raise NotFoundError("Counter not found")
    if not counter.is_active:
        raise ConflictError(f"Counter {counter.code} is switched off")
    safe_id = _hold_branch(db, branch_id)
    _refuse_second_drawer(db, counter, actor.id)
    day = _day_to_open(db, branch_id)
    _hold_open_period(db, day)

    accounts = lock_accounts(db, [counter.cash_account_id, safe_id])
    if accounts[counter.cash_account_id].current_balance != ZERO:
        raise ConflictError(
            f"The drawer of counter {counter.code} should be empty but is not. Ask the "
            "accountant to check it before you open it"
        )
    session = DrawerSession(
        number=next_sequence_codes(db, prefix=DRAWER_PREFIX)[0],
        counter_id=counter.id,
        branch_id=branch_id,
        business_date=day,
        status=OPEN,
        opened_by=actor.id,
        opening_float=payload.opening_float,
    )
    db.add(session)
    try:
        db.flush()
    except IntegrityError as exc:  # the same person opened a drawer in another branch just now
        db.rollback()
        raise ConflictError("You already have an open cash drawer. Close it first") from exc
    session_id = session.id
    record_audit(
        db,
        actor_id=actor.id,
        action="drawer.open",
        entity_type="drawer_session",
        entity_id=str(session_id),
        details={
            "number": session.number,
            "counter": counter.code,
            "business_date": day.isoformat(),
            "opening_float": str(payload.opening_float),
        },
    )
    if payload.opening_float > ZERO:
        moved = create_bank_transaction(
            db,
            BankTransactionCreateRequest(
                transaction_type=BankTransactionType.TRANSFER,
                bank_account_id=safe_id,
                to_bank_account_id=counter.cash_account_id,
                transaction_date=day,
                amount=payload.opening_float,
                reference_number=session.number,
                memo=f"Change money for counter {counter.code}, {session.number}",
            ),
            actor_id=actor.id,
            scope=scope,
            commit=False,
        )
        session = _load(db, session_id)
        session.opening_journal_entry_id = moved.journal_entry_id
        db.flush()
    out = session_out(db, _load(db, session_id), viewer=actor)
    _store(db, guard, key, req_hash, out, actor)
    db.commit()
    return out


def _refuse_second_drawer(
    db: Session, counter: Counter, user_id: uuid.UUID, *, reopening: bool = False
) -> None:
    """One person per counter, and one drawer per person."""
    taken = db.scalar(
        _query().where(DrawerSession.counter_id == counter.id, DrawerSession.status == OPEN)
    )
    if taken is not None:
        raise ConflictError(
            f"Counter {counter.code} is already open by {taken.opener.full_name}",
            code="counter_open",
        )
    own = open_session_of(db, user_id)
    if own is not None:
        who = "This person already has" if reopening else "You already have"
        raise ConflictError(
            f"{who} an open cash drawer (counter {own.counter.code}). Close it first",
            code="drawer_open",
        )


def _store(
    db: Session, guard: str, key: str, req_hash: str, out: Any, actor: User, status: int = 201
) -> None:
    store_idempotency_result(
        db,
        scope=guard,
        key=key,
        request_hash=req_hash,
        status_code=status,
        response_body=out.model_dump(mode="json"),
        actor_id=actor.id,
    )


# ---------------------------------------------------------------------------- cash moves


def move_cash(
    db: Session,
    session_id: uuid.UUID,
    payload: CashMoveRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> CashMoveOut:
    """Cash to the safe during the day, or more change money from it."""
    key = require_key(idempotency_key)
    branch_id = _assert_may_see(db, session_id, actor=actor, scope=scope, for_write=True)
    bootstrap_accounting_defaults(db)
    guard = "drawer_move"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "session": str(session_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return CashMoveOut.model_validate(cached)

    session = _lock_session(db, session_id, shared=True)
    if session.status != OPEN:
        raise ConflictError("This cash drawer is closed", code="drawer_closed")
    safe_id = _hold_branch(db, branch_id)
    drawer_id = session.counter.cash_account_id
    to_safe = payload.direction == "to_safe"
    text = "Cash to the safe" if to_safe else "Change money from the safe"
    moved = create_bank_transaction(
        db,
        BankTransactionCreateRequest(
            transaction_type=BankTransactionType.TRANSFER,
            bank_account_id=drawer_id if to_safe else safe_id,
            to_bank_account_id=safe_id if to_safe else drawer_id,
            transaction_date=session.business_date,
            amount=payload.amount,
            reference_number=session.number,
            memo=f"{text}, {session.number}" + (f": {payload.note}" if payload.note else ""),
        ),
        actor_id=actor.id,
        scope=scope,
        commit=False,
    )
    out = CashMoveOut(
        session=session_out(db, _load(db, session_id), viewer=actor),
        transaction_number=moved.transaction_number,
        amount=payload.amount,
    )
    _store(db, guard, key, req_hash, out, actor)
    db.commit()
    return out


# --------------------------------------------------------------------------------- close


def close_drawer(
    db: Session,
    session_id: uuid.UUID,
    payload: DrawerCloseRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> DrawerSessionOut:
    """Book the counted cash to the safe and the difference to Cash Over / Short. A difference
    is always accepted, so nobody can try numbers until one fits."""
    key = require_key(idempotency_key)
    branch_id = _assert_may_see(db, session_id, actor=actor, scope=scope, for_write=True)
    bootstrap_accounting_defaults(db)
    guard = "drawer_close"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "session": str(session_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return DrawerSessionOut.model_validate(cached)

    lock_branch_cash(db, branch_id)
    session = _lock_session(db, session_id)
    if session.status != OPEN:
        raise ConflictError("This cash drawer is closed already", code="drawer_closed")
    safe_id = _hold_branch(db, branch_id)
    over_short_id = get_system_settings(db).default_cash_over_short_account_id
    drawer_id = session.counter.cash_account_id
    # From here on no payment can reach the drawer, so the expected amount is final.
    accounts = lock_accounts(db, [drawer_id, safe_id, over_short_id])
    expected = quantize_money(accounts[drawer_id].current_balance)
    counted = quantize_money(payload.counted_cash)
    difference = quantize_money(counted - expected)
    if difference != ZERO and over_short_id is None:
        raise ValidationDomainError(
            "Choose the account for cash differences in the accounting settings first"
        )

    amounts: list[tuple[uuid.UUID | None, Decimal, str]] = [
        (safe_id, counted, "Counted cash to the safe"),
        (over_short_id, -difference, "Cash short" if difference < ZERO else "Cash over"),
        (drawer_id, -expected, "Cash out of the drawer"),
    ]
    lines = [
        JournalLineInput(
            account_id=account_id,
            debit=max(amount, ZERO),
            credit=max(-amount, ZERO),
            description=f"{text}, {session.number}",
        )
        for account_id, amount, text in amounts
        if account_id is not None and amount != ZERO
    ]
    journal_id: uuid.UUID | None = None
    if lines:
        journal_id = create_and_post_journal_entry(
            db,
            entry_date=session.business_date,
            memo=f"Close cash drawer {session.number}, counter {session.counter.code}",
            lines=lines,
            source_type=JournalSourceType.DRAWER_SESSION,
            source_id=str(session.id),
            source_reference=session.number,
            actor_id=actor.id,
            branch_id=branch_id,
            commit=False,
        ).id
    session.status = CLOSED
    session.expected_cash = expected
    session.counted_cash = counted
    session.denominations = (
        {note: str(count) for note, count in payload.denominations.items() if count}
        if payload.denominations is not None
        else None
    )
    session.note = payload.note or None
    session.closed_by = actor.id
    session.closed_at = datetime.now(UTC)
    session.closing_journal_entry_id = journal_id
    record_audit(
        db,
        actor_id=actor.id,
        action="drawer.close",
        entity_type="drawer_session",
        entity_id=str(session.id),
        details={
            "number": session.number,
            "counter": session.counter.code,
            "business_date": session.business_date.isoformat(),
            "expected_cash": str(expected),
            "counted_cash": str(counted),
            "difference": str(difference),
            "note": session.note,
        },
    )
    db.flush()
    out = session_out(db, _load(db, session_id), viewer=actor, details=True)
    _store(db, guard, key, req_hash, out, actor, status=200)
    db.commit()
    return out


def reopen_drawer(
    db: Session,
    session_id: uuid.UUID,
    reason: str,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> DrawerSessionOut:
    """Take the closing back, so that a mistake can be corrected and the drawer counted again."""
    key = require_key(idempotency_key)
    branch_id = _assert_may_see(db, session_id, actor=actor, scope=scope, for_write=True)
    guard = "drawer_reopen"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "session": str(session_id), "reason": reason}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return DrawerSessionOut.model_validate(cached)

    lock_branch_cash(db, branch_id)
    counter_id = db.scalar(select(DrawerSession.counter_id).where(DrawerSession.id == session_id))
    counter = db.scalars(
        select(Counter).where(Counter.id == counter_id).with_for_update(key_share=True)
    ).one()
    session = _lock_session(db, session_id)
    if session.status == OPEN:
        raise ConflictError("This cash drawer is open already")
    if not counter.is_active:
        raise ConflictError(f"Counter {counter.code} is switched off")
    closed = last_closed_day(db, branch_id)
    if closed is not None and session.business_date <= closed:
        raise ConflictError(
            f"The day {closed.isoformat()} is closed. Reopen the day first", code="day_closed"
        )
    _refuse_second_drawer(db, counter, session.opened_by, reopening=True)
    _hold_branch(db, branch_id)
    _hold_open_period(db, session.business_date)

    closing_id = session.closing_journal_entry_id
    details = {
        "number": session.number,
        "counter": counter.code,
        "business_date": session.business_date.isoformat(),
        "expected_cash": str(session.expected_cash),
        "counted_cash": str(session.counted_cash),
        "denominations": session.denominations,
        "closed_by": str(session.closed_by),
        "note": session.note,
        "reason": reason,
    }
    session.status = OPEN
    session.expected_cash = session.counted_cash = session.denominations = None
    session.closed_by = session.closed_at = session.closing_journal_entry_id = None
    session.note = None
    try:
        db.flush()  # the posting engine must see the open drawer
    except IntegrityError as exc:  # the opener opened a drawer in another branch just now
        db.rollback()
        raise ConflictError(
            "This person already has an open cash drawer. Close it first", code="drawer_open"
        ) from exc
    if closing_id is not None:
        lines = db.scalars(
            select(JournalLine)
            .where(JournalLine.journal_entry_id == closing_id)
            .order_by(JournalLine.line_no)
        ).all()
        create_and_post_journal_entry(
            db,
            entry_date=session.business_date,
            memo=f"Reopen cash drawer {session.number}: {reason}",
            lines=[
                JournalLineInput(
                    account_id=line.account_id,
                    debit=line.credit,
                    credit=line.debit,
                    branch_id=line.branch_id,
                    description=f"Reopened: {line.description or ''}"[:500],
                )
                for line in lines
            ],
            source_type=JournalSourceType.REVERSAL,
            source_id=str(session.id),
            source_reference=session.number,
            reversed_entry_id=closing_id,
            actor_id=actor.id,
            branch_id=branch_id,
            commit=False,
        )
        closing = db.get(JournalEntry, closing_id)
        assert closing is not None
        closing.status = JournalStatus.REVERSED.value
    record_audit(
        db,
        actor_id=actor.id,
        action="drawer.reopen",
        entity_type="drawer_session",
        entity_id=str(session.id),
        details=details,
    )
    db.flush()
    out = session_out(db, _load(db, session_id), viewer=actor, details=True)
    _store(db, guard, key, req_hash, out, actor, status=200)
    db.commit()
    return out

