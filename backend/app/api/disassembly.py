"""Controlled disassembly routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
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
from app.models.auth import User
from app.models.disassembly import DisassemblyRecord
from app.schemas.disassembly import DisassemblyExecuteRequest, DisassemblyRecordOut
from app.services.disassembly_service import execute_disassembly, get_disassembly_detail

router = APIRouter(prefix="/disassembly", tags=["disassembly"], route_class=cost_redacting_route())


@router.post("", response_model=DisassemblyRecordOut, status_code=status.HTTP_201_CREATED)
def execute_disassembly_endpoint(
    payload: DisassemblyExecuteRequest,
    current_user: User = Depends(require_permission("disassembly:execute")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DisassemblyRecordOut:
    return execute_disassembly(db, payload, actor_id=current_user.id)


@router.get("", response_model=list[DisassemblyRecordOut])
def list_disassemblies_endpoint(
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    ho_visible: bool = Depends(head_office_listing),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[DisassemblyRecordOut]:
    if not ho_visible:
        return []  # hidden module: head office only
    ids = db.scalars(
        select(DisassemblyRecord.id).order_by(DisassemblyRecord.created_at.desc()).limit(100)
    ).all()
    return [get_disassembly_detail(db, did) for did in ids]


@router.get("/{disassembly_id}", response_model=DisassemblyRecordOut)
def get_disassembly_endpoint(
    disassembly_id: uuid.UUID,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_read),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DisassemblyRecordOut:
    return get_disassembly_detail(db, disassembly_id)
