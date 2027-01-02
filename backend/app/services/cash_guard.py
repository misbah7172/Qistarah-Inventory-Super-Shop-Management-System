"""Rules for journal lines on a cash drawer or on the safe of a branch, and the shop day.

``accounting_service`` calls this for every journal, so no module can go around it:

- ``redirect_reversal`` before the accounts are locked: closing a drawer moved its cash to the
  safe, so a later reversal takes the money from (or puts it into) the safe.
- ``check_cash_lines`` after the accounts are locked. The lock of the drawer account is what
  makes "sale against closing" safe: either the closing waits and counts the sale, or the sale
  waits and finds the drawer closed.

A drawer is found only by ``counters.cash_account_id`` among the money accounts of the journal.
"""

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, ForbiddenError, ValidationDomainError
from app.domain import pricing
from app.domain.enums import (
    AccountSubtype,
    DayClosingStatus,
    DrawerSessionStatus,
    JournalSourceType,
)
from app.domain.permissions import has_permission
from app.models.accounting import Account, JournalLine
from app.models.auth import User
from app.models.branch import Branch
from app.models.cash import BranchDayClosing, Counter, DrawerSession
from app.models.settings import SystemSetting
from app.schemas.accounting import JournalLineInput

ZERO = Decimal("0")
OPEN = DrawerSessionStatus.OPEN.value

# Only these documents may move the cash of a drawer.
DRAWER_SOURCES = frozenset(
    {
        JournalSourceType.CUSTOMER_PAYMENT.value,
        JournalSourceType.CUSTOMER_REFUND.value,
        JournalSourceType.EXPENSE.value,
        JournalSourceType.VENDOR_PAYMENT.value,
        JournalSourceType.VENDOR_ADVANCE.value,
        JournalSourceType.BANK_TRANSACTION.value,
        JournalSourceType.DRAWER_SESSION.value,
        JournalSourceType.REVERSAL.value,
    }
)


def shop_day(db: Session, now: datetime | None = None) -> date:
    """The day a sale belongs to: the date in Dhaka, ``shop_day_ends_at`` hours ago."""
    ends = db.scalar(select(SystemSetting.shop_day_ends_at).where(SystemSetting.id == 1))
    local = (
        now.astimezone(ZoneInfo(pricing.BUSINESS_TIMEZONE)) if now else pricing.shop_now()
    )
    if ends is not None:
        local -= timedelta(hours=ends.hour, minutes=ends.minute)
    return local.date()


