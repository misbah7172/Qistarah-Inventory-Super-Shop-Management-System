"""Purchase order, supplier reorder, and partial/full receiving API routes."""

import uuid

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.purchasing import (
    PurchaseOrderCancelRequest,
    PurchaseOrderCreateRequest,
    PurchaseOrderDetailOut,
    PurchaseOrderReceiveRequest,
    PurchaseOrderSummaryOut,
    PurchaseOrderUpdateDraftRequest,
    ReorderSuggestionOut,
)
from app.services.cost_redaction import PURCHASE_ORDER_COST_FIELDS, assert_can_write_costs
from app.services.purchasing_service import (
    cancel_purchase_order,
    create_purchase_order,
    delete_draft_purchase_order,
    get_purchase_order_detail,
    get_reorder_suggestions,
    list_purchase_orders,
    receive_purchase_order_items,
    submit_purchase_order,
    update_draft_purchase_order,
)

router = APIRouter(
    prefix="/purchase-orders",
    tags=["purchase_orders"],
    route_class=cost_redacting_route(PURCHASE_ORDER_COST_FIELDS),
)


@router.get("", response_model=list[PurchaseOrderSummaryOut])
def list_purchase_orders_endpoint(
    status_filter: str | None = None,
    vendor_id: uuid.UUID | None = None,
    search: str | None = None,
    _user: User = Depends(require_permission("purchase_orders:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[PurchaseOrderSummaryOut]:
    return list_purchase_orders(
        db,
        status_filter=status_filter,
        vendor_id=vendor_id,
        search=search,
        scope=scope,
    )


@router.get("/reorder-suggestions", response_model=list[ReorderSuggestionOut])
def reorder_suggestions_endpoint(
    _user: User = Depends(require_permission("purchase_orders:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ReorderSuggestionOut]:
    return get_reorder_suggestions(db, scope=scope)


@router.post("", response_model=PurchaseOrderDetailOut, status_code=status.HTTP_201_CREATED)
def create_purchase_order_endpoint(
    payload: PurchaseOrderCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("purchase_orders:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PurchaseOrderDetailOut:
    assert_can_write_costs(payload, current_user)
    # An advance in the payload additionally needs purchase_orders:advance (checked in service).
    return create_purchase_order(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.get("/{po_id}", response_model=PurchaseOrderDetailOut)
def get_purchase_order_endpoint(
    po_id: uuid.UUID,
    _user: User = Depends(require_permission("purchase_orders:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PurchaseOrderDetailOut:
    return get_purchase_order_detail(db, po_id, scope=scope)


@router.patch("/{po_id}", response_model=PurchaseOrderDetailOut)
def update_draft_purchase_order_endpoint(
    po_id: uuid.UUID,
    payload: PurchaseOrderUpdateDraftRequest,
    current_user: User = Depends(require_permission("purchase_orders:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PurchaseOrderDetailOut:
    assert_can_write_costs(payload, current_user)
    return update_draft_purchase_order(
        db, po_id, payload, actor_id=current_user.id, scope=scope
    )


@router.post("/{po_id}/submit", response_model=PurchaseOrderDetailOut)
def submit_purchase_order_endpoint(
    po_id: uuid.UUID,
    current_user: User = Depends(require_permission("purchase_orders:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PurchaseOrderDetailOut:
    return submit_purchase_order(db, po_id, actor_id=current_user.id, scope=scope)


@router.post("/{po_id}/receive", response_model=PurchaseOrderDetailOut)
def receive_purchase_order_endpoint(
    po_id: uuid.UUID,
    payload: PurchaseOrderReceiveRequest,
    current_user: User = Depends(require_permission("purchase_orders:receive")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PurchaseOrderDetailOut:
    assert_can_write_costs(payload, current_user)
    return receive_purchase_order_items(
        db,
        po_id,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/{po_id}/cancel", response_model=PurchaseOrderDetailOut)
def cancel_purchase_order_endpoint(
    po_id: uuid.UUID,
    payload: PurchaseOrderCancelRequest,
    current_user: User = Depends(require_permission("purchase_orders:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PurchaseOrderDetailOut:
    return cancel_purchase_order(db, po_id, payload, actor_id=current_user.id, scope=scope)


@router.delete("/{po_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_draft_purchase_order_endpoint(
    po_id: uuid.UUID,
    current_user: User = Depends(require_permission("purchase_orders:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_draft_purchase_order(db, po_id, actor_id=current_user.id, scope=scope)
