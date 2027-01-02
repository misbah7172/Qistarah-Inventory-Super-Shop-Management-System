"""Catalogue service for categories, locations, and inventory items."""

import re
import uuid
from collections.abc import Collection
from decimal import Decimal

from sqlalchemy import case, delete, func, literal, or_, select, text, update
from sqlalchemy.orm import Session, aliased, contains_eager, joinedload, selectinload
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.sql import in_array
from app.domain.barcodes import UNITS_PER_KG, scan_key
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    SIMPLE_PRODUCT_TYPES,
    ItemStatus,
    ItemType,
    LocationType,
    NegativeStockPolicy,
    PurchaseOrderStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.text import clean_text, match_key
from app.models.barcode import Barcode
from app.models.batch import BatchBalance, ItemBatch, StockBatchEntry
from app.models.branch import Branch
from app.models.catalogue import Brand, Category, InventoryItem, ItemUnit, Location
from app.models.inventory import InventoryBalance
from app.models.purchasing import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptLine,
)
from app.models.stock_count import StockCount, StockCountEntry, StockCountLine
from app.models.stock_rules import StockCostSettlement
from app.schemas.catalogue import (
    CategoryCreateRequest,
    CategoryUpdateRequest,
    ItemCreateRequest,
    ItemOut,
    ItemSuggestionsOut,
    ItemUpdateRequest,
    ItemWithStockOut,
    LocationCreateRequest,
    LocationUpdateRequest,
)
from app.schemas.units import ItemUnitOut
from app.services.audit_service import record_audit
from app.services.branch_service import get_head_office
from app.services.brand_service import resolve_brand
from app.services.expired_stock import expired_per_item, expired_stmt
from app.services.inventory_service import (
    company_allows_negative,
    may_go_negative,
    policy_allows,
)
from app.services.price_list_service import (
    add_first_prices,
    lock_price_list,
    remove_item_prices,
    set_central_retail_price,
)
from app.services.reorder_service import low_branches_per_item, low_item_ids
from app.services.sorting import order_by_sort
from app.services.stock_count_guard import open_count_at, open_count_of_item
from app.services.unit_service import (
    assert_base_unit_can_change,
    assert_can_be_whole,
    lock_item,
)

BATCHES_ONLY_GOODS = (
    "Only goods without serial numbers can track batches or expiry dates"
)
SERIALIZED_IS_WHOLE = "A serialized item is counted in whole units"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "category"


def lock_skus(db: Session) -> None:
    """Serialize item creation: SKUs are unique ignoring case, the unique index is not."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_item_skus'))"))


def skus_taken_by_codes(db: Session, skus: Collection[str]) -> dict[str, str]:
    """New SKUs that are another item's barcode, or a serial number: a scan would not find the
    new item. SKU -> message, barcodes of items first."""
    from app.models.manufacturing import SerialUnit

    keys = {scan_key(sku): sku for sku in skus}
    taken: dict[str, str] = {}
    for key, item_id in db.execute(
        select(Barcode.scan_key, Barcode.item_id)
        .where(in_array(Barcode.scan_key, keys), Barcode.is_active)
        .order_by(Barcode.item_id.is_(None), Barcode.scan_key)
    ).tuples():
        taken[keys[key]] = (
            f"'{keys[key]}' is already a serial number or another barcode"
            if item_id is None
            else f"'{keys[key]}' is already the barcode of another item"
        )
    lower = {sku.lower(): sku for sku in skus}
    for serial in db.scalars(
        select(SerialUnit.serial_number).where(
            in_array(func.lower(SerialUnit.serial_number), lower)
        )
    ):
        taken.setdefault(
            lower.get(serial.lower(), serial),
            f"'{serial}' is already a serial number or another barcode"
        )
    return taken


def assert_skus_not_barcodes(db: Session, skus: Collection[str]) -> None:
    for message in skus_taken_by_codes(db, skus).values():
        raise ConflictError(message)


def _assert_scale_code(db: Session, item: InventoryItem) -> None:
    """The scale code of a new or changed item (the caller holds ``lock_skus`` when it is new)."""
    if item.scale_code is None:
        return
    if (
        item.unit_of_measure.lower() not in UNITS_PER_KG
        or item.whole_units_only
        or item.is_serialized
    ):
        raise ValidationDomainError(
            "Only an item counted in kg or g, not in whole units, can have a scale code"
        )
    with db.no_autoflush:
        other = db.scalar(
            select(InventoryItem.sku).where(
                InventoryItem.scale_code == item.scale_code, InventoryItem.sku != item.sku
            )
        )
    if other is not None:
        raise ConflictError(f"Scale code {item.scale_code} already belongs to SKU {other}")


def _remove_item_barcodes(db: Session, item: InventoryItem) -> list[dict[str, str | None]]:
    """Delete the codes of an item that is being deleted (the caller locked it); returns them
    for the audit log."""
    rows = db.execute(
        select(Barcode.barcode_value, Barcode.barcode_kind, ItemUnit.unit_code)
        .outerjoin(ItemUnit, ItemUnit.id == Barcode.item_unit_id)
        .where(Barcode.item_id == item.id)
        .order_by(Barcode.barcode_value)
    ).all()
    db.execute(delete(Barcode).where(Barcode.item_id == item.id))
    return [
        {
            "barcode_value": row.barcode_value,
            "kind": row.barcode_kind,
            "unit": row.unit_code or item.unit_of_measure,
        }
        for row in rows
    ]


def compute_stock_status(
    available: Decimal,
    is_low: bool,
    is_archived: bool,
    *,
    item_type: str | None = None,
) -> str:
    """Stock status label. ``is_low``: at or below the reorder level in one of the branches
    (``reorder_service``); a surplus in another branch does not hide it."""
    if is_archived:
        return "archived"
    if item_type == ItemType.SERVICE.value:
        return "service"
    if available <= Decimal("0"):
        return "out_of_stock"
    if is_low:
        return "low_stock"
    return "in_stock"


def list_categories(db: Session, *, include_inactive: bool = False) -> list[Category]:
    stmt = select(Category).order_by(Category.name.asc())
    if not include_inactive:
        stmt = stmt.where(Category.is_active.is_(True))
    return list(db.scalars(stmt).all())


def lock_categories(db: Session) -> None:
    """Serialize category writes: name / slug checks and the two-level rule."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_category_master'))"))


def _free_slug(db: Session, name: str) -> str:
    """Slug from the name, numbered when taken (all-Bangla names share the base "category")."""
    base = _slugify(name)[:90].rstrip("-")
    taken = {
        s.lower()
        for s in db.scalars(
            select(Category.slug).where(func.lower(Category.slug).startswith(base, autoescape=True))
        )
    }
    slug, number = base, 2
    while slug in taken:
        slug = f"{base}-{number}"
        number += 1
    return slug


def _assert_category_parent(
    db: Session, parent_id: uuid.UUID, *, category_id: uuid.UUID | None = None
) -> None:
    """Two levels only, which also rules out cycles."""
    if parent_id == category_id:
        raise ValidationDomainError("A category cannot be its own parent")
    parent = db.get(Category, parent_id, populate_existing=True)
    if parent is None:
        raise NotFoundError("Parent category not found")
    if parent.parent_id is not None:
        raise ValidationDomainError(
            f"'{parent.name}' is already a sub-category; choose a top-level category as parent"
        )
    if category_id is not None and db.scalar(
        select(Category.id).where(Category.parent_id == category_id).limit(1)
    ):
        raise ValidationDomainError(
            "This category has sub-categories, so it cannot be placed under another category"
        )


def _assert_category_name_free(
    db: Session, name: str, parent_id: uuid.UUID | None, *, exclude_id: uuid.UUID | None = None
) -> None:
    siblings = select(Category.id, Category.name).where(
        Category.parent_id.is_(None) if parent_id is None else Category.parent_id == parent_id
    )
    key = match_key(name)
    for sibling_id, sibling_name in db.execute(siblings).all():
        if sibling_id != exclude_id and match_key(sibling_name) == key:
            raise ConflictError(f"Category '{sibling_name}' already exists here")


def add_category(
    db: Session,
    name: str,
    *,
    name_bn: str | None = None,
    slug: str | None = None,
    parent_id: uuid.UUID | None = None,
) -> Category:
    """Check and flush a new category. The caller holds ``lock_categories`` and commits."""
    if parent_id is not None:
        _assert_category_parent(db, parent_id)
    _assert_category_name_free(db, name, parent_id)
    if slug is not None:
        slug = _slugify(slug)
        if db.scalar(select(Category.id).where(func.lower(Category.slug) == slug)) is not None:
            raise ConflictError(f"Category slug '{slug}' already exists")
    category = Category(
        name=name,
        name_bn=name_bn,
        slug=slug or _free_slug(db, name),
        parent_id=parent_id,
        is_active=True,
    )
    db.add(category)
    db.flush()
    return category


def create_category(
    db: Session, payload: CategoryCreateRequest, *, actor_id: uuid.UUID
) -> Category:
    lock_categories(db)
    name = payload.name.strip()
    if not name:
        raise ValidationDomainError("Category name cannot be empty")
    category = add_category(
        db,
        name,
        name_bn=payload.name_bn,
        slug=payload.slug or None,
        parent_id=payload.parent_id,
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="category.create",
        entity_type="category",
        entity_id=str(category.id),
        details={
            "name": category.name,
            "slug": category.slug,
            "parent_id": str(category.parent_id) if category.parent_id else None,
        },
    )
    db.commit()
    db.refresh(category)
    return category


def update_category(
    db: Session, category_id: uuid.UUID, payload: CategoryUpdateRequest, *, actor_id: uuid.UUID
) -> Category:
    lock_categories(db)
    category = db.get(Category, category_id, populate_existing=True)
    if category is None:
        raise NotFoundError("Category not found")

    name = payload.name.strip() if payload.name is not None else category.name
    if not name:
        raise ValidationDomainError("Category name cannot be empty")
    parent_id = (
        payload.parent_id if "parent_id" in payload.model_fields_set else category.parent_id
    )
    if parent_id is not None and parent_id != category.parent_id:
        _assert_category_parent(db, parent_id, category_id=category.id)
    if parent_id != category.parent_id or match_key(name) != match_key(category.name):
        _assert_category_name_free(db, name, parent_id, exclude_id=category.id)
    category.name = name
    category.parent_id = parent_id
    if "name_bn" in payload.model_fields_set:
        category.name_bn = payload.name_bn
    if payload.is_active is not None:
        category.is_active = payload.is_active

    record_audit(
        db,
        actor_id=actor_id,
        action="category.update",
        entity_type="category",
        entity_id=str(category.id),
        details={
            "name": category.name,
            "is_active": category.is_active,
            "parent_id": str(parent_id) if parent_id else None,
        },
    )
    db.commit()
    db.refresh(category)
    return category


def list_locations(
    db: Session, *, include_inactive: bool = False, scope: BranchScope | None = None
) -> list[Location]:
    stmt = select(Location).order_by(Location.code.asc())
    if not include_inactive:
        stmt = stmt.where(Location.is_active.is_(True))
    if scope is not None:
        stmt = scope.filter(stmt, Location.branch_id)
    return list(db.scalars(stmt).all())


def _resolve_location_branch(
    db: Session,
    payload: LocationCreateRequest,
    parent: Location | None,
    scope: BranchScope | None,
) -> uuid.UUID:
    """Branch of a new location: the parent's (must match), the payload's, or the active one."""
    if parent is not None:
        if payload.branch_id is not None and payload.branch_id != parent.branch_id:
            raise ValidationDomainError(
                "A child location must belong to the same branch as its parent"
            )
        parent_branch = db.get(Branch, parent.branch_id)
        if parent_branch is None or not parent_branch.is_active:
            raise ValidationDomainError("Locations cannot be added to an inactive branch")
        return parent.branch_id

    if payload.branch_id is not None:
        if scope is not None and payload.branch_id not in scope.allowed_ids:
            raise NotFoundError("Branch not found")
        branch = db.get(Branch, payload.branch_id)
        if branch is None:
            raise NotFoundError("Branch not found")
        if not branch.is_active:
            raise ValidationDomainError("Locations cannot be added to an inactive branch")
        return branch.id

    if scope is not None:
        return scope.require_write_branch()
    head_office = get_head_office(db)
    if head_office is None:
        raise ValidationDomainError("No head office branch configured")
    return head_office.id


def get_default_location(db: Session) -> Location:
    """Resolve the default MAIN warehouse location (or first active warehouse)."""
    loc = db.scalar(select(Location).where(Location.code == "MAIN", Location.is_active.is_(True)))
    if loc is None:
        loc = db.scalar(
            select(Location).where(Location.is_active.is_(True)).order_by(Location.created_at.asc())
        )
    if loc is None:
        raise NotFoundError("No active storage location configured")
    return loc


def create_location(
    db: Session,
    payload: LocationCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> Location:
    code = payload.code.strip().upper()
    existing = db.scalar(select(Location).where(func.upper(Location.code) == code))
    if existing is not None:
        raise ConflictError(f"Location code '{code}' already exists")

    parent: Location | None = None
    if payload.parent_id is not None:
        parent = db.get(Location, payload.parent_id)
        if parent is None or (scope is not None and not scope.is_visible(parent.branch_id)):
            raise NotFoundError("Parent location not found")
    branch_id = _resolve_location_branch(db, payload, parent, scope)
    if payload.inventory_account_id is not None:
        from app.models.accounting import Account

        acc = db.get(Account, payload.inventory_account_id)
        if acc is None or not acc.is_active:
            raise NotFoundError("Selected GL Inventory account not found or inactive")

    location = Location(
        code=code,
        name=payload.name.strip(),
        location_type=payload.location_type.value,
        parent_id=payload.parent_id,
        branch_id=branch_id,
        inventory_account_id=payload.inventory_account_id,
        description=payload.description,
        is_active=True,
    )
    db.add(location)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="location.create",
        entity_type="location",
        entity_id=str(location.id),
        details={
            "code": location.code,
            "name": location.name,
            "branch_id": str(location.branch_id),
        },
    )
    db.commit()
    db.refresh(location)
    return location


def update_location(
    db: Session,
    location_id: uuid.UUID,
    payload: LocationUpdateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> Location:
    location = db.get(Location, location_id)
    if location is None:
        raise NotFoundError("Location not found")
    if scope is not None:
        scope.assert_visible(location.branch_id, "Location not found")

    if payload.name is not None:
        location.name = payload.name.strip()
    if payload.location_type is not None:
        location.location_type = payload.location_type.value
    if "inventory_account_id" in payload.model_fields_set:
        if payload.inventory_account_id is not None:
            from app.models.accounting import Account

            acc = db.get(Account, payload.inventory_account_id)
            if acc is None or not acc.is_active:
                raise NotFoundError("Selected GL Inventory account not found or inactive")
        location.inventory_account_id = payload.inventory_account_id
    if payload.description is not None:
        location.description = payload.description
    if payload.is_active is not None:
        if not payload.is_active and location.is_active:
            # Waits for a stock take that is just being started here.
            db.execute(
                select(Location.id).where(Location.id == location.id).with_for_update()
            ).all()
            open_count = open_count_at(db, location_id=location.id)
            if open_count is not None:
                raise ConflictError(
                    f"Stock take {open_count} is still open at '{location.code}'; finish or "
                    "cancel it first"
                )
        location.is_active = payload.is_active

    record_audit(
        db,
        actor_id=actor_id,
        action="location.update",
        entity_type="location",
        entity_id=str(location.id),
        details={"code": location.code, "is_active": location.is_active},
    )
    db.commit()
    db.refresh(location)
    return location


def _default_serialized_for_type(item_type: ItemType) -> bool:
    return item_type in {ItemType.CUSTOM_MODULE, ItemType.FINISHED_DEVICE}


def create_item(
    db: Session,
    payload: ItemCreateRequest,
    *,
    actor_id: uuid.UUID,
    can_create_brand: bool = False,
) -> ItemOut:
    """Create a catalogue item. ``can_create_brand``: the caller holds ``categories:write``, so
    an unknown legacy ``brand`` name may be added to the brand list."""
    lock_skus(db)
    sku = payload.sku.strip()
    existing = db.scalar(
        select(InventoryItem).where(func.lower(InventoryItem.sku) == sku.lower())
    )
    if existing is not None:
        raise ConflictError(f"Item SKU '{sku}' already exists")
    assert_skus_not_barcodes(db, [sku])

    if payload.category_id is not None and db.get(Category, payload.category_id) is None:
        raise NotFoundError("Category not found")
    brand = resolve_brand(
        db,
        brand_id=payload.brand_id,
        brand_text=payload.brand,
        can_create=can_create_brand,
        actor_id=actor_id,
    )

    is_serialized = (
        False
        if payload.item_type == ItemType.SERVICE
        else (
            payload.is_serialized
            if payload.is_serialized is not None
            else _default_serialized_for_type(payload.item_type)
        )
    )
    is_recurring = bool(payload.is_recurring) if payload.item_type == ItemType.SERVICE else False
    billing_period_months = (
        (payload.billing_period_months or 12)
        if is_recurring
        else None
    )

    base_unit = payload.unit_of_measure.strip().lower()
    if is_serialized and payload.whole_units_only is False:
        raise ValidationDomainError(SERIALIZED_IS_WHOLE)
    if (payload.track_batch or payload.track_expiry) and (
        payload.item_type is not ItemType.GOODS or is_serialized
    ):
        raise ValidationDomainError(BATCHES_ONLY_GOODS)
    item = InventoryItem(
        sku=sku,
        name=payload.name.strip(),
        name_bn=payload.name_bn,
        item_type=payload.item_type.value,
        category_id=payload.category_id,
        inventory_account_id=payload.inventory_account_id,
        sales_account_id=payload.sales_account_id,
        cogs_account_id=payload.cogs_account_id,
        expense_account_id=payload.expense_account_id,
        description=payload.description,
        brand_id=brand.id if brand is not None else None,
        supplier=payload.supplier.strip() if payload.supplier else None,
        part_number=payload.part_number.strip() if payload.part_number else None,
        unit_of_measure=base_unit,
        whole_units_only=(
            payload.whole_units_only
            if payload.whole_units_only is not None
            else is_serialized or base_unit == "pcs"
        ),
        scale_code=payload.scale_code,
        min_stock_threshold=payload.min_stock_threshold,
        unit_cost=payload.unit_cost,
        hs_code=payload.hs_code,
        vat_rate=payload.vat_rate,
        is_serialized=is_serialized,
        track_batch=payload.track_batch,
        track_expiry=payload.track_expiry,
        is_recurring=is_recurring,
        billing_period_months=billing_period_months,
        attributes=payload.attributes,
        notes=payload.notes,
    )
    _assert_scale_code(db, item)

    validated_bom_lines: list[tuple[InventoryItem, Decimal, str | None]] = []
    if payload.bom_lines:
        from app.services.inventory_service import validate_quantity_for_item

        if (
            payload.item_type.value in SIMPLE_PRODUCT_TYPES
            or payload.item_type == ItemType.SERVICE
        ):
            raise ValidationDomainError(
                "Goods, individual components and services cannot define a BOM"
            )

        seen_children: set[uuid.UUID] = set()
        for bl in payload.bom_lines:
            if bl.child_item_id in seen_children:
                raise ValidationDomainError("Duplicate child item in BOM lines")
            seen_children.add(bl.child_item_id)

            child = db.get(InventoryItem, bl.child_item_id)
            if child is None:
                raise NotFoundError(f"Child item {bl.child_item_id} not found")
            if (
                payload.item_type == ItemType.FACTORY_MODULE
                and child.item_type != ItemType.COMPONENT.value
            ):
                raise ValidationDomainError(
                    "Factory-made module composition can only include individual components"
                )
            if (
                payload.item_type == ItemType.CUSTOM_MODULE
                and child.item_type == ItemType.FINISHED_DEVICE.value
            ):
                raise ValidationDomainError(
                    "A custom module BOM cannot contain a finished machine"
                )
            validate_quantity_for_item(child, bl.quantity_per_unit)
            if (
                child.is_serialized
                and bl.quantity_per_unit != bl.quantity_per_unit.to_integral_value()
            ):
                raise ValidationDomainError(
                    f"Serialized item '{child.sku}' requires whole-unit BOM quantity"
                )
            validated_bom_lines.append((child, bl.quantity_per_unit, bl.notes))

    db.add(item)
    db.flush()
    add_first_prices(db, {item.id: payload.selling_price}, actor_id=actor_id)

    if validated_bom_lines:
        from app.models.bom import BomHeader, BomLine, FactoryModuleComposition

        if payload.item_type == ItemType.FACTORY_MODULE:
            for child, qty_per_unit, line_notes in validated_bom_lines:
                db.add(
                    FactoryModuleComposition(
                        factory_module_item_id=item.id,
                        component_item_id=child.id,
                        quantity_per_module=qty_per_unit,
                        notes=line_notes,
                    )
                )
            record_audit(
                db,
                actor_id=actor_id,
                action="factory_composition.set",
                entity_type="inventory_item",
                entity_id=str(item.id),
                details={"sku": item.sku, "line_count": len(validated_bom_lines)},
            )
        else:
            bom = BomHeader(
                output_item_id=item.id,
                version=1,
                is_active=True,
                notes=payload.bom_notes,
                created_by=actor_id,
            )
            db.add(bom)
            db.flush()
            for child, qty_per_unit, line_notes in validated_bom_lines:
                db.add(
                    BomLine(
                        bom_id=bom.id,
                        child_item_id=child.id,
                        quantity_per_unit=qty_per_unit,
                        notes=line_notes,
                    )
                )
            record_audit(
                db,
                actor_id=actor_id,
                action="bom.create",
                entity_type="bom_header",
                entity_id=str(bom.id),
                details={
                    "output_sku": item.sku,
                    "version": 1,
                    "is_active": True,
                },
            )

    record_audit(
        db,
        actor_id=actor_id,
        action="item.create",
        entity_type="inventory_item",
        entity_id=str(item.id),
        details={"sku": item.sku, "item_type": item.item_type}
        | ({"scale_code": item.scale_code} if item.scale_code is not None else {})
        | {flag: True for flag in ("track_batch", "track_expiry") if getattr(item, flag)},
    )
    db.commit()
    db.refresh(item)
    return to_item_out(item)


def _requested_status(item: InventoryItem, payload: ItemUpdateRequest) -> str:
    """New status from ``status`` and/or the legacy ``is_archived`` flag."""
    archived = ItemStatus.ARCHIVED.value
    if payload.status is not None:
        if payload.is_archived is not None and payload.is_archived != (
            payload.status.value == archived
        ):
            raise ValidationDomainError(
                f"'status' ({payload.status.value}) and 'is_archived' "
                f"({str(payload.is_archived).lower()}) do not agree"
            )
        return payload.status.value
    if payload.is_archived:
        return archived
    if payload.is_archived is False and item.status == archived:
        return ItemStatus.ACTIVE.value
    return item.status


def _audited_item_fields(item: InventoryItem, brand_name: str | None) -> dict[str, str | None]:
    return {
        "status": item.status,
        "brand": brand_name,
        "hs_code": item.hs_code,
        "vat_rate": format(item.vat_rate.normalize(), "f"),
        "unit_of_measure": item.unit_of_measure,
        "whole_units_only": str(item.whole_units_only).lower(),
        "scale_code": None if item.scale_code is None else str(item.scale_code),
        "min_stock_threshold": format(item.min_stock_threshold.normalize(), "f"),
    }


def update_item(
    db: Session,
    item_id: uuid.UUID,
    payload: ItemUpdateRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None = None,
    can_create_brand: bool = False,
) -> ItemOut:
    """Change a catalogue item. Its ``selling_price`` is the head-office retail price: another
    value needs ``prices:manage`` and applies from today."""
    if payload.scale_code is not None:
        lock_skus(db)  # scale codes are checked and taken one at a time
    item = db.scalar(
        select(InventoryItem)
        .options(joinedload(InventoryItem.category))
        .where(InventoryItem.id == item_id)
    )
    if item is None:
        raise NotFoundError("Inventory item not found")

    if payload.category_id is not None and db.get(Category, payload.category_id) is None:
        raise NotFoundError("Category not found")

    brand: Brand | None = None
    brand_sent = "brand_id" in payload.model_fields_set or payload.brand is not None
    if brand_sent:
        if payload.brand_id is None and "brand_id" in payload.model_fields_set and (
            payload.brand and payload.brand.strip()
        ):
            raise ValidationDomainError("'brand_id' is null but 'brand' names a brand")
        brand = resolve_brand(
            db,
            brand_id=payload.brand_id,
            brand_text=payload.brand,
            can_create=can_create_brand,
            actor_id=actor_id,
            current_brand_id=item.brand_id,
        )
    # Lock order: SKU, category, brand, price list, item row, units.
    if "selling_price" in payload.model_fields_set:
        lock_price_list(db)
    lock_item(db, item_id)

    brand_name = item.brand
    before = _audited_item_fields(item, brand_name)
    item.status = _requested_status(item, payload)
    if brand_sent:
        item.brand_id = brand.id if brand is not None else None
        brand_name = brand.name if brand is not None else None
    if payload.name is not None:
        item.name = payload.name.strip()
    if "name_bn" in payload.model_fields_set:
        item.name_bn = payload.name_bn
    if "hs_code" in payload.model_fields_set:
        item.hs_code = payload.hs_code
    if payload.vat_rate is not None:
        item.vat_rate = payload.vat_rate
    if "category_id" in payload.model_fields_set:
        item.category_id = payload.category_id
    for acc_field in (
        "inventory_account_id",
        "sales_account_id",
        "cogs_account_id",
        "expense_account_id",
    ):
        if acc_field in payload.model_fields_set:
            setattr(item, acc_field, getattr(payload, acc_field))
    if payload.description is not None:
        item.description = payload.description
    if payload.supplier is not None:
        item.supplier = payload.supplier.strip() or None
    if payload.part_number is not None:
        item.part_number = payload.part_number.strip() or None
    if payload.unit_of_measure is not None:
        base_unit = payload.unit_of_measure.strip().lower()
        if base_unit != item.unit_of_measure.strip().lower():
            assert_base_unit_can_change(db, item)
            item.unit_of_measure = base_unit
            if payload.whole_units_only is None:
                item.whole_units_only = item.is_serialized or base_unit == "pcs"
    is_serialized = item.is_serialized
    if payload.is_serialized is not None and item.item_type != ItemType.SERVICE.value:
        is_serialized = payload.is_serialized
    if is_serialized and payload.whole_units_only is False:
        raise ValidationDomainError(SERIALIZED_IS_WHOLE)
    if is_serialized and item.tracks_batches:
        raise ValidationDomainError(BATCHES_ONLY_GOODS)
    whole_units_only = is_serialized or (
        payload.whole_units_only
        if payload.whole_units_only is not None
        else item.whole_units_only
    )
    if whole_units_only and not item.whole_units_only:
        assert_can_be_whole(db, item)
    item.whole_units_only = whole_units_only
    if (
        payload.min_stock_threshold is not None
        and payload.min_stock_threshold != item.min_stock_threshold
    ):
        if actor_role is not None and not has_permission(actor_role, "branches:all"):
            raise ForbiddenError(
                "Only users with access to all branches can change the default reorder level. "
                "Set the level of your own branch instead"
            )
        item.min_stock_threshold = payload.min_stock_threshold
    if payload.unit_cost is not None:
        item.unit_cost = payload.unit_cost
    if (
        "selling_price" in payload.model_fields_set
        and payload.selling_price != item.selling_price
    ):
        set_central_retail_price(
            db, item, payload.selling_price, actor_id=actor_id, actor_role=actor_role
        )
    if (
        payload.is_serialized is not None
        and item.item_type != ItemType.SERVICE.value
        and payload.is_serialized != item.is_serialized
    ):
        from app.models.manufacturing import SerialUnit

        has_stock = db.scalar(
            select(InventoryBalance.id)
            .where(
                InventoryBalance.item_id == item.id,
                or_(
                    InventoryBalance.quantity_on_hand != 0,
                    InventoryBalance.quantity_reserved != 0,
                    InventoryBalance.quantity_quarantined != 0,
                ),
            )
            .limit(1)
        )
        has_serials = db.scalar(
            select(SerialUnit.id).where(SerialUnit.item_id == item.id).limit(1)
        )
        if has_stock is not None or has_serials is not None:
            raise ConflictError(
                f"Cannot change serialization tracking for '{item.sku}' while it has "
                "stock balances or serial units."
            )
        item.is_serialized = payload.is_serialized
    if "scale_code" in payload.model_fields_set:
        item.scale_code = payload.scale_code
    _assert_scale_code(db, item)
    if item.item_type == ItemType.SERVICE.value:
        if payload.is_recurring is not None:
            item.is_recurring = payload.is_recurring
            if not item.is_recurring:
                item.billing_period_months = None
            elif item.billing_period_months is None:
                item.billing_period_months = 12
        if "billing_period_months" in payload.model_fields_set:
            if item.is_recurring:
                item.billing_period_months = payload.billing_period_months or 12
            else:
                item.billing_period_months = None
    if payload.attributes is not None:
        item.attributes = payload.attributes
    if payload.notes is not None:
        item.notes = payload.notes

    record_audit(
        db,
        actor_id=actor_id,
        action="item.update",
        entity_type="inventory_item",
        entity_id=str(item.id),
        details={
            "sku": item.sku,
            "is_archived": item.status == ItemStatus.ARCHIVED.value,
            "before": before,
            "after": _audited_item_fields(item, brand_name),
        },
    )
    db.commit()
    db.refresh(item)
    return to_item_out(item)


def get_item_with_stock(
    db: Session, item_id: uuid.UUID, *, scope: BranchScope | None = None
) -> ItemWithStockOut:
    """Item with stock totals; with a scope the totals cover only the scope's branches."""
    item = db.scalar(
        select(InventoryItem)
        .options(joinedload(InventoryItem.category))
        .where(InventoryItem.id == item_id)
    )
    if item is None:
        raise NotFoundError("Inventory item not found")

    agg_stmt = select(
        func.coalesce(func.sum(InventoryBalance.quantity_on_hand), 0),
        func.coalesce(func.sum(InventoryBalance.quantity_reserved), 0),
        func.coalesce(func.sum(InventoryBalance.quantity_quarantined), 0),
        func.coalesce(
            func.sum(InventoryBalance.quantity_on_hand * InventoryBalance.unit_cost), 0
        ),
        func.count().filter(InventoryBalance.quantity_on_hand < 0),
    ).where(InventoryBalance.item_id == item.id)
    if scope is not None:
        agg_stmt = scope.filter(
            agg_stmt.join(Location, Location.id == InventoryBalance.location_id),
            Location.branch_id,
        )
    agg = db.execute(agg_stmt).one()
    on_hand = Decimal(agg[0])
    reserved = Decimal(agg[1])
    quarantined = Decimal(agg[2])
    total_value = Decimal(agg[3]).quantize(Decimal("0.0001"))
    expired = Decimal("0")
    if item.tracks_batches:
        expired = expired_per_item(db, [item.id], scope=scope).get(item.id, expired)
    available = on_hand - reserved - expired
    on_order_stmt = (
        select(
            func.coalesce(
                func.sum(
                    PurchaseOrderItem.quantity_ordered - PurchaseOrderItem.quantity_received
                ),
                0,
            )
        )
        .join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id)
        .where(
            PurchaseOrderItem.item_id == item.id,
            PurchaseOrder.status.in_(
                [
                    PurchaseOrderStatus.ORDERED.value,
                    PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
                ]
            ),
            PurchaseOrderItem.quantity_ordered > PurchaseOrderItem.quantity_received,
        )
    )
    if scope is not None:
        on_order_stmt = scope.filter(on_order_stmt, PurchaseOrder.branch_id)
    on_order = Decimal(db.scalar(on_order_stmt) or 0)
    low = low_branches_per_item(scope, item_ids=[item.id])
    low_row = db.execute(select(low.c.low_branches, low.c.level)).one_or_none()
    low_branches: int = low_row.low_branches if low_row is not None else 0
    level: Decimal = low_row.level if low_row is not None else Decimal("0")
    status = compute_stock_status(
        available, low_branches > 0, item.is_archived, item_type=item.item_type
    )

    return ItemWithStockOut(
        **to_item_out(item).model_dump(),
        total_on_hand=on_hand,
        total_reserved=reserved,
        total_expired=expired,
        total_available=available,
        total_on_order=on_order,
        total_quarantined=quarantined,
        total_stock_value=total_value,
        stock_status=status,
        effective_reorder_level=level if _one_branch(scope) else None,
        low_branch_count=low_branches,
        negative_location_count=agg[4],
        negative_stock_allowed=may_go_negative(item)
        and policy_allows(item.negative_stock_policy, company_allows_negative(db)),
    )


def _one_branch(scope: BranchScope | None) -> bool:
    """One reorder level can be shown; over several branches there is no single one."""
    return scope is not None and scope.active_branch_id is not None


def list_items_with_stock(
    db: Session,
    *,
    search: str | None = None,
    item_type: ItemType | None = None,
    category_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    stock_status: str | None = None,
    include_archived: bool = False,
    brand_id: uuid.UUID | None = None,
    status: ItemStatus | None = None,
    variant_group_id: uuid.UUID | None = None,
    item_ids: Collection[uuid.UUID] | None = None,
    sort: str | None = None,
    can_see_costs: bool = True,
    page: int = 1,
    page_size: int = 25,
    scope: BranchScope | None = None,
) -> tuple[list[ItemWithStockOut], int]:
    """Items with stock totals; with a scope, totals cover only the scope's branches and a
    ``location_id`` outside the scope is 404. A category includes its sub-categories; an
    explicit ``status`` overrides ``include_archived``."""
    if scope is not None and location_id is not None:
        loc = db.get(Location, location_id)
        if loc is None or not scope.is_visible(loc.branch_id):
            raise NotFoundError("Location not found")
    bal_subq = select(
        InventoryBalance.item_id.label("item_id"),
        func.coalesce(func.sum(InventoryBalance.quantity_on_hand), 0).label("on_hand"),
        func.coalesce(func.sum(InventoryBalance.quantity_reserved), 0).label("reserved"),
        func.coalesce(func.sum(InventoryBalance.quantity_quarantined), 0).label("quarantined"),
        func.coalesce(
            func.sum(InventoryBalance.quantity_on_hand * InventoryBalance.unit_cost), 0
        ).label("stock_value"),
        func.count().filter(InventoryBalance.quantity_on_hand < 0).label("negative"),
    )
    if location_id is not None:
        bal_subq = bal_subq.where(InventoryBalance.location_id == location_id)
    if scope is not None:
        bal_subq = scope.filter(
            bal_subq.join(Location, Location.id == InventoryBalance.location_id),
            Location.branch_id,
        )
    bal_subq = bal_subq.group_by(InventoryBalance.item_id)
    bal_cte = bal_subq.subquery()

    po_subq = (
        select(
            PurchaseOrderItem.item_id.label("item_id"),
            func.coalesce(
                func.sum(
                    PurchaseOrderItem.quantity_ordered - PurchaseOrderItem.quantity_received
                ),
                0,
            ).label("on_order"),
        )
        .join(PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id)
        .where(
            PurchaseOrder.status.in_(
                [
                    PurchaseOrderStatus.ORDERED.value,
                    PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
                ]
            ),
            PurchaseOrderItem.quantity_ordered > PurchaseOrderItem.quantity_received,
        )
    )
    if location_id is not None:
        po_subq = po_subq.where(PurchaseOrder.destination_location_id == location_id)
    if scope is not None:
        po_subq = scope.filter(po_subq, PurchaseOrder.branch_id)
    po_cte = po_subq.group_by(PurchaseOrderItem.item_id).subquery()

    on_hand_expr = func.coalesce(bal_cte.c.on_hand, 0)
    reserved_expr = func.coalesce(bal_cte.c.reserved, 0)
    quarantined_expr = func.coalesce(bal_cte.c.quarantined, 0)
    stock_value_expr = func.coalesce(bal_cte.c.stock_value, 0)
    on_order_expr = func.coalesce(po_cte.c.on_order, 0)
    # The filters and the order on available need the expired quantity of all items; otherwise it
    # is read for the tracked items of the page only.
    expired_cte = (
        expired_stmt(BatchBalance.item_id, scope=scope, location_id=location_id).subquery()
        if stock_status in ("out_of_stock", "in_stock")
        or sort in ("available", "-available")
        else None
    )
    available_expr: ColumnElement[Decimal] = on_hand_expr - reserved_expr
    if expired_cte is not None:
        available_expr = available_expr - func.coalesce(expired_cte.c.quantity, 0)
    negative_expr = func.coalesce(bal_cte.c.negative, 0)

    filters: list[ColumnElement[bool]] = []
    parent_category = aliased(Category)
    if status is not None:
        filters.append(InventoryItem.status == status.value)
    elif not include_archived:
        filters.append(InventoryItem.is_archived.is_(False))
    if brand_id is not None:
        filters.append(InventoryItem.brand_id == brand_id)
    if variant_group_id is not None:
        filters.append(InventoryItem.variant_group_id == variant_group_id)
    if item_ids is not None:
        filters.append(InventoryItem.id.in_(item_ids))
    if item_type is not None:
        filters.append(InventoryItem.item_type == item_type.value)
    if category_id is not None:
        filters.append(or_(Category.id == category_id, Category.parent_id == category_id))
    search = (search or "").replace("\x00", "")
    if search.strip():
        # Bangla letters can be typed in two Unicode forms: try the text as typed and as stored.
        terms = {search.strip(), clean_text(search)}
        filters.append(
            or_(
                *(
                    column.icontains(term, autoescape=True)
                    for term in sorted(terms)
                    for column in (
                        InventoryItem.sku,
                        InventoryItem.name,
                        InventoryItem.name_bn,
                        InventoryItem.part_number,
                        Brand.name,
                        Category.name,
                        Category.name_bn,
                        parent_category.name,
                        parent_category.name_bn,
                    )
                ),
                InventoryItem.id.in_(
                    select(Barcode.item_id).where(
                        Barcode.scan_key == scan_key(search),
                        Barcode.is_active,
                        Barcode.item_id.is_not(None),
                    )
                ),
            )
        )
    if location_id is not None:
        filters.append(or_(bal_cte.c.item_id.is_not(None), po_cte.c.item_id.is_not(None)))
    if stock_status == "service":
        filters.append(InventoryItem.item_type == ItemType.SERVICE.value)
    elif stock_status == "out_of_stock":
        filters.append(InventoryItem.item_type != ItemType.SERVICE.value)
        filters.append(available_expr <= 0)
    elif stock_status == "low_stock":
        # Everything to reorder, also with nothing left.
        filters.append(InventoryItem.id.in_(low_item_ids(scope, location_id=location_id)))
    elif stock_status == "in_stock":
        filters.append(InventoryItem.item_type != ItemType.SERVICE.value)
        filters.append(available_expr > 0)
        filters.append(InventoryItem.id.not_in(low_item_ids(scope, location_id=location_id)))
    elif stock_status == "negative":
        filters.append(negative_expr > 0)

    base_stmt = (
        select(
            InventoryItem,
            on_hand_expr.label("total_on_hand"),
            reserved_expr.label("total_reserved"),
            on_order_expr.label("total_on_order"),
            quarantined_expr.label("total_quarantined"),
            stock_value_expr.label("total_stock_value"),
            negative_expr.label("negative_locations"),
        )
        .outerjoin(Category, InventoryItem.category_id == Category.id)
        .outerjoin(parent_category, Category.parent_id == parent_category.id)
        .outerjoin(Brand, InventoryItem.brand_id == Brand.id)
        .outerjoin(bal_cte, InventoryItem.id == bal_cte.c.item_id)
        .outerjoin(po_cte, InventoryItem.id == po_cte.c.item_id)
        .options(
            contains_eager(InventoryItem.category).contains_eager(
                Category.parent.of_type(parent_category)
            ),
            contains_eager(InventoryItem.brand_ref),
            selectinload(InventoryItem.units),
        )
    )
    if expired_cte is not None:
        base_stmt = base_stmt.outerjoin(expired_cte, expired_cte.c.item_id == InventoryItem.id)
    if filters:
        base_stmt = base_stmt.where(*filters)

    count_stmt = (
        select(func.count())
        .select_from(InventoryItem)
        .outerjoin(Category, InventoryItem.category_id == Category.id)
        .outerjoin(parent_category, Category.parent_id == parent_category.id)
        .outerjoin(Brand, InventoryItem.brand_id == Brand.id)
        .outerjoin(bal_cte, InventoryItem.id == bal_cte.c.item_id)
        .outerjoin(po_cte, InventoryItem.id == po_cte.c.item_id)
    )
    if expired_cte is not None:
        count_stmt = count_stmt.outerjoin(expired_cte, expired_cte.c.item_id == InventoryItem.id)
    if filters:
        count_stmt = count_stmt.where(*filters)

    is_service = InventoryItem.item_type == ItemType.SERVICE.value
    order = order_by_sort(
        sort,
        {
            "sku": InventoryItem.sku,
            "name": InventoryItem.name,
            "item_type": InventoryItem.item_type,
            "category": func.coalesce(
                parent_category.name + literal(" ") + Category.name, Category.name
            ),
            # A service has no stock: it stays at the end.
            "available": case((is_service, None), else_=available_expr),
            "on_order": on_order_expr,
            "unit_cost": InventoryItem.unit_cost,
            "stock_value": case((is_service, None), else_=stock_value_expr),
        },
        cost_keys=frozenset({"unit_cost", "stock_value"}),
        can_see_costs=can_see_costs,
    )
    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(
        base_stmt.order_by(*order, InventoryItem.name.asc(), InventoryItem.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    # The levels of the items of this page only: for all items it doubles the time of the list.
    low = low_branches_per_item(
        scope, location_id=location_id, item_ids=[row[0].id for row in rows]
    )
    levels = {r.item_id: (r.level, r.low_branches) for r in db.execute(select(low))}
    expired_by_item = expired_per_item(
        db,
        [row[0].id for row in rows if row[0].tracks_batches],
        scope=scope,
        location_id=location_id,
    )
    company_allows = company_allows_negative(db)
    one_level = _one_branch(scope) or location_id is not None
    results = [
        ItemWithStockOut(
            **to_item_out(row[0]).model_dump(),
            total_on_hand=Decimal(row[1]),
            total_reserved=Decimal(row[2]),
            total_expired=expired,
            total_available=available,
            total_on_order=Decimal(row[3]),
            total_quarantined=Decimal(row[4]),
            total_stock_value=Decimal(row[5]).quantize(Decimal("0.0001")),
            stock_status=compute_stock_status(
                available,
                low_branches > 0,
                row[0].is_archived,
                item_type=row[0].item_type,
            ),
            effective_reorder_level=Decimal(level) if one_level else None,
            low_branch_count=low_branches,
            negative_location_count=row.negative_locations,
            negative_stock_allowed=may_go_negative(row[0])
            and policy_allows(row[0].negative_stock_policy, company_allows),
        )
        for row in rows
        for level, low_branches in [levels.get(row[0].id, (Decimal("0"), 0))]
        for expired in [expired_by_item.get(row[0].id, Decimal("0"))]
        for available in [Decimal(row[1]) - Decimal(row[2]) - expired]
    ]
    return results, total


def to_item_out(item: InventoryItem) -> ItemOut:
    category = item.category
    parent = category.parent if category is not None else None
    image_url = (
        f"/api/items/{item.id}/image?v={item.image_id}" if item.image_id is not None else None
    )
    return ItemOut(
        id=item.id,
        sku=item.sku,
        name=item.name,
        name_bn=item.name_bn,
        item_type=ItemType(item.item_type),
        category_id=item.category_id,
        category_name=category.name if category is not None else None,
        parent_category_name=parent.name if parent is not None else None,
        inventory_account_id=item.inventory_account_id,
        sales_account_id=item.sales_account_id,
        cogs_account_id=item.cogs_account_id,
        expense_account_id=item.expense_account_id,
        description=item.description,
        brand_id=item.brand_id,
        brand=item.brand,
        hs_code=item.hs_code,
        vat_rate=item.vat_rate,
        supplier=item.supplier,
        part_number=item.part_number,
        unit_of_measure=item.unit_of_measure,
        whole_units_only=item.whole_units_only,
        scale_code=item.scale_code,
        units=[ItemUnitOut.model_validate(unit) for unit in item.units],
        min_stock_threshold=item.min_stock_threshold,
        negative_stock_policy=NegativeStockPolicy(item.negative_stock_policy),
        unit_cost=item.unit_cost,
        selling_price=item.selling_price,
        price_locked=item.price_locked,
        is_serialized=item.is_serialized,
        track_batch=item.track_batch,
        track_expiry=item.track_expiry,
        is_recurring=item.is_recurring,
        billing_period_months=item.billing_period_months,
        attributes=item.attributes,
        status=ItemStatus(item.status),
        is_archived=item.is_archived,
        image_url=image_url,
        thumb_url=f"{image_url}&size=thumb" if image_url is not None else None,
        variant_group_id=item.variant_group_id,
        variant_attributes=item.variant_attributes,
        notes=item.notes,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def validate_location_type(loc_type: str) -> LocationType:
    try:
        return LocationType(loc_type)
    except ValueError as exc:
        raise ValidationDomainError(f"Unsupported location type: {loc_type}") from exc


def delete_category(
    db: Session, category_id: uuid.UUID, *, actor_id: uuid.UUID
) -> None:
    """Delete an unused category; reject if items or subcategories reference it."""
    lock_categories(db)
    category = db.get(Category, category_id)
    if category is None:
        raise NotFoundError("Category not found")

    in_use_item = db.scalar(
        select(InventoryItem.id).where(InventoryItem.category_id == category_id).limit(1)
    )
    has_child = db.scalar(
        select(Category.id).where(Category.parent_id == category_id).limit(1)
    )
    if in_use_item is not None or has_child is not None:
        raise ConflictError(
            "Category is referenced by items or subcategories; deactivate it instead."
        )

    name = category.name
    db.delete(category)
    record_audit(
        db,
        actor_id=actor_id,
        action="category.delete",
        entity_type="category",
        entity_id=str(category_id),
        details={"name": name},
    )
    db.commit()


def delete_location(
    db: Session,
    location_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> None:
    """Delete an unused storage location (excluding MAIN)."""
    from app.models.disassembly import DisassemblyRecord
    from app.models.inventory import StockMovement
    from app.models.manufacturing import AssemblyBatch, AssemblyConsumption, SerialUnit
    from app.models.shipment import Shipment

    location = db.get(Location, location_id)
    if location is None:
        raise NotFoundError("Location not found")
    if scope is not None:
        scope.assert_visible(location.branch_id, "Location not found")
    if location.code == "MAIN":
        raise ValidationDomainError("Default MAIN location cannot be deleted")

    has_nonzero_bal = db.scalar(
        select(InventoryBalance.id)
        .where(
            InventoryBalance.location_id == location_id,
            or_(
                InventoryBalance.quantity_on_hand != 0,
                InventoryBalance.quantity_reserved != 0,
                InventoryBalance.quantity_quarantined != 0,
            ),
        )
        .limit(1)
    )
    has_movement = db.scalar(
        select(StockMovement.id)
        .where(
            or_(
                StockMovement.location_id == location_id,
                StockMovement.source_location_id == location_id,
                StockMovement.dest_location_id == location_id,
            )
        )
        .limit(1)
    )
    has_other = (
        db.scalar(
            select(StockBatchEntry.id).where(StockBatchEntry.location_id == location_id).limit(1)
        )
        or db.scalar(select(StockCount.id).where(StockCount.location_id == location_id).limit(1))
        or db.scalar(select(Location.id).where(Location.parent_id == location_id).limit(1))
        or db.scalar(
            select(SerialUnit.id)
            .where(SerialUnit.current_location_id == location_id)
            .limit(1)
        )
        or db.scalar(
            select(AssemblyBatch.id).where(AssemblyBatch.location_id == location_id).limit(1)
        )
        or db.scalar(
            select(AssemblyConsumption.id)
            .where(AssemblyConsumption.location_id == location_id)
            .limit(1)
        )
        or db.scalar(
            select(DisassemblyRecord.id)
            .where(DisassemblyRecord.location_id == location_id)
            .limit(1)
        )
        or db.scalar(
            select(Shipment.id).where(Shipment.source_location_id == location_id).limit(1)
        )
        or db.scalar(
            select(PurchaseOrder.id)
            .where(PurchaseOrder.destination_location_id == location_id)
            .limit(1)
        )
        or db.scalar(
            select(PurchaseOrderReceipt.id)
            .where(PurchaseOrderReceipt.location_id == location_id)
            .limit(1)
        )
    )
    if has_nonzero_bal is not None or has_movement is not None or has_other is not None:
        raise ConflictError(
            f"Location '{location.code}' has stock or operational history; "
            "deactivate it instead."
        )

    code = location.code
    db.execute(delete(BatchBalance).where(BatchBalance.location_id == location_id))
    db.execute(delete(InventoryBalance).where(InventoryBalance.location_id == location_id))
    db.delete(location)
    record_audit(
        db,
        actor_id=actor_id,
        action="location.delete",
        entity_type="location",
        entity_id=str(location_id),
        details={"code": code},
    )
    db.commit()


def _delete_batches(db: Session, item_id: uuid.UUID) -> None:
    """Batches only go together with their item, before its movements and balances."""
    db.execute(delete(StockBatchEntry).where(StockBatchEntry.item_id == item_id))
    db.execute(delete(BatchBalance).where(BatchBalance.item_id == item_id))
    db.execute(delete(ItemBatch).where(ItemBatch.item_id == item_id))


def delete_item(
    db: Session,
    item_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None = None,
    force: bool = False,
) -> None:
    """Hard-delete an unreferenced item, or (when force=True) purge non-active history."""
    from app.models.accounting import JournalLine
    from app.models.bom import BomHeader, BomLine, FactoryModuleComposition
    from app.models.disassembly import DisassemblyRecord, DisassemblyRecovery
    from app.models.inventory import StockMovement
    from app.models.manufacturing import (
        AssemblyBatch,
        AssemblyConsumption,
        SerialGenealogy,
        SerialUnit,
    )
    from app.models.service_subscription import ServiceSubscription
    from app.models.shipment import Shipment, ShipmentItem, ShipmentReturnItem, ShipmentSerial
    from app.models.stock_adjustment import StockAdjustmentLine

    item = lock_item(db, item_id)

    if not force:
        reasons: list[str] = []
        if db.scalar(
            select(InventoryBalance.id)
            .where(
                InventoryBalance.item_id == item_id,
                or_(
                    InventoryBalance.quantity_on_hand != 0,
                    InventoryBalance.quantity_reserved != 0,
                    InventoryBalance.quantity_quarantined != 0,
                ),
            )
            .limit(1)
        ):
            reasons.append("non-zero stock balances")
        if db.scalar(select(StockMovement.id).where(StockMovement.item_id == item_id).limit(1)):
            reasons.append("stock movements")
        if db.scalar(
            select(StockBatchEntry.id).where(StockBatchEntry.item_id == item_id).limit(1)
        ):
            reasons.append("batch history")
        if db.scalar(select(BomHeader.id).where(BomHeader.output_item_id == item_id).limit(1)) or (
            db.scalar(select(BomLine.id).where(BomLine.child_item_id == item_id).limit(1))
        ):
            reasons.append("BOM definitions")
        if db.scalar(
            select(AssemblyBatch.id).where(AssemblyBatch.output_item_id == item_id).limit(1)
        ) or db.scalar(
            select(AssemblyConsumption.id)
            .where(AssemblyConsumption.consumed_item_id == item_id)
            .limit(1)
        ):
            reasons.append("manufacturing/assembly batches")
        if db.scalar(select(SerialUnit.id).where(SerialUnit.item_id == item_id).limit(1)):
            reasons.append("serial units")
        if db.scalar(
            select(DisassemblyRecord.id).where(DisassemblyRecord.source_item_id == item_id).limit(1)
        ) or db.scalar(
            select(DisassemblyRecovery.id)
            .where(DisassemblyRecovery.recovered_item_id == item_id)
            .limit(1)
        ):
            reasons.append("disassembly records")
        if db.scalar(select(ShipmentItem.id).where(ShipmentItem.item_id == item_id).limit(1)) or (
            db.scalar(
                select(ShipmentReturnItem.id)
                .where(ShipmentReturnItem.item_id == item_id)
                .limit(1)
            )
        ):
            reasons.append("shipments")
        if db.scalar(
            select(PurchaseOrderItem.id).where(PurchaseOrderItem.item_id == item_id).limit(1)
        ):
            reasons.append("purchase orders")
        if db.scalar(
            select(ServiceSubscription.id)
            .where(ServiceSubscription.service_item_id == item_id)
            .limit(1)
        ):
            reasons.append("recurring service schedules")
        if db.scalar(
            select(StockAdjustmentLine.id)
            .where(StockAdjustmentLine.item_id == item_id)
            .limit(1)
        ):
            reasons.append("stock adjustment requests")
        if db.scalar(
            select(StockCountLine.id).where(StockCountLine.item_id == item_id).limit(1)
        ):
            reasons.append("stock takes")
        if db.scalar(
            select(JournalLine.id).where(JournalLine.item_id == item_id).limit(1)
        ):
            reasons.append("accounting journal entries")

        if reasons:
            raise ConflictError(
                f"Cannot delete '{item.sku}' because it is referenced by {', '.join(reasons)}. "
                "Archive or force-delete instead."
            )

        sku = item.sku
        _delete_batches(db, item_id)
        db.execute(delete(InventoryBalance).where(InventoryBalance.item_id == item_id))
        removed_prices = remove_item_prices(db, item, actor_role=actor_role)
        removed_barcodes = _remove_item_barcodes(db, item)
        db.delete(item)
        record_audit(
            db,
            actor_id=actor_id,
            action="item.delete",
            entity_type="inventory_item",
            entity_id=str(item_id),
            details={"sku": sku, "prices": removed_prices, "barcodes": removed_barcodes},
        )
        db.commit()
        return

    # Force-delete path: block only if active batches or active shipments still reference it
    if db.scalar(select(JournalLine.id).where(JournalLine.item_id == item_id).limit(1)):
        raise ConflictError(
            f"Cannot delete '{item.sku}' because it has posted accounting journal history; "
            "archive it instead."
        )
    if db.scalar(
        select(StockMovement.id)
        .where(
            StockMovement.item_id == item_id,
            StockMovement.journal_entry_id.is_not(None),
        )
        .limit(1)
    ):
        raise ConflictError(
            f"Cannot delete '{item.sku}' because its stock movements have accounting entries; "
            "archive it instead."
        )
    active_batch = db.scalar(
        select(AssemblyBatch.batch_code)
        .outerjoin(AssemblyConsumption, AssemblyConsumption.batch_id == AssemblyBatch.id)
        .where(
            AssemblyBatch.status != "reversed",
            or_(
                AssemblyBatch.output_item_id == item_id,
                AssemblyConsumption.consumed_item_id == item_id,
            ),
        )
        .limit(1)
    )
    if active_batch is not None:
        raise ConflictError(
            f"Reverse active batch '{active_batch}' first before force-deleting '{item.sku}'."
        )

    active_shipment = db.scalar(
        select(Shipment.shipment_code)
        .outerjoin(ShipmentItem, ShipmentItem.shipment_id == Shipment.id)
        .where(
            Shipment.status.notin_(["draft", "cancelled"]),
            ShipmentItem.item_id == item_id,
        )
        .limit(1)
    )
    if active_shipment is not None:
        raise ConflictError(
            f"Cancel active shipment '{active_shipment}' first before force-deleting '{item.sku}'."
        )

    active_po = db.scalar(
        select(PurchaseOrder.po_number)
        .outerjoin(PurchaseOrderItem, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id)
        .where(
            PurchaseOrder.status.in_(["ordered", "partially_received"]),
            PurchaseOrderItem.item_id == item_id,
        )
        .limit(1)
    )
    if active_po is not None:
        raise ConflictError(
            f"Complete or cancel active PO '{active_po}' first before force-deleting '{item.sku}'."
        )

    open_count = open_count_of_item(db, item_id)
    if open_count is not None:
        raise ConflictError(
            f"Finish or cancel stock take '{open_count}' first before force-deleting '{item.sku}'."
        )

    own_batch_ids = list(
        db.scalars(select(AssemblyBatch.id).where(AssemblyBatch.output_item_id == item_id)).all()
    )
    serial_conds = [SerialUnit.item_id == item_id]
    if own_batch_ids:
        serial_conds.append(SerialUnit.batch_id.in_(own_batch_ids))
    serial_ids = list(db.scalars(select(SerialUnit.id).where(or_(*serial_conds))).all())

    draft_cancel_ship_item_ids = list(
        db.scalars(
            select(ShipmentItem.id)
            .join(Shipment, ShipmentItem.shipment_id == Shipment.id)
            .where(
                ShipmentItem.item_id == item_id,
                Shipment.status.in_(["draft", "cancelled"]),
            )
        ).all()
    )

    if serial_ids or own_batch_ids:
        gen_conds = []
        if serial_ids:
            gen_conds.append(SerialGenealogy.parent_serial_id.in_(serial_ids))
            gen_conds.append(SerialGenealogy.child_serial_id.in_(serial_ids))
        if own_batch_ids:
            gen_conds.append(SerialGenealogy.batch_id.in_(own_batch_ids))
        db.execute(delete(SerialGenealogy).where(or_(*gen_conds)))

    removed_barcodes = _remove_item_barcodes(db, item)
    if serial_ids:
        db.execute(delete(Barcode).where(Barcode.serial_unit_id.in_(serial_ids)))

    rec_conds = [DisassemblyRecovery.recovered_item_id == item_id]
    if serial_ids:
        rec_conds.append(DisassemblyRecovery.recovered_serial_id.in_(serial_ids))
    db.execute(delete(DisassemblyRecovery).where(or_(*rec_conds)))

    dis_conds = [DisassemblyRecord.source_item_id == item_id]
    if serial_ids:
        dis_conds.append(DisassemblyRecord.source_serial_id.in_(serial_ids))
    db.execute(delete(DisassemblyRecord).where(or_(*dis_conds)))

    if serial_ids or draft_cancel_ship_item_ids:
        ss_conds = []
        if serial_ids:
            ss_conds.append(ShipmentSerial.serial_unit_id.in_(serial_ids))
        if draft_cancel_ship_item_ids:
            ss_conds.append(ShipmentSerial.shipment_item_id.in_(draft_cancel_ship_item_ids))
        db.execute(delete(ShipmentSerial).where(or_(*ss_conds)))

    ret_conds = [ShipmentReturnItem.item_id == item_id]
    if serial_ids:
        ret_conds.append(ShipmentReturnItem.serial_unit_id.in_(serial_ids))
    db.execute(delete(ShipmentReturnItem).where(or_(*ret_conds)))

    if draft_cancel_ship_item_ids:
        db.execute(delete(ShipmentItem).where(ShipmentItem.id.in_(draft_cancel_ship_item_ids)))

    ac_conds = [AssemblyConsumption.consumed_item_id == item_id]
    if own_batch_ids:
        ac_conds.append(AssemblyConsumption.batch_id.in_(own_batch_ids))
    if serial_ids:
        ac_conds.append(AssemblyConsumption.consumed_serial_id.in_(serial_ids))
    db.execute(delete(AssemblyConsumption).where(or_(*ac_conds)))

    if serial_ids:
        db.execute(delete(SerialUnit).where(SerialUnit.id.in_(serial_ids)))
    if own_batch_ids:
        db.execute(delete(AssemblyBatch).where(AssemblyBatch.id.in_(own_batch_ids)))

    own_bom_ids = list(
        db.scalars(select(BomHeader.id).where(BomHeader.output_item_id == item_id)).all()
    )
    bom_line_conds = [BomLine.child_item_id == item_id]
    if own_bom_ids:
        bom_line_conds.append(BomLine.bom_id.in_(own_bom_ids))
    db.execute(delete(BomLine).where(or_(*bom_line_conds)))
    db.execute(delete(BomHeader).where(BomHeader.output_item_id == item_id))
    db.execute(
        delete(FactoryModuleComposition).where(
            or_(
                FactoryModuleComposition.factory_module_item_id == item_id,
                FactoryModuleComposition.component_item_id == item_id,
            )
        )
    )

    db.execute(
        delete(PurchaseOrderReceiptLine).where(PurchaseOrderReceiptLine.item_id == item_id)
    )
    db.execute(delete(PurchaseOrderItem).where(PurchaseOrderItem.item_id == item_id))
    db.execute(delete(StockAdjustmentLine).where(StockAdjustmentLine.item_id == item_id))
    db.execute(delete(StockCountEntry).where(StockCountEntry.item_id == item_id))
    db.execute(delete(StockCountLine).where(StockCountLine.item_id == item_id))

    db.execute(
        update(StockMovement)
        .where(StockMovement.item_id == item_id)
        .values(reversed_movement_id=None)
    )
    db.execute(delete(StockCostSettlement).where(StockCostSettlement.item_id == item_id))
    _delete_batches(db, item_id)
    db.execute(delete(StockMovement).where(StockMovement.item_id == item_id))
    db.execute(delete(InventoryBalance).where(InventoryBalance.item_id == item_id))

    sku = item.sku
    removed_prices = remove_item_prices(db, item, actor_role=actor_role)
    db.delete(item)
    record_audit(
        db,
        actor_id=actor_id,
        action="item.force_delete",
        entity_type="inventory_item",
        entity_id=str(item_id),
        details={"sku": sku, "prices": removed_prices, "barcodes": removed_barcodes},
    )
    db.commit()


def get_item_suggestions(db: Session) -> ItemSuggestionsOut:
    """Active brand names, and distinct suppliers across items and active vendors."""
    from app.models.shipment import Recipient

    brands = db.scalars(select(Brand.name).where(Brand.is_active.is_(True))).all()
    supplier_rows = db.scalars(
        select(InventoryItem.supplier).where(InventoryItem.supplier.is_not(None)).distinct()
    ).all()
    vendor_rows = db.execute(
        select(Recipient.company_name, Recipient.name).where(
            Recipient.recipient_type == "vendor",
            Recipient.is_archived.is_(False),
        )
    ).all()

    supplier_map: dict[str, str] = {}
    for s in supplier_rows:
        clean = (s or "").strip()
        if clean and clean.lower() not in supplier_map:
            supplier_map[clean.lower()] = clean
    for comp, name in vendor_rows:
        clean = (comp or name or "").strip()
        if clean and clean.lower() not in supplier_map:
            supplier_map[clean.lower()] = clean

    return ItemSuggestionsOut(
        brands=sorted(brands, key=str.lower),
        suppliers=sorted(supplier_map.values(), key=str.lower),
    )
