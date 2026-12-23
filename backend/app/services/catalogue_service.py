"""Catalogue service for categories, locations, and inventory items."""

import re
import uuid
from decimal import Decimal

from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import ItemType, LocationType, PurchaseOrderStatus
from app.models.branch import Branch
from app.models.catalogue import Category, InventoryItem, Location
from app.models.inventory import InventoryBalance
from app.models.purchasing import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptLine,
)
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
from app.services.audit_service import record_audit
from app.services.branch_service import get_head_office


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "category"


def compute_stock_status(
    available: Decimal,
    threshold: Decimal,
    is_archived: bool,
    *,
    item_type: str | None = None,
) -> str:
    """Compute human-readable stock status label."""
    if is_archived:
        return "archived"
    if item_type == ItemType.SERVICE.value:
        return "service"
    if available <= Decimal("0"):
        return "out_of_stock"
    if threshold > Decimal("0") and available <= threshold:
        return "low_stock"
    return "in_stock"


def list_categories(db: Session, *, include_inactive: bool = False) -> list[Category]:
    stmt = select(Category).order_by(Category.name.asc())
    if not include_inactive:
        stmt = stmt.where(Category.is_active.is_(True))
    return list(db.scalars(stmt).all())


def create_category(
    db: Session, payload: CategoryCreateRequest, *, actor_id: uuid.UUID
) -> Category:
    slug = _slugify(payload.slug or payload.name)
    existing = db.scalar(select(Category).where(func.lower(Category.slug) == slug.lower()))
    if existing is not None:
        raise ConflictError(f"Category slug '{slug}' already exists")

    if payload.parent_id is not None and db.get(Category, payload.parent_id) is None:
        raise NotFoundError("Parent category not found")

    category = Category(
        name=payload.name.strip(),
        slug=slug,
        parent_id=payload.parent_id,
        is_active=True,
    )
    db.add(category)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="category.create",
        entity_type="category",
        entity_id=str(category.id),
        details={"name": category.name, "slug": category.slug},
    )
    db.commit()
    db.refresh(category)
    return category


def update_category(
    db: Session, category_id: uuid.UUID, payload: CategoryUpdateRequest, *, actor_id: uuid.UUID
) -> Category:
    category = db.get(Category, category_id)
    if category is None:
        raise NotFoundError("Category not found")

    if payload.name is not None:
        category.name = payload.name.strip()
    if payload.is_active is not None:
        category.is_active = payload.is_active

    record_audit(
        db,
        actor_id=actor_id,
        action="category.update",
        entity_type="category",
        entity_id=str(category.id),
        details={"name": category.name, "is_active": category.is_active},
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
    db: Session, payload: ItemCreateRequest, *, actor_id: uuid.UUID
) -> ItemOut:
    sku = payload.sku.strip()
    existing = db.scalar(
        select(InventoryItem).where(func.lower(InventoryItem.sku) == sku.lower())
    )
    if existing is not None:
        raise ConflictError(f"Item SKU '{sku}' already exists")

    category_name: str | None = None
    if payload.category_id is not None:
        category = db.get(Category, payload.category_id)
        if category is None:
            raise NotFoundError("Category not found")
        category_name = category.name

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

    item = InventoryItem(
        sku=sku,
        name=payload.name.strip(),
        item_type=payload.item_type.value,
        category_id=payload.category_id,
        inventory_account_id=payload.inventory_account_id,
        sales_account_id=payload.sales_account_id,
        cogs_account_id=payload.cogs_account_id,
        expense_account_id=payload.expense_account_id,
        description=payload.description,
        brand=payload.brand.strip() if payload.brand else None,
        supplier=payload.supplier.strip() if payload.supplier else None,
        part_number=payload.part_number.strip() if payload.part_number else None,
        unit_of_measure=payload.unit_of_measure.strip().lower(),
        min_stock_threshold=payload.min_stock_threshold,
        unit_cost=payload.unit_cost,
        selling_price=payload.selling_price,
        is_serialized=is_serialized,
        is_recurring=is_recurring,
        billing_period_months=billing_period_months,
        attributes=payload.attributes,
        notes=payload.notes,
        is_archived=False,
    )

    validated_bom_lines: list[tuple[InventoryItem, Decimal, str | None]] = []
    if payload.bom_lines:
        from app.services.inventory_service import validate_quantity_for_item

        if payload.item_type in {ItemType.COMPONENT, ItemType.SERVICE}:
            raise ValidationDomainError("Individual components and services cannot define a BOM")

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
        details={"sku": item.sku, "item_type": item.item_type},
    )
    db.commit()
    db.refresh(item)
    return _to_item_out(item, category_name=category_name)


