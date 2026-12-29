"""Counters of a branch, and the safe: the account for cash outside the drawers.

The first counter is the switch: from then on Quick Sale in that branch needs an open drawer. A new
counter always gets a new account of its own; an existing account is never turned into a drawer.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.domain.branch_scope import BranchScope
from app.domain.enums import AccountSubtype, AccountType, DrawerSessionStatus, NormalBalance
from app.domain.permissions import has_permission
from app.models.accounting import Account
from app.models.auth import User
from app.models.branch import Branch
from app.models.cash import Counter, DrawerSession, PaymentMode
from app.schemas.cash import (
    CounterCreateRequest,
    CounterListOut,
    CounterOut,
    CounterUpdateRequest,
    SafeOut,
)
from app.services.accounting_service import bootstrap_accounting_defaults
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_record_in_scope, branch_codes
from app.services.cash_guard import OPEN, lock_branch_cash
from app.services.payment_mode_service import lock_money_account

SAFE_FIRST = (
    "First choose where cash is kept outside the drawers (the safe). The owner can do this under "
    "Counters & Payment Methods"
)
CASH_ON_HAND_CODE = "1000"


def safe_out(db: Session, branch_id: uuid.UUID) -> SafeOut | None:
    row = db.execute(
        select(Account.id, Account.code, Account.name)
        .join(Branch, Branch.safe_account_id == Account.id)
        .where(Branch.id == branch_id)
    ).first()
    return SafeOut(account_id=row.id, code=row.code, name=row.name) if row else None


def _counters_out(db: Session, counters: list[Counter]) -> list[CounterOut]:
    codes = branch_codes(db)
    sessions = {
        session.counter_id: session
        for session in db.scalars(
            select(DrawerSession)
            .options(joinedload(DrawerSession.opener))
            .where(
                DrawerSession.counter_id.in_([c.id for c in counters]),
                DrawerSession.status == OPEN,
            )
        )
    }
    out = []
    for counter in counters:
        session = sessions.get(counter.id)
        out.append(
            CounterOut(
                id=counter.id,
                branch_id=counter.branch_id,
                branch_code=codes.get(counter.branch_id, ""),
                code=counter.code,
                name=counter.name,
                cash_account_id=counter.cash_account_id,
                cash_account_code=counter.cash_account.code,
                default_float=counter.default_float,
                is_active=counter.is_active,
                open_session_id=session.id if session else None,
                opened_by_name=session.opener.full_name if session else None,
                opened_at=session.opened_at if session else None,
                business_date=session.business_date if session else None,
            )
        )
    return out


def list_counters(
    db: Session, *, scope: BranchScope, include_inactive: bool = False
) -> CounterListOut:
    bootstrap_accounting_defaults(db)
    stmt = (
        scope.filter(
            select(Counter).join(Branch, Branch.id == Counter.branch_id), Counter.branch_id
        )
        .options(joinedload(Counter.cash_account))
        .order_by(Branch.code, Counter.code)
    )
    if not include_inactive:
        stmt = stmt.where(Counter.is_active)
    out = CounterListOut(counters=_counters_out(db, list(db.scalars(stmt))))
    if scope.active_branch_id is not None:
        out.safe = safe_out(db, scope.active_branch_id)
        if out.safe is None:
            cash = db.scalar(
                select(Account).where(
                    Account.code == CASH_ON_HAND_CODE,
                    Account.is_active,
                    Account.account_subtype == AccountSubtype.CASH_BANK.value,
                )
            )
            if cash is not None:
                out.suggested_safe = SafeOut(account_id=cash.id, code=cash.code, name=cash.name)
    return out


def _account_name(name: str, branch_code: str) -> str:
    return f"Cash drawer {name} ({branch_code})"


def create_counter(
    db: Session, payload: CounterCreateRequest, *, actor_id: uuid.UUID, scope: BranchScope
) -> CounterOut:
    branch_id = scope.require_write_branch()
    bootstrap_accounting_defaults(db)
    # The lock keeps the safe and lets two people add counters one after the other.
    branch = db.scalar(
        select(Branch)
        .where(Branch.id == branch_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if branch is None or not branch.is_active:
        raise NotFoundError("Branch not found")
    if branch.safe_account_id is None:
        raise ConflictError(SAFE_FIRST, code="safe_missing")
    if db.scalar(
        select(Counter.id).where(Counter.branch_id == branch_id, Counter.code == payload.code)
    ):
        raise ConflictError(f"Counter {payload.code} already exists in this branch")
    account_code = f"{CASH_ON_HAND_CODE}-{branch.code}-{payload.code}".upper()
    if db.scalar(select(Account.id).where(Account.code == account_code)):
        raise ConflictError(
            f"The account code {account_code} is already used. Choose another counter code"
        )
    account = Account(
        code=account_code,
        name=_account_name(payload.name, branch.code),
        account_type=AccountType.ASSET.value,
        account_subtype=AccountSubtype.CASH_BANK.value,
        normal_balance=NormalBalance.DEBIT.value,
        description=f"Cash in the drawer of counter {payload.code}. Used by the system only",
        is_system=True,
        is_active=True,
    )
    db.add(account)
    db.flush()
    counter = Counter(
        branch_id=branch_id,
        code=payload.code,
        name=payload.name,
        cash_account_id=account.id,
        default_float=payload.default_float,
        created_by=actor_id,
    )
    db.add(counter)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="counter.create",
        entity_type="counter",
        entity_id=str(counter.id),
        details={
            "code": counter.code,
            "name": counter.name,
            "branch": branch.code,
            "account": account_code,
            "default_float": str(counter.default_float),
        },
    )
    db.commit()
    return _counters_out(db, [counter])[0]


def update_counter(
    db: Session,
    counter_id: uuid.UUID,
    payload: CounterUpdateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> CounterOut:
    counter = db.scalar(
        select(Counter)
        .where(Counter.id == counter_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert_record_in_scope(
        scope,
        counter.branch_id if counter else None,
        for_write=True,
        message="Counter not found",
    )
    assert counter is not None
    changes = {
        name: value
        for name, value in payload.model_dump(exclude_unset=True).items()
        if value is not None and value != getattr(counter, name)
    }
    if changes.get("is_active") is False and db.scalar(
        select(DrawerSession.id).where(
            DrawerSession.counter_id == counter.id,
            DrawerSession.status == DrawerSessionStatus.OPEN.value,
        )
    ):
        raise ConflictError("Close the cash drawer of this counter before you switch it off")
    if changes:
        details = {
            name: {"from": str(getattr(counter, name)), "to": str(value)}
            for name, value in changes.items()
        }
        for name, value in changes.items():
            setattr(counter, name, value)
        counter.updated_by = actor_id
        if "name" in changes:
            counter.cash_account.name = _account_name(
                counter.name, branch_codes(db)[counter.branch_id]
            )
        record_audit(
            db,
            actor_id=actor_id,
            action="counter.update",
            entity_type="counter",
            entity_id=str(counter.id),
            details={"code": counter.code, "changes": details},
        )
    db.commit()
    return _counters_out(db, [counter])[0]


def set_safe_account(
    db: Session, account_id: uuid.UUID, *, actor: User, scope: BranchScope
) -> SafeOut:
    """Where cash outside the drawers is booked. Money already in the old account stays there."""
    if not has_permission(actor, "branches:all") and not (
        has_permission(actor, "counters:manage") and has_permission(actor, "accounting:write")
    ):
        raise ForbiddenError(
            "Only the owner, or a person who may change accounting settings, can choose the safe"
        )
    branch_id = scope.require_write_branch()
    # The same advisory lock as opening and closing a drawer: nobody opens one meanwhile.
    lock_branch_cash(db, branch_id)
    branch = db.scalar(
        select(Branch)
        .where(Branch.id == branch_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if branch is None:
        raise NotFoundError("Branch not found")
    account = lock_money_account(db, account_id, what="the safe")
    if account.id != branch.safe_account_id:
        if db.scalar(
            select(DrawerSession.id)
            .where(DrawerSession.branch_id == branch_id, DrawerSession.status == OPEN)
            .limit(1)
        ):
            raise ConflictError("Close all cash drawers of this branch before you change the safe")
        mode = db.scalar(
            select(PaymentMode.name).where(PaymentMode.settlement_account_id == account.id).limit(1)
        )
        if mode is not None:
            raise ConflictError(
                f"This account receives {mode} payments. Choose an account that only holds cash"
            )
        old = branch.safe_account_id
        branch.safe_account_id = account.id
        record_audit(
            db,
            actor_id=actor.id,
            action="branch.safe_account",
            entity_type="branch",
            entity_id=str(branch.id),
            details={
                "code": branch.code,
                "from": str(old) if old else None,
                "to": str(account.id),
                "account": account.code,
            },
        )
    db.commit()
    return SafeOut(account_id=account.id, code=account.code, name=account.name)
