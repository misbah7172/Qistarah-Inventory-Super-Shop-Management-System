"""Shipment preparation, confirmation, tracking, label, and return routes."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, status
from sqlalchemy.orm import Session

from app.api.deps import (
    BranchScope,
    head_office_listing,
    head_office_read,
    head_office_write,
    require_permission,
)
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.domain.barcodes import MAX_SCAN_LENGTH
from app.domain.permissions import has_permission
from app.models.auth import User
from app.schemas.barcode import BarcodeResolveRequest
from app.schemas.shipment import (
    ShipmentCancelRequest,
    ShipmentCreateRequest,
    ShipmentDetailOut,
    ShipmentDispatchRequest,
    ShipmentItemInput,
    ShipmentLabelDataOut,
    ShipmentReturnCreateRequest,
    ShipmentReturnReleaseRequest,
    ShipmentScanResolveResponse,
    ShipmentStatusUpdateRequest,
    ShipmentSummaryOut,
    ShipmentTrackingAddRequest,
    ShipmentUpdateDraftRequest,
)
from app.services.shipment_service import (
    add_tracking_update,
    cancel_shipment,
    confirm_shipment,
    create_shipment,
    delete_draft_shipment,
    dispatch_shipment,
    get_shipment_detail,
    get_shipment_label_data,
    list_shipments,
    process_shipment_return,
    release_returned_item,
    scan_for_shipment,
    update_draft_shipment,
    update_shipment_status,
)

router = APIRouter(prefix="/shipments", tags=["shipments"], route_class=cost_redacting_route())


@router.post("/scan", response_model=ShipmentScanResolveResponse)
def scan_for_shipment_post_endpoint(
    payload: BarcodeResolveRequest,
    user: User = Depends(require_permission("barcodes:scan")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_read),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentScanResolveResponse:
    """Resolve item/serial for shipment picking or retrieve a shipment by its barcode."""
    return scan_for_shipment(
        db, payload.code, can_read_shipments=has_permission(user, "shipments:read")
    )


@router.get("/scan/{barcode:path}", response_model=ShipmentScanResolveResponse)
def scan_for_shipment_endpoint(
    barcode: Annotated[str, Path(max_length=MAX_SCAN_LENGTH)],
    user: User = Depends(require_permission("barcodes:scan")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_read),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentScanResolveResponse:
    """Resolve item/serial for shipment picking or retrieve a shipment by its barcode."""
    return scan_for_shipment(
        db, barcode, can_read_shipments=has_permission(user, "shipments:read")
    )


@router.get("", response_model=list[ShipmentSummaryOut])
def list_shipments_endpoint(
    search: str | None = None,
    status_filter: str | None = None,
    recipient_id: uuid.UUID | None = None,
    courier: str | None = None,
    item_type: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    _user: User = Depends(require_permission("shipments:read")),  # noqa: B008
    ho_visible: bool = Depends(head_office_listing),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ShipmentSummaryOut]:
    if not ho_visible:
        return []  # hidden module: head office only
    return list_shipments(
        db,
        search=search,
        status_filter=status_filter,
        recipient_id=recipient_id,
        courier=courier,
        item_type=item_type,
        date_from=date_from,
        date_to=date_to,
    )


@router.post("", response_model=ShipmentDetailOut, status_code=status.HTTP_201_CREATED)
def create_shipment_endpoint(
    payload: ShipmentCreateRequest,
    current_user: User = Depends(require_permission("shipments:prepare")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return create_shipment(db, payload, actor_id=current_user.id)


@router.get("/{shipment_id}", response_model=ShipmentDetailOut)
def get_shipment_endpoint(
    shipment_id: uuid.UUID,
    _user: User = Depends(require_permission("shipments:read")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_read),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return get_shipment_detail(db, shipment_id)


@router.patch("/{shipment_id}", response_model=ShipmentDetailOut)
def update_draft_shipment_endpoint(
    shipment_id: uuid.UUID,
    payload: ShipmentUpdateDraftRequest,
    current_user: User = Depends(require_permission("shipments:prepare")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return update_draft_shipment(db, shipment_id, payload, actor_id=current_user.id)


@router.delete("/{shipment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_draft_shipment_endpoint(
    shipment_id: uuid.UUID,
    current_user: User = Depends(require_permission("shipments:prepare")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_draft_shipment(db, shipment_id, actor_id=current_user.id)


@router.put("/{shipment_id}/items", response_model=ShipmentDetailOut)
def set_shipment_items_endpoint(
    shipment_id: uuid.UUID,
    items: list[ShipmentItemInput],
    current_user: User = Depends(require_permission("shipments:prepare")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return update_draft_shipment(
        db,
        shipment_id,
        ShipmentUpdateDraftRequest(items=items),
        actor_id=current_user.id,
    )


@router.post("/{shipment_id}/confirm", response_model=ShipmentDetailOut)
def confirm_shipment_endpoint(
    shipment_id: uuid.UUID,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("shipments:confirm")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return confirm_shipment(
        db,
        shipment_id,
        actor_id=current_user.id,
        idempotency_key=idempotency_key,
    )


@router.post("/{shipment_id}/dispatch", response_model=ShipmentDetailOut)
def dispatch_shipment_endpoint(
    shipment_id: uuid.UUID,
    payload: ShipmentDispatchRequest,
    current_user: User = Depends(require_permission("shipments:dispatch")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return dispatch_shipment(db, shipment_id, payload, actor_id=current_user.id)


@router.post("/{shipment_id}/status", response_model=ShipmentDetailOut)
def update_shipment_status_endpoint(
    shipment_id: uuid.UUID,
    payload: ShipmentStatusUpdateRequest,
    current_user: User = Depends(require_permission("shipments:tracking")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return update_shipment_status(db, shipment_id, payload, actor_id=current_user.id)


@router.post("/{shipment_id}/tracking", response_model=ShipmentDetailOut)
def add_tracking_update_endpoint(
    shipment_id: uuid.UUID,
    payload: ShipmentTrackingAddRequest,
    current_user: User = Depends(require_permission("shipments:tracking")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return add_tracking_update(db, shipment_id, payload, actor_id=current_user.id)


@router.post("/{shipment_id}/cancel", response_model=ShipmentDetailOut)
def cancel_shipment_endpoint(
    shipment_id: uuid.UUID,
    payload: ShipmentCancelRequest,
    current_user: User = Depends(require_permission("shipments:cancel")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return cancel_shipment(db, shipment_id, payload, actor_id=current_user.id)


@router.get("/{shipment_id}/label", response_model=ShipmentLabelDataOut)
def get_shipment_label_endpoint(
    shipment_id: uuid.UUID,
    _user: User = Depends(require_permission("shipments:read")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_read),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentLabelDataOut:
    return get_shipment_label_data(db, shipment_id)


@router.post("/{shipment_id}/return", response_model=ShipmentDetailOut)
def return_shipment_endpoint(
    shipment_id: uuid.UUID,
    payload: ShipmentReturnCreateRequest,
    current_user: User = Depends(require_permission("shipments:return")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return process_shipment_return(db, shipment_id, payload, actor_id=current_user.id)


@router.post(
    "/{shipment_id}/return-items/{return_item_id}/release",
    response_model=ShipmentDetailOut,
)
def release_return_item_endpoint(
    shipment_id: uuid.UUID,
    return_item_id: uuid.UUID,
    payload: ShipmentReturnReleaseRequest,
    current_user: User = Depends(require_permission("shipments:release")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ShipmentDetailOut:
    return release_returned_item(
        db, shipment_id, return_item_id, payload, actor_id=current_user.id
    )