def update_item(
    db: Session, item_id: uuid.UUID, payload: ItemUpdateRequest, *, actor_id: uuid.UUID
) -> ItemOut:
    item = db.scalar(
        select(InventoryItem)
        .options(joinedload(InventoryItem.category))
        .where(InventoryItem.id == item_id)
    )
    if item is None:
        raise NotFoundError("Inventory item not found")

    if payload.category_id is not None and db.get(Category, payload.category_id) is None:
        raise NotFoundError("Category not found")

    if payload.name is not None:
        item.name = payload.name.strip()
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
    if payload.brand is not None:
        item.brand = payload.brand.strip() or None
    if payload.supplier is not None:
        item.supplier = payload.supplier.strip() or None
    if payload.part_number is not None:
        item.part_number = payload.part_number.strip() or None
    if payload.unit_of_measure is not None:
        item.unit_of_measure = payload.unit_of_measure.strip().lower()
    if payload.min_stock_threshold is not None:
        item.min_stock_threshold = payload.min_stock_threshold
    if payload.unit_cost is not None:
        item.unit_cost = payload.unit_cost
    if "selling_price" in payload.model_fields_set:
        item.selling_price = payload.selling_price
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
    if payload.is_archived is not None:
        item.is_archived = payload.is_archived
    if payload.notes is not None:
        item.notes = payload.notes

    record_audit(
        db,
        actor_id=actor_id,
        action="item.update",
        entity_type="inventory_item",
        entity_id=str(item.id),
        details={"sku": item.sku, "is_archived": item.is_archived},
    )
    db.commit()
    db.refresh(item)
    category_name = item.category.name if item.category else None
    return _to_item_out(item, category_name=category_name)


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
    available = on_hand - reserved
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
    status = compute_stock_status(
        available,
        item.min_stock_threshold,
        item.is_archived,
        item_type=item.item_type,
    )

    cat_name = item.category.name if item.category else None
    return ItemWithStockOut(
        **_to_item_out(item, category_name=cat_name).model_dump(),
        total_on_hand=on_hand,
        total_reserved=reserved,
        total_available=available,
        total_on_order=on_order,
        total_quarantined=quarantined,
        total_stock_value=total_value,
        stock_status=status,
    )


def list_items_with_stock(
    db: Session,
    *,
    search: str | None = None,
    item_type: ItemType | None = None,
    category_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    stock_status: str | None = None,
    include_archived: bool = False,
    page: int = 1,
    page_size: int = 25,
    scope: BranchScope | None = None,
) -> tuple[list[ItemWithStockOut], int]:
    """Items with stock totals; with a scope, totals cover only the scope's branches and a
    ``location_id`` outside the scope is 404."""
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
    available_expr = on_hand_expr - reserved_expr

    filters: list[ColumnElement[bool]] = []
    if not include_archived:
        filters.append(InventoryItem.is_archived.is_(False))
    if item_type is not None:
        filters.append(InventoryItem.item_type == item_type.value)
    if category_id is not None:
        filters.append(InventoryItem.category_id == category_id)
    if search and search.strip():
        term = f"%{search.strip()}%"
        filters.append(
            or_(
                InventoryItem.sku.ilike(term),
                InventoryItem.name.ilike(term),
                InventoryItem.part_number.ilike(term),
                InventoryItem.brand.ilike(term),
                Category.name.ilike(term),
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
        filters.append(InventoryItem.item_type != ItemType.SERVICE.value)
        filters.append(available_expr > 0)
        filters.append(InventoryItem.min_stock_threshold > 0)
        filters.append(available_expr <= InventoryItem.min_stock_threshold)
    elif stock_status == "in_stock":
        filters.append(InventoryItem.item_type != ItemType.SERVICE.value)
        filters.append(available_expr > 0)
        filters.append(
            or_(
                InventoryItem.min_stock_threshold == 0,
                available_expr > InventoryItem.min_stock_threshold,
            )
        )

    base_stmt = (
        select(
            InventoryItem,
            Category.name.label("category_name"),
            on_hand_expr.label("total_on_hand"),
            reserved_expr.label("total_reserved"),
            available_expr.label("total_available"),
            on_order_expr.label("total_on_order"),
            quarantined_expr.label("total_quarantined"),
            stock_value_expr.label("total_stock_value"),
            case(
                (InventoryItem.is_archived.is_(True), "archived"),
                (InventoryItem.item_type == ItemType.SERVICE.value, "service"),
                (available_expr <= 0, "out_of_stock"),
                (
                    (InventoryItem.min_stock_threshold > 0)
                    & (available_expr <= InventoryItem.min_stock_threshold),
                    "low_stock",
                ),
                else_="in_stock",
            ).label("stock_status"),
        )
        .outerjoin(Category, InventoryItem.category_id == Category.id)
        .outerjoin(bal_cte, InventoryItem.id == bal_cte.c.item_id)
        .outerjoin(po_cte, InventoryItem.id == po_cte.c.item_id)
    )
    if filters:
        base_stmt = base_stmt.where(*filters)

    count_stmt = (
        select(func.count())
        .select_from(InventoryItem)
        .outerjoin(Category, InventoryItem.category_id == Category.id)
        .outerjoin(bal_cte, InventoryItem.id == bal_cte.c.item_id)
        .outerjoin(po_cte, InventoryItem.id == po_cte.c.item_id)
    )
    if filters:
        count_stmt = count_stmt.where(*filters)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(
        base_stmt.order_by(InventoryItem.name.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    results = [
        ItemWithStockOut(
            **_to_item_out(row[0], category_name=row[1]).model_dump(),
            total_on_hand=Decimal(row[2]),
            total_reserved=Decimal(row[3]),
            total_available=Decimal(row[4]),
            total_on_order=Decimal(row[5]),
            total_quarantined=Decimal(row[6]),
            total_stock_value=Decimal(row[7]).quantize(Decimal("0.0001")),
            stock_status=str(row[8]),
        )
        for row in rows
    ]
    return results, total


def _to_item_out(item: InventoryItem, *, category_name: str | None) -> ItemOut:
    return ItemOut(
        id=item.id,
        sku=item.sku,
        name=item.name,
        item_type=ItemType(item.item_type),
        category_id=item.category_id,
        category_name=category_name,
        inventory_account_id=item.inventory_account_id,
        sales_account_id=item.sales_account_id,
        cogs_account_id=item.cogs_account_id,
        expense_account_id=item.expense_account_id,
        description=item.description,
        brand=item.brand,
        supplier=item.supplier,
        part_number=item.part_number,
        unit_of_measure=item.unit_of_measure,
        min_stock_threshold=item.min_stock_threshold,
        unit_cost=item.unit_cost,
        selling_price=item.selling_price,
        is_serialized=item.is_serialized,
        is_recurring=item.is_recurring,
        billing_period_months=item.billing_period_months,
        attributes=item.attributes,
        is_archived=item.is_archived,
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
        db.scalar(select(Location.id).where(Location.parent_id == location_id).limit(1))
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


def delete_item(
    db: Session, item_id: uuid.UUID, *, actor_id: uuid.UUID, force: bool = False
) -> None:
    """Hard-delete an unreferenced item, or (when force=True) purge non-active history."""
    from app.models.accounting import JournalLine
    from app.models.barcode import Barcode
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

    item = db.get(InventoryItem, item_id)
    if item is None:
        raise NotFoundError("Inventory item not found")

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
            select(JournalLine.id).where(JournalLine.item_id == item_id).limit(1)
        ):
            reasons.append("accounting journal entries")

        if reasons:
            raise ConflictError(
                f"Cannot delete '{item.sku}' because it is referenced by {', '.join(reasons)}. "
                "Archive or force-delete instead."
            )

        sku = item.sku
        db.execute(delete(InventoryBalance).where(InventoryBalance.item_id == item_id))
        db.delete(item)
        record_audit(
            db,
            actor_id=actor_id,
            action="item.delete",
            entity_type="inventory_item",
            entity_id=str(item_id),
            details={"sku": sku},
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

    bc_conds = [Barcode.item_id == item_id]
    if serial_ids:
        bc_conds.append(Barcode.serial_unit_id.in_(serial_ids))
    db.execute(delete(Barcode).where(or_(*bc_conds)))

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

    db.execute(
        update(StockMovement)
        .where(StockMovement.item_id == item_id)
        .values(reversed_movement_id=None)
    )
    db.execute(delete(StockMovement).where(StockMovement.item_id == item_id))
    db.execute(delete(InventoryBalance).where(InventoryBalance.item_id == item_id))

    sku = item.sku
    db.delete(item)
    record_audit(
        db,
        actor_id=actor_id,
        action="item.force_delete",
        entity_type="inventory_item",
        entity_id=str(item_id),
        details={"sku": sku},
    )
    db.commit()


def get_item_suggestions(db: Session) -> ItemSuggestionsOut:
    """Return distinct non-empty brands and suppliers across items and active vendors."""
    from app.models.shipment import Recipient

    brand_rows = db.scalars(
        select(InventoryItem.brand).where(InventoryItem.brand.is_not(None)).distinct()
    ).all()
    supplier_rows = db.scalars(
        select(InventoryItem.supplier).where(InventoryItem.supplier.is_not(None)).distinct()
    ).all()
    vendor_rows = db.execute(
        select(Recipient.company_name, Recipient.name).where(
            Recipient.recipient_type == "vendor",
            Recipient.is_archived.is_(False),
        )
    ).all()

    brand_map: dict[str, str] = {}
    for b in brand_rows:
        clean = (b or "").strip()
        if clean and clean.lower() not in brand_map:
            brand_map[clean.lower()] = clean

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
        brands=sorted(brand_map.values(), key=str.lower),
        suppliers=sorted(supplier_map.values(), key=str.lower),
    )
