"""Serialized unit listing and genealogy traceability routes."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.domain.enums import ItemType
from app.models.auth import User
from app.schemas.disassembly import SerialDefectByNumberRequest, SerialDefectRequest
from app.schemas.manufacturing import SerialDetailOut, SerialUnitOut
from app.services.disassembly_service import mark_serial_defect_or_scrap
from app.services.manufacturing_service import get_serial_detail, list_serials

router = APIRouter(prefix="/serials", tags=["serials"], route_class=cost_redacting_route())


@router.get("", response_model=list[SerialUnitOut])
def list_serials_endpoint(
    item_id: uuid.UUID | None = None,
    item_type: ItemType | None = None,
    status_filter: str | None = None,
    only_unattached: bool = False,
    search: str | None = None,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[SerialUnitOut]:
    return list_serials(
        db,
        item_id=item_id,
        item_type=item_type,
        status_filter=status_filter,
        only_unattached=only_unattached,
        search=search,
        scope=scope,
    )


@router.get("/lookup", response_model=SerialDetailOut)
def lookup_serial_detail_endpoint(
    serial_number: str = Query(min_length=1, max_length=128),
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SerialDetailOut:
    return get_serial_detail(db, serial_number, scope=scope)


@router.post("/defect", response_model=SerialUnitOut)
def mark_serial_defect_by_body_endpoint(
    payload: SerialDefectByNumberRequest,
    current_user: User = Depends(require_permission("disassembly:execute")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SerialUnitOut:
    return mark_serial_defect_or_scrap(
        db,
        payload.serial_number,
        SerialDefectRequest(status=payload.status, reason=payload.reason),
        actor_id=current_user.id,
        scope=scope,
    )


@router.post("/{serial_number:path}/defect", response_model=SerialUnitOut)
def mark_serial_defect_endpoint(
    serial_number: str,
    payload: SerialDefectRequest,
    current_user: User = Depends(require_permission("disassembly:execute")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SerialUnitOut:
    return mark_serial_defect_or_scrap(
        db, serial_number, payload, actor_id=current_user.id, scope=scope
    )


@router.get("/{serial_number:path}", response_model=SerialDetailOut)
def get_serial_detail_endpoint(
    serial_number: str,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SerialDetailOut:
    return get_serial_detail(db, serial_number, scope=scope)
