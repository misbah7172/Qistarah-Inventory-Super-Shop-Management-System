"""Item photos: a full picture and a thumbnail per upload, viewable with ``items:read``.

Kept apart from ``document_attachments`` (those need a party, a month and ``documents:read``).
Files live under ``ATTACHMENTS_DIR/catalogue/`` with generated names, so the attachment backup
covers them. ``item_images`` rows are immutable and may be shared by several variants, so
replacing or removing a photo only unlinks it; unused rows and files are kept.
"""

import hashlib
import uuid
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationDomainError
from app.models.catalogue import InventoryItem, ItemImage
from app.schemas.catalogue import ItemOut
from app.services.audit_service import record_audit
from app.services.catalogue_service import to_item_out
from app.services.image_storage import DimensionLimits, encode_webp, write_file

FULL_EDGE = 1200
THUMB_EDGE = 256
LIMITS = DimensionLimits(
    min_edge=16, max_edge=20_000, max_pixels=60_000_000, max_pixels_other=16_000_000
)
UNSUPPORTED_FILE = "Unsupported file: choose a photo (JPG, PNG, WebP, GIF, BMP or TIFF)"


def _lock_item(db: Session, item_id: uuid.UUID) -> InventoryItem:
    item = db.scalar(
        select(InventoryItem)
        .where(InventoryItem.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise NotFoundError("Inventory item not found")
    return item


def set_item_image(
    db: Session, item_id: uuid.UUID, *, data: bytes, actor_id: uuid.UUID
) -> ItemOut:
    if db.get(InventoryItem, item_id) is None:
        raise NotFoundError("Inventory item not found")
    if not data:
        raise ValidationDomainError("The uploaded file is empty")
    # Encode before taking the row lock: it is the slow part.
    full, thumb = encode_webp(
        data, edges=(FULL_EDGE, THUMB_EDGE), message=UNSUPPORTED_FILE, limits=LIMITS
    )
    image_id = uuid.uuid4()
    root = get_settings().attachments_dir
    storage_path = f"catalogue/{image_id.hex}.webp"
    thumb_path = f"catalogue/{image_id.hex}_thumb.webp"
    try:
        write_file(root / storage_path, full.data)
        write_file(root / thumb_path, thumb.data)
        item = _lock_item(db, item_id)
        previous_id = item.image_id
        db.add(
            ItemImage(
                id=image_id,
                storage_path=storage_path,
                thumb_path=thumb_path,
                content_type="image/webp",
                size_bytes=len(full.data),
                width=full.width,
                height=full.height,
                sha256=hashlib.sha256(full.data).hexdigest(),
                uploaded_by=actor_id,
            )
        )
        db.flush()
        item.image_id = image_id
        record_audit(
            db,
            actor_id=actor_id,
            action="item.image_set",
            entity_type="inventory_item",
            entity_id=str(item.id),
            details={
                "sku": item.sku,
                "image_id": str(image_id),
                "previous_image_id": str(previous_id) if previous_id else None,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        for path in (storage_path, thumb_path):
            (root / path).unlink(missing_ok=True)
        raise
    db.refresh(item)
    return to_item_out(item)


def remove_item_image(db: Session, item_id: uuid.UUID, *, actor_id: uuid.UUID) -> None:
    item = _lock_item(db, item_id)
    if item.image_id is None:
        raise NotFoundError("This item has no photo")
    record_audit(
        db,
        actor_id=actor_id,
        action="item.image_remove",
        entity_type="inventory_item",
        entity_id=str(item.id),
        details={"sku": item.sku, "image_id": str(item.image_id)},
    )
    item.image_id = None
    db.commit()


def get_item_image_file(
    db: Session, item_id: uuid.UUID, *, size: Literal["full", "thumb"]
) -> tuple[Path, str]:
    """Path and content type of an item's photo; 404 when there is none (or it is lost)."""
    image = db.scalar(
        select(ItemImage)
        .join(InventoryItem, InventoryItem.image_id == ItemImage.id)
        .where(InventoryItem.id == item_id)
    )
    if image is None:
        raise NotFoundError("This item has no photo")
    path = get_settings().attachments_dir / (
        image.thumb_path if size == "thumb" else image.storage_path
    )
    if not path.is_file():
        raise NotFoundError("The photo file is missing from storage")
    return path, image.content_type
