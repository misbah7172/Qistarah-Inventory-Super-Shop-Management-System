"""Stock operations and balance routes."""

import uuid

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.core.exceptions import AppError
from app.domain.enums import StockAdjustmentStatus
from app.domain.permissions import has_permission
from app.models.auth import User
from app.schemas.inventory import (
    BalanceOut,
    ReceiveStockRequest,
    ReconciliationResponse,
    StockAdjustmentApproveRequest,
    StockAdjustmentCreateRequest,
    StockAdjustmentOut,
    StockAdjustmentRejectRequest,
    StockAdjustmentReverseRequest,
    StockMovementOut,
    TransferStockRequest,
)
from app.services.cost_redaction import assert_can_write_costs
from app.services.inventory_service import (
    list_item_balances,
    receive_stock,
    reconcile_balances,
)
from app.services.stock_adjustment_service import (
    approve_adjustment_request,
    cancel_adjustment_request,
    create_adjustment_request,
    get_adjustment_request,
    list_adjustment_requests,
    reject_adjustment_request,
    reverse_adjustment_request,
)

router = APIRouter(prefix="/inventory", tags=["inventory"], route_class=cost_redacting_route())


@router.get("/balances", response_model=list[BalanceOut])
def get_balances_endpoint(
    item_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BalanceOut]:
    return list_item_balances(db, item_id=item_id, location_id=location_id, scope=scope)


@router.post("/receive", response_model=StockMovementOut, status_code=status.HTTP_201_CREATED)
def receive_stock_endpoint(
    payload: ReceiveStockRequest,
    current_user: User = Depends(require_permission("stock:receive")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockMovementOut:
    assert_can_write_costs(payload, current_user)
    return receive_stock(db, payload, actor_id=current_user.id, scope=scope)


@router.get("/adjustments", response_model=list[StockAdjustmentOut])
def list_adjustments_endpoint(
    status_filter: StockAdjustmentStatus | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    _user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[StockAdjustmentOut]:
    return list_adjustment_requests(
        db,
        status_filter=status_filter.value if status_filter else None,
        limit=limit,
        scope=scope,
    )


@router.post(
    "/adjustments",
    response_model=StockAdjustmentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_adjustment_endpoint(
    payload: StockAdjustmentCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return create_adjustment_request(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.get("/adjustments/{adjustment_id}", response_model=StockAdjustmentOut)
def get_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    _user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return get_adjustment_request(db, adjustment_id, scope=scope)


@router.post("/adjustments/{adjustment_id}/approve", response_model=StockAdjustmentOut)
def approve_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    payload: StockAdjustmentApproveRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:adjust")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return approve_adjustment_request(
        db,
        adjustment_id,
        decision_notes=payload.decision_notes if payload else None,
        offset_account_id=payload.offset_account_id if payload else None,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/adjustments/{adjustment_id}/reverse", response_model=StockAdjustmentOut)
def reverse_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    payload: StockAdjustmentReverseRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:adjust")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return reverse_adjustment_request(
        db,
        adjustment_id,
        reason=payload.reason,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/adjustments/{adjustment_id}/reject", response_model=StockAdjustmentOut)
def reject_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    payload: StockAdjustmentRejectRequest,
    current_user: User = Depends(require_permission("stock:adjust")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return reject_adjustment_request(
        db,
        adjustment_id,
        decision_notes=payload.decision_notes,
        actor_id=current_user.id,
        scope=scope,
    )


@router.post("/adjustments/{adjustment_id}/cancel", response_model=StockAdjustmentOut)
def cancel_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    current_user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return cancel_adjustment_request(
        db,
        adjustment_id,
        actor_id=current_user.id,
        scope=scope,
        is_admin=has_permission(current_user, "stock:adjust"),
    )


@router.post(
    "/transfer",
    response_model=list[StockMovementOut],
    status_code=status.HTTP_410_GONE,
)
def transfer_stock_endpoint(
    _payload: TransferStockRequest,
    _current_user: User = Depends(require_permission("stock:transfer")),  # noqa: B008
    _db: Session = Depends(get_db),  # noqa: B008
) -> list[StockMovementOut]:
    raise AppError(
        "Direct instantaneous transfers are disabled; "
        "use POST /api/transfers Dispatch -> In-Transit -> Receive workflow.",
        status_code=410,
    )


@router.get("/reconcile", response_model=ReconciliationResponse)
def reconcile_endpoint(
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReconciliationResponse:
    return reconcile_balances(db, scope)
