"""The logo on printed papers: one for the shop, and a branch may have its own.

A logo is one WebP file ``logos/<id>.webp`` in the attachments folder (so the backup has it). Its
id never gets another picture; an older file stays when a logo is replaced.
"""

import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationDomainError
from app.models.branch import Branch
from app.models.settings import SystemSetting
from app.services.audit_service import record_audit
from app.services.image_storage import encode_webp, write_file
from app.services.item_image_service import LIMITS
from app.services.settings_service import get_system_settings

EDGE = 600
UNSUPPORTED = "Unsupported file: choose a picture (JPG, PNG, WebP, GIF, BMP or TIFF)"


def logo_path(logo_id: uuid.UUID) -> Path:
    return get_settings().attachments_dir / "logos" / f"{logo_id.hex}.webp"


def get_logo_file(logo_id: uuid.UUID) -> Path:
    path = logo_path(logo_id)
    if not path.is_file():
        raise NotFoundError("This logo was not found")
    return path


def set_logo(
    db: Session, *, branch_id: uuid.UUID | None, data: bytes | None, actor_id: uuid.UUID
) -> SystemSetting | Branch:
    """Set (``data``) or remove the logo of a branch, or of the shop (``branch_id`` None)."""
    if data is not None and not data:
        raise ValidationDomainError("The uploaded file is empty")
    if branch_id is not None and db.get(Branch, branch_id) is None:
        raise NotFoundError("Branch not found")
    new_id: uuid.UUID | None = None
    if data is not None:
        # Before the lock: it is the slow part.
        picture = encode_webp(data, edges=(EDGE,), message=UNSUPPORTED, limits=LIMITS)[0]
        new_id = uuid.uuid4()
        write_file(logo_path(new_id), picture.data)
    try:
        owner: SystemSetting | Branch
        if branch_id is None:
            get_system_settings(db)  # creates the row when it is missing
            owner = db.scalars(
                select(SystemSetting)
                .where(SystemSetting.id == 1)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).one()
        else:
            owner = db.scalars(
                select(Branch)
                .where(Branch.id == branch_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).one()
        old, owner.logo_id = owner.logo_id, new_id
        if old != new_id:
            record_audit(
                db,
                actor_id=actor_id,
                action="logo.set" if new_id else "logo.remove",
                entity_type="branch" if branch_id else "system_settings",
                entity_id=str(branch_id or 1),
                details={
                    "from": str(old) if old else None, "to": str(new_id) if new_id else None
                },
            )
        db.commit()
    except Exception:
        db.rollback()
        if new_id is not None:
            logo_path(new_id).unlink(missing_ok=True)
        raise
    db.refresh(owner)
    return owner
