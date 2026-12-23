"""Document attachment routes (invoice images / PDFs) and the monthly folder browser.

Every route requires ``documents:read``; the service additionally checks the permission of the
document type (bills -> payables, expenses -> expenses, sales invoices -> sales).
"""

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import ValidationDomainError
from app.domain.enums import AttachmentEntityType, AttachmentPartyType
from app.models.auth import User
from app.schemas.attachments import AttachmentOut, FolderMonthOut
from app.services.attachment_service import (
    browse_folder,
    delete_attachment,
    get_attachment_file,
    list_attachments,
    list_folders,
    upload_attachment,
)

router = APIRouter(prefix="/attachments", tags=["attachments"])


@router.get("/folders", response_model=list[FolderMonthOut])
def list_folders_endpoint(
    current_user: User = Depends(require_permission("documents:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[FolderMonthOut]:
    return list_folders(db, actor_role=current_user.role, scope=scope)


@router.get("/browse", response_model=list[AttachmentOut])
def browse_folder_endpoint(
    period: str = Query(..., description="Month folder, e.g. 2026-12"),
    party_type: AttachmentPartyType = Query(...),  # noqa: B008
    party_name: str | None = Query(default=None, max_length=160),
    current_user: User = Depends(require_permission("documents:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[AttachmentOut]:
    return browse_folder(
        db,
        period=period,
        party_type=party_type,
        party_name=party_name,
        actor_role=current_user.role,
        scope=scope,
    )


@router.get("/documents/{entity_type}/{entity_id}", response_model=list[AttachmentOut])
def list_document_attachments_endpoint(
    entity_type: AttachmentEntityType,
    entity_id: uuid.UUID,
    current_user: User = Depends(require_permission("documents:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[AttachmentOut]:
    return list_attachments(
        db,
        entity_type=entity_type,
        entity_id=entity_id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.post(
    "/documents/{entity_type}/{entity_id}",
    response_model=AttachmentOut,
    status_code=status.HTTP_201_CREATED,
)
def upload_document_attachment_endpoint(
    entity_type: AttachmentEntityType,
    entity_id: uuid.UUID,
    file: UploadFile = File(...),  # noqa: B008
    current_user: User = Depends(require_permission("documents:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AttachmentOut:
    limit = get_settings().attachment_max_upload_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise ValidationDomainError(
            f"File is larger than {get_settings().attachment_max_upload_mb} MB"
        )
    return upload_attachment(
        db,
        entity_type=entity_type,
        entity_id=entity_id,
        filename=file.filename or "upload",
        data=data,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.get("/files/{attachment_id}")
def download_attachment_endpoint(
    attachment_id: uuid.UUID,
    download: bool = False,
    current_user: User = Depends(require_permission("documents:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FileResponse:
    path, att = get_attachment_file(
        db, attachment_id, actor_role=current_user.role, scope=scope
    )
    name = f"{att.document_number}{path.suffix}"
    disposition = "attachment" if download else "inline"
    return FileResponse(
        path,
        media_type=att.content_type,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.delete("/files/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_attachment_endpoint(
    attachment_id: uuid.UUID,
    current_user: User = Depends(require_permission("documents:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_attachment(
        db, attachment_id, actor_id=current_user.id, actor_role=current_user.role, scope=scope
    )
