"""Inter-warehouse stock transfer routes (Dispatch -> In-Transit -> Receive / Shortfall)."""

import uuid

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.domain.enums import StockTransferStatus
from app.models.auth import User
from app.schemas.transfer import (
    StockTransferCancelRequest,
    StockTransferCreateRequest,
    StockTransferOut,
    StockTransferReceiveRequest,
    StockTransferShortfallCloseRequest,
    TransferDestinationOut,
    TransferReconciliationOut,
)
from app.services.transfer_service import (
    cancel_transfer,
    close_shortfall,
    create_transfer,
    dispatch_transfer,
    get_transfer,
    list_destination_locations,
    list_transfers,
    receive_transfer,
    reconcile_transfers,
)

router = APIRouter(prefix="/transfers", tags=["transfers"], route_class=cost_redacting_route())


@router.get("/reconcile", response_model=TransferReconciliationOut)
def reconcile_transfers_endpoint(
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    # Company-wide control-account check: group users only (403 otherwise).
    _group: User = Depends(require_permission("branches:all")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> TransferReconciliationOut:
    return reconcile_transfers(db)


@router.get("/destinations", response_model=list[TransferDestinationOut])
def list_transfer_destinations_endpoint(
    _user: User = Depends(require_permission("stock:transfer")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[TransferDestinationOut]:
    """Destination choices across all active branches (``/api/locations`` is scope-filtered)."""
    return list_destination_locations(db)


@router.get("", response_model=list[StockTransferOut])
def list_transfers_endpoint(
    status_filter: StockTransferStatus | None = None,
    location_id: uuid.UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[StockTransferOut]:
    return list_transfers(
        db,
        status_filter=status_filter.value if status_filter else None,
        location_id=location_id,
        limit=limit,
        scope=scope,
    )


@router.post("", response_model=StockTransferOut, status_code=status.HTTP_201_CREATED)
def create_transfer_endpoint(
    payload: StockTransferCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:transfer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockTransferOut:
    return create_transfer(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.get("/{transfer_id}", response_model=StockTransferOut)
def get_transfer_endpoint(
    transfer_id: uuid.UUID,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockTransferOut:
    return get_transfer(db, transfer_id, scope=scope)


@router.post("/{transfer_id}/dispatch", response_model=StockTransferOut)
def dispatch_transfer_endpoint(
    transfer_id: uuid.UUID,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:transfer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockTransferOut:
    return dispatch_transfer(
        db, transfer_id, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/{transfer_id}/receive", response_model=StockTransferOut)
def receive_transfer_endpoint(
    transfer_id: uuid.UUID,
    payload: StockTransferReceiveRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:transfer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockTransferOut:
    return receive_transfer(
        db,
        transfer_id,
        payload,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/{transfer_id}/close-shortfall", response_model=StockTransferOut)
def close_shortfall_endpoint(
    transfer_id: uuid.UUID,
    payload: StockTransferShortfallCloseRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:transfer_shortfall")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockTransferOut:
    return close_shortfall(
        db,
        transfer_id,
        payload,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/{transfer_id}/cancel", response_model=StockTransferOut)
def cancel_transfer_endpoint(
    transfer_id: uuid.UUID,
    payload: StockTransferCancelRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:transfer")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockTransferOut:
    return cancel_transfer(
        db,
        transfer_id,
        payload,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )
