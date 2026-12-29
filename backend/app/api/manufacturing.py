"""Custom module manufacturing routes."""

import uuid

from fastapi import APIRouter, Depends, Header, status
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
from app.domain.enums import ItemType
from app.models.auth import User
from app.schemas.inventory import ReverseMovementRequest
from app.schemas.manufacturing import (
    AssemblyBatchOut,
    AssemblyExecuteRequest,
    AssemblyPreviewRequest,
    AssemblyPreviewResponse,
)
from app.services.disassembly_service import reverse_assembly_batch
from app.services.manufacturing_service import (
    execute_assembly,
    get_batch_detail,
    list_batches,
    preview_assembly,
)

router = APIRouter(
    prefix="/manufacturing",
    tags=["manufacturing"],
    route_class=cost_redacting_route(),
)


@router.post("/preview", response_model=AssemblyPreviewResponse)
def preview_manufacturing_endpoint(
    payload: AssemblyPreviewRequest,
    _user: User = Depends(require_permission("manufacturing:execute")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_read),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AssemblyPreviewResponse:
    return preview_assembly(db, payload, expected_item_type=ItemType.CUSTOM_MODULE)


@router.post("/execute", response_model=AssemblyBatchOut, status_code=status.HTTP_201_CREATED)
def execute_manufacturing_endpoint(
    payload: AssemblyExecuteRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("manufacturing:execute")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AssemblyBatchOut:
    return execute_assembly(
        db,
        payload,
        expected_item_type=ItemType.CUSTOM_MODULE,
        actor_id=current_user.id,
        idempotency_key=idempotency_key,
    )


@router.get("/batches", response_model=list[AssemblyBatchOut])
def list_manufacturing_batches_endpoint(
    output_item_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    ho_visible: bool = Depends(head_office_listing),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[AssemblyBatchOut]:
    if not ho_visible:
        return []  # hidden module: head office only
    return list_batches(
        db, batch_type=ItemType.CUSTOM_MODULE, output_item_id=output_item_id
    )


@router.get("/batches/{batch_id}", response_model=AssemblyBatchOut)
def get_manufacturing_batch_endpoint(
    batch_id: uuid.UUID,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_read),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AssemblyBatchOut:
    return get_batch_detail(db, batch_id)


@router.post("/batches/{batch_id}/reverse", response_model=AssemblyBatchOut)
def reverse_manufacturing_batch_endpoint(
    batch_id: uuid.UUID,
    payload: ReverseMovementRequest,
    current_user: User = Depends(require_permission("stock:reverse")),  # noqa: B008
    _ho: BranchScope = Depends(head_office_write),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AssemblyBatchOut:
    return reverse_assembly_batch(
        db, batch_id, reason=payload.reason, actor_id=current_user.id
    )
