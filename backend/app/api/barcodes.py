"""Barcode registration, resolution, and reprint audit routes."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.domain.barcodes import MAX_SCAN_LENGTH
from app.domain.permissions import has_permission
from app.models.auth import User
from app.schemas.barcode import (
    BarcodeCreateRequest,
    BarcodeGenerateRequest,
    BarcodeOut,
    BarcodeResolveRequest,
    BarcodeResolveResponse,
    BarcodeUpdateRequest,
    LabelDataRequest,
    LabelOut,
    ReprintLogRequest,
)
from app.services.barcode_service import (
    create_barcode,
    delete_barcode,
    generate_item_barcode,
    label_data,
    list_barcodes,
    log_label_reprint,
    resolve_barcode,
    set_primary_barcode,
)

router = APIRouter(prefix="/barcodes", tags=["barcodes"], route_class=cost_redacting_route())


@router.get("", response_model=list[BarcodeOut])
def list_barcodes_endpoint(
    item_id: uuid.UUID | None = None,
    serial_unit_id: uuid.UUID | None = None,
    entity_type: str | None = None,
    include_inactive: bool = False,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BarcodeOut]:
    return list_barcodes(
        db,
        item_id=item_id,
        serial_unit_id=serial_unit_id,
        entity_type=entity_type,
        include_inactive=include_inactive,
        scope=scope,
    )


@router.post("", response_model=BarcodeOut, status_code=status.HTTP_201_CREATED)
def create_barcode_endpoint(
    payload: BarcodeCreateRequest,
    current_user: User = Depends(require_permission("barcodes:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeOut:
    return create_barcode(
        db,
        payload,
        actor_id=current_user.id,
        scope=scope,
        can_read_items=has_permission(current_user, "items:read"),
    )


@router.patch("/{barcode_id}", response_model=BarcodeOut)
def update_barcode_endpoint(
    barcode_id: uuid.UUID,
    _payload: BarcodeUpdateRequest,
    current_user: User = Depends(require_permission("barcodes:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeOut:
    """Make an item barcode the primary one of its item and unit."""
    return set_primary_barcode(db, barcode_id, actor_id=current_user.id)


@router.post(
    "/items/{item_id}/generate",
    response_model=BarcodeOut,
    status_code=status.HTTP_201_CREATED,
)
def generate_item_barcode_endpoint(
    item_id: uuid.UUID,
    payload: BarcodeGenerateRequest | None = None,
    current_user: User = Depends(require_permission("barcodes:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeOut:
    options = payload or BarcodeGenerateRequest()
    return generate_item_barcode(
        db,
        item_id,
        actor_id=current_user.id,
        item_unit_id=options.item_unit_id,
        force_new=options.force_new,
    )


@router.post("/labels", response_model=list[LabelOut])
def label_data_endpoint(
    payload: LabelDataRequest,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[LabelOut]:
    """Name, barcode and today's retail price of the labels to print."""
    return label_data(db, payload.items, scope=scope)


def _resolve(db: Session, code: str, user: User, scope: BranchScope) -> BarcodeResolveResponse:
    return resolve_barcode(
        db,
        code,
        scope=scope,
        can_read_items=has_permission(user, "items:read"),
        can_read_shipments=has_permission(user, "shipments:read"),
    )


@router.post("/resolve", response_model=BarcodeResolveResponse)
def resolve_barcode_post_endpoint(
    payload: BarcodeResolveRequest,
    user: User = Depends(require_permission("barcodes:scan")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeResolveResponse:
    return _resolve(db, payload.code, user, scope)


@router.get("/resolve/{code:path}", response_model=BarcodeResolveResponse)
def resolve_barcode_endpoint(
    code: Annotated[str, Path(max_length=MAX_SCAN_LENGTH)],
    user: User = Depends(require_permission("barcodes:scan")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeResolveResponse:
    return _resolve(db, code, user, scope)


@router.delete("/{barcode_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_barcode_endpoint(
    barcode_id: uuid.UUID,
    current_user: User = Depends(require_permission("barcodes:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_barcode(db, barcode_id, actor_id=current_user.id, scope=scope)


@router.post("/reprint-log", status_code=status.HTTP_204_NO_CONTENT)
def log_reprint_endpoint(
    payload: ReprintLogRequest,
    current_user: User = Depends(require_permission("labels:reprint")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    log_label_reprint(
        db,
        barcode_value=payload.barcode_value,
        label_size=payload.label_size,
        copies=payload.copies,
        reason=payload.reason,
        actor_id=current_user.id,
    )