def lock_branch_cash(db: Session, branch_id: uuid.UUID) -> None:
    """One opening, closing or day close per branch at a time. Taken before every row lock."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"branch_cash_day:{branch_id}"},
    )


def last_closed_day(db: Session, branch_id: uuid.UUID) -> date | None:
    return db.scalar(
        select(func.max(BranchDayClosing.business_date)).where(
            BranchDayClosing.branch_id == branch_id,
            BranchDayClosing.status == DayClosingStatus.CLOSED.value,
        )
    )


def counter_of_account(db: Session, account_id: uuid.UUID) -> Counter | None:
    return db.scalar(select(Counter).where(Counter.cash_account_id == account_id))


def refuse_drawer(db: Session, account_id: uuid.UUID, what: str) -> None:
    """A drawer only holds the cash of its counter; it cannot be used as ``what``."""
    if counter_of_account(db, account_id) is not None:
        raise ValidationDomainError(f"A cash drawer cannot be {what}")


def cash_date(
    db: Session, account_ids: uuid.UUID | Collection[uuid.UUID], requested: date | None
) -> date:
    """Date of a new money document: the shop day of the open drawer it uses, else today."""
    if requested is not None:
        return requested
    ids = [account_ids] if isinstance(account_ids, uuid.UUID) else list(account_ids)
    day = db.scalar(
        select(func.max(DrawerSession.business_date))
        .join(Counter, Counter.id == DrawerSession.counter_id)
        .where(Counter.cash_account_id.in_(ids), DrawerSession.status == OPEN)
    )
    return day or pricing.business_today()


def reversal_date(db: Session, journal_entry_id: uuid.UUID, requested: date | None) -> date:
    """Date of a reversal: the shop day while the drawer of the original is open, else today."""
    if requested is not None:
        return requested
    day = db.scalar(
        select(func.max(DrawerSession.business_date))
        .join(JournalLine, JournalLine.drawer_session_id == DrawerSession.id)
        .where(JournalLine.journal_entry_id == journal_entry_id, DrawerSession.status == OPEN)
    )
    return day or pricing.business_today()


# ------------------------------------------------------------------------------- reversals


@dataclass
class ReversalPlan:
    """Drawer sessions of the original journal, as seen before the accounts were locked."""

    # drawer account -> session of the original line
    sessions: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    closed: set[uuid.UUID] = field(default_factory=set)  # sessions booked on the safe


def redirect_reversal(
    db: Session, lines: Sequence[JournalLineInput], reversed_entry_id: uuid.UUID
) -> tuple[list[JournalLineInput], ReversalPlan]:
    """The lines of a reversal, with lines of a closed drawer moved to the safe."""
    plan = ReversalPlan()
    targets: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}  # drawer account -> (safe, number)
    for account_id, session_id, status, number, safe_id in db.execute(
        select(
            JournalLine.account_id,
            DrawerSession.id,
            DrawerSession.status,
            DrawerSession.number,
            Branch.safe_account_id,
        )
        .join(DrawerSession, DrawerSession.id == JournalLine.drawer_session_id)
        .join(Branch, Branch.id == DrawerSession.branch_id)
        .where(JournalLine.journal_entry_id == reversed_entry_id)
    ).all():
        plan.sessions[account_id] = session_id
        if status == OPEN:
            continue
        if safe_id is None:
            raise ConflictError("Choose where cash is kept outside the drawers first")
        plan.closed.add(session_id)
        targets[account_id] = (safe_id, number)
    if not targets:
        return list(lines), plan

    out: list[JournalLineInput] = []
    for line in lines:
        target = targets.get(line.account_id)
        if target is None:
            out.append(line)
            continue
        safe_id, number = target
        note = f"{line.description or 'Reversal'} (safe; drawer {number} is closed)"
        out.append(line.model_copy(update={"account_id": safe_id, "description": note[:500]}))
    safes = {safe_id for safe_id, _ in targets.values()}
    if any(
        sum(line.debit for line in out if line.account_id == safe) > ZERO
        and sum(line.credit for line in out if line.account_id == safe) > ZERO
        for safe in safes
    ):
        raise ConflictError(
            "This moved cash between the safe and a drawer that is closed now. Reopen the "
            "drawer to correct it",
            code="drawer_closed",
        )
    return out, plan


def _still_as_planned(db: Session, plan: ReversalPlan) -> None:
    """A drawer that was opened or closed while this waited for the accounts: start again."""
    if not plan.sessions:
        return
    closed = set(
        db.scalars(
            select(DrawerSession.id).where(
                DrawerSession.id.in_(plan.sessions.values()), DrawerSession.status != OPEN
            )
        )
    )
    if closed != plan.closed:
        raise ConflictError("The cash drawer was just opened or closed. Please try again")


# ------------------------------------------------------------------------------- the guard


def check_cash_lines(
    db: Session,
    *,
    lines: Sequence[JournalLine],
    accounts: Mapping[uuid.UUID, Account],
    source_type: str,
    entry_date: date,
    actor_id: uuid.UUID,
    plan: ReversalPlan | None = None,
    posting: bool = True,
) -> None:
    """Refuse lines a drawer or a closed day does not allow, and stamp the drawer session on the
    others. The accounts must be locked. ``posting=False``: a draft."""
    if plan is not None:
        _still_as_planned(db, plan)
    money = {
        line.account_id
        for line in lines
        if accounts[line.account_id].account_subtype == AccountSubtype.CASH_BANK.value
    }
    if not money:
        return
    counters = {
        counter.cash_account_id: counter
        for counter in db.scalars(select(Counter).where(Counter.cash_account_id.in_(money)))
    }
    safes: dict[uuid.UUID, uuid.UUID] = {
        branch_id: safe_id
        for branch_id, safe_id in db.execute(
            select(Branch.id, Branch.safe_account_id).where(
                Branch.id.in_({line.branch_id for line in lines}),
                Branch.safe_account_id.in_(money),
            )
        ).all()
        if safe_id is not None
    }
    for account_id, counter in counters.items():
        _check_drawer(
            db,
            counter,
            [line for line in lines if line.account_id == account_id],
            account=accounts[account_id],
            to_safe=source_type == JournalSourceType.BANK_TRANSACTION.value
            and any(
                line.debit > ZERO and line.account_id == safes.get(counter.branch_id)
                for line in lines
            ),
            source_type=source_type,
            entry_date=entry_date,
            actor_id=actor_id,
            plan=plan,
            posting=posting,
        )
    if not posting:
        return
    for branch_id, safe_id in safes.items():
        if not any(ln.branch_id == branch_id and ln.account_id == safe_id for ln in lines):
            continue
        closed = last_closed_day(db, branch_id)
        if closed is not None and entry_date <= closed:
            raise ConflictError(
                f"The day {closed.isoformat()} is closed, so cash of the safe cannot change on "
                "or before that date. Use a later date",
                code="day_closed",
            )


def _check_drawer(
    db: Session,
    counter: Counter,
    lines: Sequence[JournalLine],
    *,
    account: Account,
    to_safe: bool,
    source_type: str,
    entry_date: date,
    actor_id: uuid.UUID,
    plan: ReversalPlan | None,
    posting: bool,
) -> None:
    drawer = f"The cash drawer of counter {counter.code}"
    is_reversal = source_type == JournalSourceType.REVERSAL.value
    if source_type not in DRAWER_SOURCES or (
        is_reversal and (plan is None or counter.cash_account_id not in plan.sessions)
    ):
        raise ValidationDomainError(
            f"{drawer} cannot be used here. Use a payment, an expense or a cash move"
        )
    if any(line.branch_id != counter.branch_id for line in lines):
        raise ValidationDomainError(f"{drawer} belongs to another branch")
    if not posting:
        return

    session = db.scalar(
        select(DrawerSession)
        .where(DrawerSession.counter_id == counter.id, DrawerSession.status == OPEN)
        .execution_options(populate_existing=True)
    )
    if session is None:
        raise ConflictError(f"{drawer} is closed. Open it first", code="drawer_closed")
    if entry_date != session.business_date:
        raise ValidationDomainError(
            f"{drawer} is open for the day {session.business_date.isoformat()}. Use that date",
            code="drawer_date",
        )
    if session.opened_by != actor_id and not has_permission(
        db.get(User, actor_id), "pos:day_close"
    ):
        raise ForbiddenError(f"{drawer} was opened by another person")
    change = sum((line.debit - line.credit for line in lines), ZERO)
    if (
        source_type != JournalSourceType.DRAWER_SESSION.value
        and not is_reversal
        and not (to_safe and change < ZERO)
        and shop_day(db) > session.business_date
    ):
        raise ConflictError(DAY_OVER, code="drawer_day_over")
    if account.current_balance + change < ZERO:
        raise ConflictError(
            f"{drawer} does not have enough cash for this", code="drawer_short"
        )
    for line in lines:
        line.drawer_session_id = session.id


DAY_OVER = (
    "The shop day of this cash drawer is over. Count the cash and close the drawer, then open "
    "it again for the new day"
)


# ------------------------------------------------------------------------------ own drawer


def open_session_of(
    db: Session, user_id: uuid.UUID, *, branch_id: uuid.UUID | None = None, lock: bool = False
) -> DrawerSession | None:
    """The open drawer of a person. ``lock``: closing it waits until this transaction ends, while
    other sales of the same drawer go on."""
    stmt = select(DrawerSession).where(
        DrawerSession.opened_by == user_id, DrawerSession.status == OPEN
    )
    if branch_id is not None:
        stmt = stmt.where(DrawerSession.branch_id == branch_id)
    if lock:
        db.flush()
        stmt = stmt.with_for_update(read=True)
    return db.scalar(stmt.execution_options(populate_existing=True))


def branch_uses_drawers(db: Session, branch_id: uuid.UUID) -> bool:
    found = db.scalar(
        select(Counter.id).where(Counter.branch_id == branch_id, Counter.is_active).limit(1)
    )
    return found is not None


def require_own_session(
    db: Session, actor_id: uuid.UUID, *, branch_id: uuid.UUID
) -> DrawerSession:
    """The own open drawer in this branch, locked, on a shop day that still accepts sales."""
    session = open_session_of(db, actor_id, branch_id=branch_id, lock=True)
    if session is None:
        raise ConflictError("Open your cash drawer first", code="drawer_closed")
    if shop_day(db) > session.business_date:
        raise ConflictError(DAY_OVER, code="drawer_day_over")
    return session
