"""Day close of a branch: all drawers are closed, the safe is counted, and cash of the safe on and
before that date is final (``cash_guard`` refuses later changes).

A difference of the safe is recorded with a note and never posted: the safe is often an old account
whose balance may be wrong, and an automatic posting would invent a loss. Entries of bank accounts
stay possible.
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import DayClosingStatus, JournalStatus
from app.domain.pricing import business_today
from app.models.accounting import JournalEntry, JournalLine
from app.models.auth import User
from app.models.cash import BranchDayClosing, Counter, DrawerSession
from app.models.sales import CustomerPayment
from app.schemas.cash import DayCloseRequest, DayClosingOut, DayPreviewOut
from app.services.accounting_service import lock_accounts, quantize_money
from app.services.audit_service import record_audit
from app.services.branch_guard import branch_codes
from app.services.cash_guard import OPEN, last_closed_day, lock_branch_cash
from app.services.counter_service import SAFE_FIRST, safe_out
from app.services.drawer_service import list_sessions, method_totals, require_key
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)

CLOSED = DayClosingStatus.CLOSED.value
REOPENED = DayClosingStatus.REOPENED.value
# A difference from here on needs a note of the manager.
NOTE_FROM = Decimal("1")


def _closing_out(
    row: BranchDayClosing, codes: dict[uuid.UUID, str], latest: date | None
) -> DayClosingOut:
    return DayClosingOut(
        id=row.id,
        branch_id=row.branch_id,
        branch_code=codes.get(row.branch_id, ""),
        business_date=row.business_date,
        status=DayClosingStatus(row.status),
        safe_expected=row.safe_expected,
        safe_counted=row.safe_counted,
        difference=quantize_money(row.safe_counted - row.safe_expected),
        totals=row.totals,
        note=row.note,
        closed_by_name=row.closer.full_name,
        closed_at=row.closed_at,
        reopened_by_name=row.reopener.full_name if row.reopener else None,
        reopened_at=row.reopened_at,
        reopen_reason=row.reopen_reason,
        is_latest=row.status == CLOSED and row.business_date == latest,
    )


def list_closings(db: Session, *, scope: BranchScope, limit: int = 60) -> list[DayClosingOut]:
    rows = db.scalars(
        scope.filter(select(BranchDayClosing), BranchDayClosing.branch_id)
        .options(joinedload(BranchDayClosing.closer), joinedload(BranchDayClosing.reopener))
        .order_by(BranchDayClosing.business_date.desc(), BranchDayClosing.branch_id)
        .limit(limit)
    ).all()
    codes = branch_codes(db)
    latest = {bid: last_closed_day(db, bid) for bid in {row.branch_id for row in rows}}
    return [_closing_out(row, codes, latest[row.branch_id]) for row in rows]


def _find(db: Session, branch_id: uuid.UUID, day: date) -> BranchDayClosing | None:
    return db.scalar(
        select(BranchDayClosing)
        .where(BranchDayClosing.branch_id == branch_id, BranchDayClosing.business_date == day)
        .execution_options(populate_existing=True)
    )


def _safe_balance(db: Session, branch_id: uuid.UUID, safe_id: uuid.UUID, day: date) -> Decimal:
    """Cash of this branch in the safe at the end of the day (the account may be shared)."""
    total = db.scalar(
        select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0))
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(
            JournalLine.account_id == safe_id,
            JournalLine.branch_id == branch_id,
            JournalEntry.entry_date <= day,
            JournalEntry.status != JournalStatus.DRAFT.value,
        )
    )
    return quantize_money(Decimal(total or 0))


def _blockers(db: Session, branch_id: uuid.UUID, day: date) -> list[str]:
    """Why the day cannot be closed now."""
    if day > business_today():
        return ["This day has not started yet"]
    closed = last_closed_day(db, branch_id)
    if closed is not None and day <= closed:
        return [
            "This day is closed already"
            if day == closed
            else f"A later day ({closed.isoformat()}) is closed already"
        ]
    out = [
        f"Close the cash drawer of counter {code} (open since {opened.isoformat()})"
        for code, opened in db.execute(
            select(Counter.code, DrawerSession.business_date)
            .join(DrawerSession, DrawerSession.counter_id == Counter.id)
            .where(
                DrawerSession.branch_id == branch_id,
                DrawerSession.status == OPEN,
                DrawerSession.business_date <= day,
            )
            .order_by(Counter.code)
        ).all()
    ]
    # An earlier day with drawers must be closed first: closing this day would freeze it, and
    # nobody would have looked at its differences.
    earlier = select(DrawerSession.business_date).where(
        DrawerSession.branch_id == branch_id, DrawerSession.business_date < day
    )
    if closed is not None:
        earlier = earlier.where(DrawerSession.business_date > closed)
    first = db.scalar(earlier.order_by(DrawerSession.business_date).limit(1))
    reopened = db.scalar(
        select(func.min(BranchDayClosing.business_date)).where(
            BranchDayClosing.branch_id == branch_id,
            BranchDayClosing.status == REOPENED,
            BranchDayClosing.business_date < day,
        )
    )
    pending = min((d for d in (first, reopened) if d is not None), default=None)
    if pending is not None:
        out.append(f"Close the day {pending.isoformat()} first")
    return out


def preview_day(db: Session, day: date, *, actor: User, scope: BranchScope) -> DayPreviewOut:
    branch_id = scope.require_write_branch()
    safe = safe_out(db, branch_id)
    row = _find(db, branch_id, day)
    codes = branch_codes(db)
    blockers = _blockers(db, branch_id, day)
    if safe is None:
        blockers.append(SAFE_FIRST)
    return DayPreviewOut(
        branch_id=branch_id,
        branch_code=codes.get(branch_id, ""),
        business_date=day,
        closing=_closing_out(row, codes, last_closed_day(db, branch_id)) if row else None,
        sessions=list_sessions(db, actor=actor, scope=scope, date_from=day, date_to=day),
        methods=method_totals(
            db, CustomerPayment.branch_id == branch_id, CustomerPayment.payment_date == day
        ),
        safe=safe,
        safe_expected=_safe_balance(db, branch_id, safe.account_id, day) if safe else None,
        blockers=blockers,
    )


def close_day(
    db: Session,
    day: date,
    payload: DayCloseRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> DayClosingOut:
    key = require_key(idempotency_key)
    branch_id = scope.require_write_branch()
    guard = "day_close"
    req_hash = hash_request_payload(
        {
            "actor": str(actor.id),
            "branch": str(branch_id), "day": day.isoformat(), **payload.model_dump(mode="json"),
        }
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return DayClosingOut.model_validate(cached)

    lock_branch_cash(db, branch_id)
    safe = safe_out(db, branch_id)
    if safe is None:
        raise ConflictError(SAFE_FIRST, code="safe_missing")
    # Postings on the safe hold this lock and read the closings after it: they are either in the
    # balance below, or refused.
    lock_accounts(db, [safe.account_id])
    blockers = _blockers(db, branch_id, day)
    if blockers:
        raise ConflictError(". ".join(blockers))

    expected = _safe_balance(db, branch_id, safe.account_id, day)
    counted = quantize_money(payload.safe_counted)
    sessions = list_sessions(
        db, actor=actor, scope=scope, date_from=day, date_to=day, limit=1000
    )
    differences = [counted - expected, *(s.difference or Decimal("0") for s in sessions)]
    if any(abs(d) >= NOTE_FROM for d in differences) and not payload.note:
        raise ValidationDomainError(
            "Write a note about the cash difference before you close the day",
            code="note_required",
        )
    methods = method_totals(
        db, CustomerPayment.branch_id == branch_id, CustomerPayment.payment_date == day
    )
    row = _find(db, branch_id, day)
    again = row is not None
    if row is None:
        row = BranchDayClosing(branch_id=branch_id, business_date=day)
        db.add(row)
    row.status = CLOSED
    row.safe_expected = expected
    row.safe_counted = counted
    row.note = payload.note or None
    row.closed_by = actor.id
    row.closed_at = datetime.now(UTC)
    row.totals = {
        "safe_account": f"{safe.code} - {safe.name}",
        "methods": [m.model_dump(mode="json") for m in methods],
        "drawers": [
            {
                "number": s.number,
                "counter": s.counter_code,
                "cashier": s.opened_by_name,
                "expected": str(s.expected_cash),
                "counted": str(s.counted_cash),
                "difference": str(s.difference),
            }
            for s in sessions
        ],
    }
    db.flush()
    record_audit(
        db,
        actor_id=actor.id,
        action="branch_day.close",
        entity_type="branch_day",
        entity_id=str(row.id),
        details={
            "branch": branch_codes(db).get(branch_id, ""),
            "business_date": day.isoformat(),
            "safe_expected": str(expected),
            "safe_counted": str(counted),
            "difference": str(quantize_money(counted - expected)),
            "note": row.note,
            "again": again,
        },
    )
    db.flush()
    db.refresh(row)
    out = _closing_out(row, branch_codes(db), day)
    store_idempotency_result(
        db, scope=guard, key=key, request_hash=req_hash, status_code=200,
        response_body=out.model_dump(mode="json"), actor_id=actor.id,
    )
    db.commit()
    return out


def reopen_day(
    db: Session,
    day: date,
    reason: str,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> DayClosingOut:
    """Only the latest closed day, so that the days before it stay final."""
    key = require_key(idempotency_key)
    branch_id = scope.require_write_branch()
    guard = "day_reopen"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "branch": str(branch_id), "day": day.isoformat(), "reason": reason}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return DayClosingOut.model_validate(cached)

    lock_branch_cash(db, branch_id)
    row = _find(db, branch_id, day)
    if row is None:
        raise NotFoundError("This day was never closed")
    if row.status != CLOSED:
        raise ConflictError("This day is open already")
    latest = last_closed_day(db, branch_id)
    if latest != day:
        raise ConflictError(f"Only the latest closed day ({latest}) can be reopened")
    row.status = REOPENED
    row.reopened_by = actor.id
    row.reopened_at = datetime.now(UTC)
    row.reopen_reason = reason
    record_audit(
        db,
        actor_id=actor.id,
        action="branch_day.reopen",
        entity_type="branch_day",
        entity_id=str(row.id),
        details={
            "branch": branch_codes(db).get(branch_id, ""),
            "business_date": day.isoformat(),
            "safe_counted": str(row.safe_counted),
            "reason": reason,
        },
    )
    db.flush()
    db.refresh(row)
    out = _closing_out(row, branch_codes(db), last_closed_day(db, branch_id))
    store_idempotency_result(
        db, scope=guard, key=key, request_hash=req_hash, status_code=200,
        response_body=out.model_dump(mode="json"), actor_id=actor.id,
    )
    db.commit()
    return out
