"""Brand master: near-duplicate protection and the brand resolver used by items and imports."""

import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.text import clean_name, clean_text, match_key
from app.models.catalogue import Brand, InventoryItem
from app.schemas.catalogue import BrandCreateRequest, BrandOut, BrandUpdateRequest
from app.services.audit_service import record_audit

BRAND_NAME_MAX = 128


def lock_brands(db: Session) -> None:
    """Serialize brand writes so a duplicate name is a 409, not a failed unique index."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_brand_master'))"))


def _find_by_name(db: Session, name: str) -> Brand | None:
    return db.scalar(select(Brand).where(Brand.name_key == match_key(name)))


def unknown_brand(name: str) -> ForbiddenError:
    return ForbiddenError(
        f"Brand '{name}' does not exist. Permission 'categories:write' is required to add a brand"
    )


def inactive_brand(brand: Brand) -> ValidationDomainError:
    return ValidationDomainError(
        f"Brand '{brand.name}' is inactive; choose another brand or activate it first"
    )


def clean_brand_name(raw: str) -> str:
    try:
        return clean_name(raw, max_length=BRAND_NAME_MAX)
    except ValueError as exc:
        raise ValidationDomainError(f"Brand name: {exc}") from exc


def add_brand(
    db: Session, name: str, *, actor_id: uuid.UUID, details: dict[str, Any] | None = None
) -> Brand:
    """Insert and audit a new brand. The caller cleaned the name and holds ``lock_brands``."""
    brand = Brand(name=name, name_key=match_key(name), is_active=True)
    db.add(brand)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="brand.create",
        entity_type="brand",
        entity_id=str(brand.id),
        details={"name": brand.name, **(details or {})},
    )
    return brand


def _item_count(db: Session, brand_id: uuid.UUID) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(InventoryItem)
            .where(InventoryItem.brand_id == brand_id)
        )
        or 0
    )


def _to_out(brand: Brand, item_count: int) -> BrandOut:
    return BrandOut(
        id=brand.id, name=brand.name, is_active=brand.is_active, item_count=item_count
    )


def list_brands(db: Session, *, include_inactive: bool = False) -> list[BrandOut]:
    stmt = (
        select(Brand, func.count(InventoryItem.id))
        .outerjoin(InventoryItem, InventoryItem.brand_id == Brand.id)
        .group_by(Brand.id)
        .order_by(func.lower(Brand.name), Brand.id)
    )
    if not include_inactive:
        stmt = stmt.where(Brand.is_active.is_(True))
    return [_to_out(brand, count) for brand, count in db.execute(stmt).all()]


def create_brand(db: Session, payload: BrandCreateRequest, *, actor_id: uuid.UUID) -> BrandOut:
    lock_brands(db)
    name = clean_brand_name(payload.name)
    existing = _find_by_name(db, name)
    if existing is not None:
        raise ConflictError(f"Brand '{existing.name}' already exists")
    brand = add_brand(db, name, actor_id=actor_id)
    db.commit()
    return _to_out(brand, 0)


def update_brand(
    db: Session, brand_id: uuid.UUID, payload: BrandUpdateRequest, *, actor_id: uuid.UUID
) -> BrandOut:
    lock_brands(db)
    brand = db.get(Brand, brand_id, populate_existing=True)
    if brand is None:
        raise NotFoundError("Brand not found")
    before = {"name": brand.name, "is_active": brand.is_active}
    if payload.name is not None:
        name = clean_brand_name(payload.name)
        existing = _find_by_name(db, name)
        if existing is not None and existing.id != brand.id:
            raise ConflictError(f"Brand '{existing.name}' already exists")
        brand.name = name
        brand.name_key = match_key(name)
    if payload.is_active is not None:
        brand.is_active = payload.is_active
    record_audit(
        db,
        actor_id=actor_id,
        action="brand.update",
        entity_type="brand",
        entity_id=str(brand.id),
        details={"before": before, "after": {"name": brand.name, "is_active": brand.is_active}},
    )
    db.commit()
    return _to_out(brand, _item_count(db, brand.id))


def delete_brand(db: Session, brand_id: uuid.UUID, *, actor_id: uuid.UUID) -> None:
    lock_brands(db)
    # The row lock also blocks an item from being linked to it at the same moment.
    brand = db.scalar(select(Brand).where(Brand.id == brand_id).with_for_update())
    if brand is None:
        raise NotFoundError("Brand not found")
    if _item_count(db, brand.id):
        raise ConflictError(f"Brand '{brand.name}' is used by items; deactivate it instead.")
    record_audit(
        db,
        actor_id=actor_id,
        action="brand.delete",
        entity_type="brand",
        entity_id=str(brand.id),
        details={"name": brand.name},
    )
    db.delete(brand)
    db.commit()


def resolve_brand(
    db: Session,
    *,
    brand_id: uuid.UUID | None = None,
    brand_text: str | None = None,
    can_create: bool,
    actor_id: uuid.UUID,
    current_brand_id: uuid.UUID | None = None,
) -> Brand | None:
    """Brand for an item write, from an id, a (legacy) name, or both when they agree.

    An unknown name creates the brand only when ``can_create`` (the caller holds
    ``categories:write``). An inactive brand may stay on an item (``current_brand_id``) but
    cannot be newly assigned. Does not commit.
    """
    name = clean_text(brand_text or "")
    if brand_id is not None:
        brand = db.get(Brand, brand_id)
        if brand is None:
            raise NotFoundError("Brand not found")
        if name and match_key(name) != brand.name_key:
            raise ValidationDomainError(
                f"'brand' ({name}) and 'brand_id' ({brand.name}) are different brands"
            )
    elif not name:
        return None
    else:
        name = clean_brand_name(name)
        found = _find_by_name(db, name)
        if found is None:
            if not can_create:
                raise unknown_brand(name)
            lock_brands(db)
            found = _find_by_name(db, name)
            if found is None:
                return add_brand(db, name, actor_id=actor_id, details={"source": "item"})
        brand = found
    if not brand.is_active and brand.id != current_brand_id:
        raise inactive_brand(brand)
    return brand
