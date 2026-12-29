"""Counters, payment methods, cash drawers and the day close (Phase 3a)."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.orm import Session

from app.api.deps import (
    BranchScope,
    get_branch_scope,
    require_any_permission,
    require_permission,
)
from app.core.database import get_db
from app.models.auth import User
from app.schemas.cash import (
    CashMoveOut,
    CashMoveRequest,
    CounterCreateRequest,
    CounterListOut,
    CounterOut,
    CounterUpdateRequest,
    CurrentDrawerOut,
    DayCloseRequest,
    DayClosingOut,
    DayPreviewOut,
    DrawerCloseRequest,
    DrawerOpenRequest,
    DrawerSessionListOut,
    DrawerSessionOut,
    PaymentModeOut,
    PaymentModeUpdateRequest,
    ReasonRequest,
    SafeAccountRequest,
    SafeOut,
)
from app.services import counter_service, day_close_service, drawer_service, payment_mode_service

counters_router = APIRouter(prefix="/counters", tags=["cash"])
payment_modes_router = APIRouter(prefix="/payment-modes", tags=["cash"])
drawers_router = APIRouter(prefix="/drawer-sessions", tags=["cash"])
branch_days_router = APIRouter(prefix="/branch-days", tags=["cash"])

KEY = Header(default=None, alias="Idempotency-Key", max_length=128)


# ------------------------------------------------------------------------------- counters


@counters_router.get("", response_model=CounterListOut)
def list_counters_endpoint(
    include_inactive: bool = False,
    _user: User = Depends(  # noqa: B008
        require_any_permission("pos:open_drawer", "counters:manage")  # noqa: B008
    ),
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CounterListOut:
    return counter_service.list_counters(db, scope=scope, include_inactive=include_inactive)


@counters_router.post("", response_model=CounterOut, status_code=status.HTTP_201_CREATED)
def create_counter_endpoint(
    payload: CounterCreateRequest,
    current_user: User = Depends(require_permission("counters:manage")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CounterOut:
    return counter_service.create_counter(db, payload, actor_id=current_user.id, scope=scope)


@counters_router.put("/safe-account", response_model=SafeOut)
def set_safe_account_endpoint(
    payload: SafeAccountRequest,
    # The service also asks for accounting:write without branches:all.
    current_user: User = Depends(  # noqa: B008
        require_any_permission("counters:manage", "branches:all")  # noqa: B008
    ),
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SafeOut:
    return counter_service.set_safe_account(
        db, payload.account_id, actor=current_user, scope=scope
    )


@counters_router.patch("/{counter_id}", response_model=CounterOut)
def update_counter_endpoint(
    counter_id: uuid.UUID,
    payload: CounterUpdateRequest,
    current_user: User = Depends(require_permission("counters:manage")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CounterOut:
    return counter_service.update_counter(
        db, counter_id, payload, actor_id=current_user.id, scope=scope
    )


# ------------------------------------------------------------------------ payment methods


@payment_modes_router.get("", response_model=list[PaymentModeOut])
def list_payment_modes_endpoint(
    include_inactive: bool = False,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[PaymentModeOut]:
    return payment_mode_service.list_payment_modes(db, include_inactive=include_inactive)


@payment_modes_router.patch("/{mode_id}", response_model=PaymentModeOut)
def update_payment_mode_endpoint(
    mode_id: uuid.UUID,
    payload: PaymentModeUpdateRequest,
    current_user: User = Depends(require_permission("payment_modes:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaymentModeOut:
    return payment_mode_service.update_payment_mode(
        db, mode_id, payload, actor_id=current_user.id
    )


# ---------------------------------------------------------------------------- cash drawers


@drawers_router.get("/current", response_model=CurrentDrawerOut)
def current_drawer_endpoint(
    current_user: User = Depends(require_permission("pos:open_drawer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CurrentDrawerOut:
    return drawer_service.current_drawer(db, actor=current_user, scope=scope)


# Reading needs one of the drawer permissions; the service shows other people's drawers only
# with pos:day_close.
@drawers_router.get("", response_model=DrawerSessionListOut)
def list_drawer_sessions_endpoint(
    date_from: date | None = None,
    date_to: date | None = None,
    counter_id: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    current_user: User = Depends(  # noqa: B008
        require_any_permission("pos:day_close", "pos:open_drawer", "pos:close_drawer")  # noqa: B008
    ),
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DrawerSessionListOut:
    return DrawerSessionListOut(
        sessions=drawer_service.list_sessions(
            db,
            actor=current_user,
            scope=scope,
            date_from=date_from,
            date_to=date_to,
            counter_id=counter_id,
            limit=limit,
        )
    )


@drawers_router.get("/{session_id}", response_model=DrawerSessionOut)
def get_drawer_session_endpoint(
    session_id: uuid.UUID,
    current_user: User = Depends(  # noqa: B008
        require_any_permission("pos:day_close", "pos:open_drawer", "pos:close_drawer")  # noqa: B008
    ),
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DrawerSessionOut:
    return drawer_service.get_session(db, session_id, actor=current_user, scope=scope)


@drawers_router.post("", response_model=DrawerSessionOut, status_code=status.HTTP_201_CREATED)
def open_drawer_endpoint(
    payload: DrawerOpenRequest,
    current_user: User = Depends(require_permission("pos:open_drawer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = KEY,
) -> DrawerSessionOut:
    return drawer_service.open_drawer(
        db, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@drawers_router.post(
    "/{session_id}/cash-moves", response_model=CashMoveOut, status_code=status.HTTP_201_CREATED
)
def move_cash_endpoint(
    session_id: uuid.UUID,
    payload: CashMoveRequest,
    current_user: User = Depends(require_permission("pos:close_drawer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = KEY,
) -> CashMoveOut:
    return drawer_service.move_cash(
        db, session_id, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@drawers_router.post("/{session_id}/close", response_model=DrawerSessionOut)
def close_drawer_endpoint(
    session_id: uuid.UUID,
    payload: DrawerCloseRequest,
    current_user: User = Depends(require_permission("pos:close_drawer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = KEY,
) -> DrawerSessionOut:
    return drawer_service.close_drawer(
        db, session_id, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@drawers_router.post("/{session_id}/reopen", response_model=DrawerSessionOut)
def reopen_drawer_endpoint(
    session_id: uuid.UUID,
    payload: ReasonRequest,
    current_user: User = Depends(require_permission("pos:day_close")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = KEY,
) -> DrawerSessionOut:
    return drawer_service.reopen_drawer(
        db,
        session_id,
        payload.reason,
        actor=current_user,
        scope=scope,
        idempotency_key=idempotency_key,
    )


# ------------------------------------------------------------------------------- day close


@branch_days_router.get("", response_model=list[DayClosingOut])
def list_branch_days_endpoint(
    limit: int = Query(default=60, ge=1, le=500),
    _user: User = Depends(require_permission("pos:day_close")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[DayClosingOut]:
    return day_close_service.list_closings(db, scope=scope, limit=limit)


@branch_days_router.get("/{day}", response_model=DayPreviewOut)
def preview_branch_day_endpoint(
    day: date,
    current_user: User = Depends(require_permission("pos:day_close")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DayPreviewOut:
    return day_close_service.preview_day(db, day, actor=current_user, scope=scope)


@branch_days_router.post("/{day}/close", response_model=DayClosingOut)
def close_branch_day_endpoint(
    day: date,
    payload: DayCloseRequest,
    current_user: User = Depends(require_permission("pos:day_close")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = KEY,
) -> DayClosingOut:
    return day_close_service.close_day(
        db, day, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@branch_days_router.post("/{day}/reopen", response_model=DayClosingOut)
def reopen_branch_day_endpoint(
    day: date,
    payload: ReasonRequest,
    current_user: User = Depends(require_permission("pos:day_close")),  # noqa: B008
    _group: User = Depends(require_permission("branches:all")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = KEY,
) -> DayClosingOut:
    return day_close_service.reopen_day(
        db, day, payload.reason, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )
