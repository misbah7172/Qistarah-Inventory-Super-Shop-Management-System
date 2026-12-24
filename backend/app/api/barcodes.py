"""Barcode registration, resolution, and reprint audit routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.barcode import (
    BarcodeCreateRequest,
    BarcodeOut,
    BarcodeResolveRequest,
    BarcodeResolveResponse,
    ReprintLogRequest,
)
from app.services.barcode_service import (
    create_barcode,
    delete_barcode,
    generate_item_barcode,
    list_barcodes,
    log_label_reprint,
    resolve_barcode,
)

router = APIRouter(prefix="/barcodes", tags=["barcodes"], route_class=cost_redacting_route())


@router.get("", response_model=list[BarcodeOut])
def list_barcodes_endpoint(
    item_id: uuid.UUID | None = None,
    serial_unit_id: uuid.UUID | None = None,
    entity_type: str | None = None,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BarcodeOut]:
    return list_barcodes(
        db,
        item_id=item_id,
        serial_unit_id=serial_unit_id,
        entity_type=entity_type,
        scope=scope,
    )


@router.post("", response_model=BarcodeOut, status_code=status.HTTP_201_CREATED)
def create_barcode_endpoint(
    payload: BarcodeCreateRequest,
    current_user: User = Depends(require_permission("barcodes:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeOut:
    return create_barcode(db, payload, actor_id=current_user.id, scope=scope)


@router.post(
    "/items/{item_id}/generate",
    response_model=BarcodeOut,
    status_code=status.HTTP_201_CREATED,
)
def generate_item_barcode_endpoint(
    item_id: uuid.UUID,
    current_user: User = Depends(require_permission("barcodes:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeOut:
    return generate_item_barcode(db, item_id, actor_id=current_user.id)


@router.post("/resolve", response_model=BarcodeResolveResponse)
def resolve_barcode_post_endpoint(
    payload: BarcodeResolveRequest,
    _user: User = Depends(require_permission("barcodes:scan")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeResolveResponse:
    return resolve_barcode(db, payload.code, scope=scope)


@router.get("/resolve/{code:path}", response_model=BarcodeResolveResponse)
def resolve_barcode_endpoint(
    code: str,
    _user: User = Depends(require_permission("barcodes:scan")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BarcodeResolveResponse:
    return resolve_barcode(db, code, scope=scope)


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
