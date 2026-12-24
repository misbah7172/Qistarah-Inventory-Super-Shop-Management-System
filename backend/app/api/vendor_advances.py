"""Vendor advance (purchase order prepayment) API routes."""

import uuid

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.vendor_advances import (
    VendorAdvanceApplicationReverseRequest,
    VendorAdvanceApplyRequest,
    VendorAdvanceCreateRequest,
    VendorAdvanceOut,
    VendorAdvanceRefundRequest,
    VendorAdvanceReverseRequest,
)
from app.services.cost_redaction import VENDOR_ADVANCE_COST_FIELDS
from app.services.vendor_advance_service import (
    apply_advance,
    create_advance,
    get_advance,
    list_advances,
    refund_advance,
    reverse_advance,
    reverse_application,
)

# Advance amounts reveal the PO total: null for purchase_orders:read holders without costs:read.
router = APIRouter(
    tags=["vendor_advances"], route_class=cost_redacting_route(VENDOR_ADVANCE_COST_FIELDS)
)


@router.post(
    "/purchase-orders/{po_id}/advances",
    response_model=VendorAdvanceOut,
    status_code=status.HTTP_201_CREATED,
)
def create_advance_endpoint(
    po_id: uuid.UUID,
    payload: VendorAdvanceCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("purchase_orders:advance")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorAdvanceOut:
    return create_advance(
        db,
        po_id,
        payload,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.get("/vendor-advances", response_model=list[VendorAdvanceOut])
def list_advances_endpoint(
    vendor_id: uuid.UUID | None = None,
    purchase_order_id: uuid.UUID | None = None,
    available_only: bool = False,
    _user: User = Depends(require_permission("purchase_orders:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[VendorAdvanceOut]:
    return list_advances(
        db,
        vendor_id=vendor_id,
        purchase_order_id=purchase_order_id,
        available_only=available_only,
        scope=scope,
    )


@router.get("/vendor-advances/{advance_id}", response_model=VendorAdvanceOut)
def get_advance_endpoint(
    advance_id: uuid.UUID,
    _user: User = Depends(require_permission("purchase_orders:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorAdvanceOut:
    return get_advance(db, advance_id, scope=scope)


@router.post("/vendor-advances/{advance_id}/apply", response_model=VendorAdvanceOut)
def apply_advance_endpoint(
    advance_id: uuid.UUID,
    payload: VendorAdvanceApplyRequest,
    current_user: User = Depends(require_permission("purchase_orders:advance")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorAdvanceOut:
    return apply_advance(db, advance_id, payload, actor_id=current_user.id, scope=scope)


@router.post("/vendor-advances/{advance_id}/refund", response_model=VendorAdvanceOut)
def refund_advance_endpoint(
    advance_id: uuid.UUID,
    payload: VendorAdvanceRefundRequest,
    current_user: User = Depends(require_permission("purchase_orders:advance")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorAdvanceOut:
    return refund_advance(db, advance_id, payload, actor_id=current_user.id, scope=scope)


@router.post("/vendor-advances/{advance_id}/reverse", response_model=VendorAdvanceOut)
def reverse_advance_endpoint(
    advance_id: uuid.UUID,
    payload: VendorAdvanceReverseRequest,
    current_user: User = Depends(require_permission("purchase_orders:advance")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorAdvanceOut:
    return reverse_advance(db, advance_id, payload, actor_id=current_user.id, scope=scope)


@router.post(
    "/vendor-advances/applications/{application_id}/reverse", response_model=VendorAdvanceOut
)
def reverse_application_endpoint(
    application_id: uuid.UUID,
    payload: VendorAdvanceApplicationReverseRequest,
    current_user: User = Depends(require_permission("purchase_orders:advance")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorAdvanceOut:
    return reverse_application(
        db, application_id, payload, actor_id=current_user.id, scope=scope
    )
