"""Reorder levels per branch: the only place that decides what is low and what to order.

``branch_levels`` gives one row per item and branch that carries it: the branch has a settings
row or a stock balance of the item, or is the head office. Otherwise a new branch would report the
whole catalogue as low. The item list, item detail, dashboard, low-stock report and purchase
suggestions all read it, so they cannot disagree.

Low = level > 0 and available <= level (zero and negative stock included). Expired goods cannot be
sold, so they are not available. The level of a branch
is its own ``reorder_level``, else the item's ``min_stock_threshold``.
"""

import uuid
from collections.abc import Collection
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from sqlalchemy import ColumnElement, Select, Subquery, and_, case, func, or_, select, text, true
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationDomainError
from app.core.sql import in_array
from app.domain.branch_scope import BranchScope
from app.domain.enums import ItemStatus, ItemType, PurchaseOrderStatus
from app.models.batch import BatchBalance
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, ItemUnit, Location
from app.models.inventory import InventoryBalance
from app.models.purchasing import PurchaseOrder, PurchaseOrderItem
from app.models.stock_rules import ItemBranchSetting
from app.schemas.purchasing import ReorderSuggestionOut
from app.schemas.reorder import (
    LowStockRowOut,
    LowStockSummaryOut,
    ReorderSettingOut,
    ReorderSettingRow,
)
from app.services.audit_service import record_audit
from app.services.expired_stock import expired_stmt
from app.services.inventory_service import quantize_cost
from app.services.unit_service import hold_items, units_of_items

ZERO = Decimal("0")
OPEN_PO = (PurchaseOrderStatus.ORDERED.value, PurchaseOrderStatus.PARTIALLY_RECEIVED.value)
DRAFT_PO = (PurchaseOrderStatus.DRAFT.value,)


def _branch_stock(
    location_id: uuid.UUID | None, item_ids: Collection[uuid.UUID] | None
) -> Subquery:
    expired = expired_stmt(
        BatchBalance.item_id, BatchBalance.location_id, location_id=location_id, item_ids=item_ids
    ).subquery("expired")
    stmt = (
        select(
            InventoryBalance.item_id,
            Location.branch_id,
            func.sum(InventoryBalance.quantity_on_hand).label("on_hand"),
            func.sum(
                InventoryBalance.quantity_on_hand
                - InventoryBalance.quantity_reserved
                - func.coalesce(expired.c.quantity, 0)
            ).label("available"),
            func.sum(InventoryBalance.quantity_in_transit).label("in_transit"),
        )
        .join(Location, Location.id == InventoryBalance.location_id)
        .outerjoin(
            expired,
            and_(
                expired.c.item_id == InventoryBalance.item_id,
                expired.c.location_id == InventoryBalance.location_id,
            ),
        )
        .group_by(InventoryBalance.item_id, Location.branch_id)
    )
    if location_id is not None:
        stmt = stmt.where(InventoryBalance.location_id == location_id)
    if item_ids is not None:
        stmt = stmt.where(InventoryBalance.item_id.in_(item_ids))
    return stmt.subquery("branch_stock")


def _ordered(statuses: tuple[str, ...], name: str) -> Subquery:
    open_quantity = PurchaseOrderItem.quantity_ordered - PurchaseOrderItem.quantity_received
    return (
        select(
            PurchaseOrderItem.item_id,
            PurchaseOrder.branch_id,
            func.sum(open_quantity).label("quantity"),
        )
        .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.purchase_order_id)
        .where(PurchaseOrder.status.in_(statuses), open_quantity > 0)
        .group_by(PurchaseOrderItem.item_id, PurchaseOrder.branch_id)
        .subquery(name)
    )


def branch_levels(
    scope: BranchScope | None,
    *,
    location_id: uuid.UUID | None = None,
    item_ids: Collection[uuid.UUID] | None = None,
    carried_only: bool = True,
) -> Subquery:
    """One row per item and branch of the scope, with the level that counts there.

    With ``location_id``, only that location's stock is compared with its branch's level.
    ``item_ids``: only these items; much faster for the items of one page.
    ``carried_only=False`` also gives the branches that do not carry the item (level 0).
    """
    stock = _branch_stock(location_id, item_ids)
    is_carried = or_(
        Branch.is_head_office, ItemBranchSetting.id.is_not(None), stock.c.item_id.is_not(None)
    )
    stmt = (
        select(
            InventoryItem.id.label("item_id"),
            Branch.id.label("branch_id"),
            ItemBranchSetting.reorder_level,
            ItemBranchSetting.reorder_qty,
            ItemBranchSetting.max_level,
            ItemBranchSetting.updated_at.label("setting_updated_at"),
            is_carried.label("is_carried"),
            case(
                (is_carried, func.coalesce(
                    ItemBranchSetting.reorder_level, InventoryItem.min_stock_threshold
                )),
                else_=0,
            ).label("level"),
            func.coalesce(stock.c.on_hand, 0).label("on_hand"),
            func.coalesce(stock.c.available, 0).label("available"),
            func.coalesce(stock.c.in_transit, 0).label("in_transit"),
        )
        .select_from(InventoryItem)
        .join(Branch, true())
        .outerjoin(
            ItemBranchSetting,
            and_(
                ItemBranchSetting.item_id == InventoryItem.id,
                ItemBranchSetting.branch_id == Branch.id,
            ),
        )
        .outerjoin(
            stock, and_(stock.c.item_id == InventoryItem.id, stock.c.branch_id == Branch.id)
        )
        .where(
            Branch.is_active.is_(True),
            InventoryItem.item_type != ItemType.SERVICE.value,
            InventoryItem.is_archived.is_(False),
        )
    )
    if carried_only:
        stmt = stmt.where(is_carried)
    if item_ids is not None:
        stmt = stmt.where(InventoryItem.id.in_(item_ids))
    if location_id is not None:
        stmt = stmt.where(
            Branch.id == select(Location.branch_id).where(Location.id == location_id)
            .scalar_subquery()
        )
    if scope is not None:
        stmt = scope.filter(stmt, Branch.id)
    return stmt.subquery("branch_levels")


def is_low(levels: Subquery) -> ColumnElement[bool]:
    return and_(levels.c.level > 0, levels.c.available <= levels.c.level)


def low_branches_per_item(
    scope: BranchScope | None,
    *,
    location_id: uuid.UUID | None = None,
    item_ids: Collection[uuid.UUID] | None = None,
) -> Subquery:
    """item_id, number of low branches, and the level when only one branch is looked at."""
    levels = branch_levels(scope, location_id=location_id, item_ids=item_ids)
    return (
        select(
            levels.c.item_id,
            func.count().filter(is_low(levels)).label("low_branches"),
            func.max(levels.c.level).label("level"),
        )
        .group_by(levels.c.item_id)
        .subquery("low_branches")
    )


def low_item_ids(
    scope: BranchScope | None, *, location_id: uuid.UUID | None = None
) -> Select[tuple[uuid.UUID]]:
    """Items that are low in at least one branch of the scope, for a filter."""
    levels = branch_levels(scope, location_id=location_id)
    return select(levels.c.item_id).where(is_low(levels))


def list_low_stock(
    db: Session, *, scope: BranchScope, page: int = 1, page_size: int | None = 25
) -> tuple[list[LowStockRowOut], int]:
    """Item and branch pairs at or below their level, the emptiest first."""
    levels = branch_levels(scope)
    ordered = _ordered(OPEN_PO, "on_order")
    total = int(
        db.scalar(select(func.count()).select_from(levels).where(is_low(levels))) or 0
    )
    stmt = (
        select(
            levels,
            InventoryItem.sku,
            InventoryItem.name,
            InventoryItem.unit_of_measure,
            InventoryItem.image_id,
            Branch.code,
            Branch.name.label("branch_name"),
            func.coalesce(ordered.c.quantity, 0).label("on_order"),
        )
        .join(InventoryItem, InventoryItem.id == levels.c.item_id)
        .join(Branch, Branch.id == levels.c.branch_id)
        .outerjoin(
            ordered,
            and_(
                ordered.c.item_id == levels.c.item_id,
                ordered.c.branch_id == levels.c.branch_id,
            ),
        )
        .where(is_low(levels))
        .order_by(
            levels.c.available / levels.c.level, InventoryItem.name, Branch.code, InventoryItem.id
        )
    )
    if page_size is not None:
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    rows = [
        LowStockRowOut(
            item_id=r.item_id,
            sku=r.sku,
            name=r.name,
            unit_of_measure=r.unit_of_measure,
            thumb_url=(
                f"/api/items/{r.item_id}/image?v={r.image_id}&size=thumb" if r.image_id else None
            ),
            branch_id=r.branch_id,
            branch_code=r.code,
            branch_name=r.branch_name,
            on_hand=r.on_hand,
            available=r.available,
            reorder_level=r.level,
            on_order=r.on_order,
            in_transit=r.in_transit,
            status=(
                "below_zero"
                if r.on_hand < 0
                else "out_of_stock"
                if r.available <= 0
                else "low_stock"
            ),
        )
        for r in db.execute(stmt)
    ]
    return rows, total


def low_stock_summary(db: Session, *, scope: BranchScope) -> LowStockSummaryOut:
    levels = branch_levels(scope)
    items, rows, out = db.execute(
        select(
            func.count(func.distinct(levels.c.item_id)),
            func.count(),
            func.count().filter(levels.c.available <= 0),
        ).where(is_low(levels))
    ).one()
    negative = db.scalar(
        scope.filter(
            select(func.count(func.distinct(InventoryBalance.item_id)))
            .join(Location, Location.id == InventoryBalance.location_id)
            .where(InventoryBalance.quantity_on_hand < 0),
            Location.branch_id,
        )
    )
    return LowStockSummaryOut(items=items, rows=rows, out_of_stock=out, negative=negative or 0)


# --------------------------------------------------------------------------- suggestions


def _steps(value: Decimal, step: Decimal, rounding: str) -> Decimal:
    return (value / step).to_integral_value(rounding=rounding)


def suggest_quantity(
    *,
    projected: Decimal,
    level: Decimal,
    reorder_qty: Decimal | None,
    max_level: Decimal | None,
    whole_units: bool,
    pack: Decimal | None,
) -> tuple[Decimal, Decimal | None, bool]:
    """Base quantity to order, number of packs, and whether stock would pass the maximum.

    ``projected`` (stock plus what is already coming) is at or below ``level``. The quantity is
    rounded up, to whole packs when the item is bought in packs; it is only rounded down when it
    would pass the maximum and one pack or more still brings stock above the level.
    """
    if max_level is not None and max_level <= level:
        max_level = None  # the company default was raised above it later
    if reorder_qty is not None:
        quantity = reorder_qty * (_steps(level - projected, reorder_qty, ROUND_FLOOR) + 1)
    elif max_level is not None:
        quantity = max_level - projected
    else:
        quantity = 2 * level - projected
    packs: Decimal | None = None
    if pack is not None:
        packs = _steps(quantity, pack, ROUND_CEILING)
        if max_level is not None and projected + packs * pack > max_level:
            fewer = _steps(quantity, pack, ROUND_FLOOR)
            if fewer >= 1 and projected + fewer * pack > level:
                packs = fewer
        quantity = packs * pack
    if whole_units:
        quantity = quantity.to_integral_value(rounding=ROUND_CEILING)
    quantity = quantity.quantize(Decimal("0.0001"), rounding=ROUND_CEILING)
    return quantity, packs, max_level is not None and projected + quantity > max_level


def get_suggestions(db: Session, *, scope: BranchScope) -> list[ReorderSuggestionOut]:
    """What to order, per item and branch: stock, open orders and incoming transfers together
    are at or below the level. Draft orders are shown but not counted."""
    levels = branch_levels(scope)
    ordered, drafted = _ordered(OPEN_PO, "on_order"), _ordered(DRAFT_PO, "in_draft")
    on_order = func.coalesce(ordered.c.quantity, 0)
    projected = levels.c.available + on_order + levels.c.in_transit

    def same_pair(other: Subquery) -> ColumnElement[bool]:
        return and_(
            other.c.item_id == levels.c.item_id, other.c.branch_id == levels.c.branch_id
        )

    rows = db.execute(
        select(
            levels,
            InventoryItem,
            Branch.code.label("branch_code"),
            Branch.name.label("branch_name"),
            on_order.label("on_order"),
            func.coalesce(drafted.c.quantity, 0).label("in_draft"),
            projected.label("projected"),
        )
        .join(InventoryItem, InventoryItem.id == levels.c.item_id)
        .join(Branch, Branch.id == levels.c.branch_id)
        .outerjoin(ordered, same_pair(ordered))
        .outerjoin(drafted, same_pair(drafted))
        .where(
            levels.c.level > 0,
            projected <= levels.c.level,
            InventoryItem.status == ItemStatus.ACTIVE.value,
        )
        .order_by(InventoryItem.name, InventoryItem.id, Branch.code)
    ).all()

    packs_by_item: dict[uuid.UUID, ItemUnit] = {
        unit.item_id: unit
        for unit in units_of_items(db, sorted({r.item_id for r in rows}, key=str))
        if unit.is_purchase_default and unit.is_active
    }
    out: list[ReorderSuggestionOut] = []
    for r in rows:
        item: InventoryItem = r.InventoryItem
        unit = packs_by_item.get(item.id)
        quantity, packs, over_max = suggest_quantity(
            projected=Decimal(r.projected),
            level=Decimal(r.level),
            reorder_qty=r.reorder_qty,
            max_level=r.max_level,
            whole_units=item.whole_units_only or item.is_serialized,
            pack=unit.factor_to_base if unit is not None else None,
        )
        out.append(
            ReorderSuggestionOut(
                item_id=item.id,
                sku=item.sku,
                name=item.name,
                item_type=item.item_type,
                supplier=item.supplier,
                unit_of_measure=item.unit_of_measure,
                branch_id=r.branch_id,
                branch_code=r.branch_code,
                branch_name=r.branch_name,
                available_loose=r.available,
                on_order=r.on_order,
                in_transit=r.in_transit,
                in_draft=r.in_draft,
                projected=r.projected,
                min_stock_threshold=item.min_stock_threshold,
                reorder_level=r.level,
                max_level=r.max_level,
                suggested_order_qty=quantity,
                unit_code=unit.unit_code if unit is not None else None,
                unit_factor=unit.factor_to_base if unit is not None else None,
                packs=packs,
                over_max=over_max,
                unit_cost=item.unit_cost,
                estimated_cost=quantize_cost(quantity * item.unit_cost),
            )
        )
    return out


# ------------------------------------------------------------------------------ settings


def list_reorder_settings(
    db: Session,
    *,
    scope: BranchScope,
    item_id: uuid.UUID | None = None,
    search: str | None = None,
    only_own: bool = False,
    page: int = 1,
    page_size: int = 25,
) -> tuple[list[ReorderSettingOut], int]:
    """Every stock item in the active branch, or one item in every branch of the scope."""
    if item_id is None:
        scope.require_write_branch()
    elif db.scalar(select(InventoryItem.id).where(InventoryItem.id == item_id)) is None:
        raise NotFoundError("Inventory item not found")
    levels = branch_levels(
        scope, item_ids=None if item_id is None else [item_id], carried_only=False
    )
    filters: list[ColumnElement[bool]] = []
    if only_own:
        filters.append(levels.c.setting_updated_at.is_not(None))
    term = (search or "").replace("\x00", "").strip()
    if term:
        filters.append(
            or_(
                *(
                    column.icontains(term, autoescape=True)
                    for column in (
                        InventoryItem.sku,
                        InventoryItem.name,
                        InventoryItem.name_bn,
                        InventoryItem.supplier,
                    )
                )
            )
        )
    source = levels.join(InventoryItem, InventoryItem.id == levels.c.item_id)
    total = int(
        db.scalar(select(func.count()).select_from(source).where(true(), *filters)) or 0
    )
    rows = db.execute(
        select(
            levels,
            InventoryItem.sku,
            InventoryItem.name,
            InventoryItem.unit_of_measure,
            InventoryItem.whole_units_only,
            InventoryItem.min_stock_threshold,
            Branch.code,
            Branch.name.label("branch_name"),
        )
        .select_from(source)
        .join(Branch, Branch.id == levels.c.branch_id)
        .where(true(), *filters)
        .order_by(
            InventoryItem.name, InventoryItem.id, Branch.is_head_office.desc(), Branch.code
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return [
        ReorderSettingOut(
            item_id=r.item_id,
            sku=r.sku,
            name=r.name,
            unit_of_measure=r.unit_of_measure,
            whole_units_only=r.whole_units_only,
            branch_id=r.branch_id,
            branch_code=r.code,
            branch_name=r.branch_name,
            reorder_level=r.reorder_level,
            reorder_qty=r.reorder_qty,
            max_level=r.max_level,
            default_level=r.min_stock_threshold,
            effective_level=r.level,
            is_carried=r.is_carried,
            available=r.available,
            updated_at=r.setting_updated_at,
        )
        for r in rows
    ], total


def _values(setting: ItemBranchSetting | ReorderSettingRow | None) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for field in ("reorder_level", "reorder_qty", "max_level"):
        value: Decimal | None = getattr(setting, field) if setting is not None else None
        out[field] = None if value is None else format(value.normalize(), "f")
    return out


def check_row(item: InventoryItem | None, row: ReorderSettingRow) -> InventoryItem:
    if item is None:
        raise NotFoundError("Inventory item not found")
    if item.item_type == ItemType.SERVICE.value:
        raise ValidationDomainError(f"'{item.sku}' is a service and has no stock to reorder")
    if item.is_archived:
        raise ValidationDomainError(f"'{item.sku}' is archived")
    values = (row.reorder_level, row.reorder_qty, row.max_level)
    if item.whole_units_only and any(v is not None and v % 1 != 0 for v in values):
        raise ValidationDomainError(
            f"'{item.sku}' only takes whole {item.unit_of_measure}; use whole numbers"
        )
    level = row.reorder_level if row.reorder_level is not None else item.min_stock_threshold
    if row.max_level is not None and row.max_level <= level:
        raise ValidationDomainError(
            f"The maximum of '{item.sku}' must be above its reorder level "
            f"({format(level.normalize(), 'f')})"
        )
    return item


def save_branch_settings(
    db: Session, rows: list[ReorderSettingRow], *, actor_id: uuid.UUID, scope: BranchScope
) -> int:
    """Replace the settings of these items in the active branch, all or nothing. Returns the
    number of items that changed."""
    changed = change_branch_settings(
        db, rows, branch_id=scope.require_write_branch(), actor_id=actor_id
    )
    db.commit()
    return changed


def change_branch_settings(
    db: Session, rows: list[ReorderSettingRow], *, branch_id: uuid.UUID, actor_id: uuid.UUID
) -> int:
    """``save_branch_settings`` for one branch, without the commit."""
    # One save per branch at a time: the audit log then has the real values before each save.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"item_branch_settings:{branch_id}"},
    )
    ids = {row.item_id for row in rows}
    hold_items(db, ids)
    active = db.scalar(
        select(Branch.is_active).where(Branch.id == branch_id).with_for_update(read=True)
    )
    if not active:
        raise ValidationDomainError("This branch is switched off")
    fresh: dict[str, Any] = {"populate_existing": True}
    items = {
        i.id: i
        for i in db.scalars(
            select(InventoryItem).where(in_array(InventoryItem.id, ids)).execution_options(**fresh)
        )
    }
    saved = {
        s.item_id: s
        for s in db.scalars(
            select(ItemBranchSetting)
            .where(
                ItemBranchSetting.branch_id == branch_id,
                in_array(ItemBranchSetting.item_id, ids),
            )
            .execution_options(**fresh)
        )
    }
    changed = 0
    for row in sorted(rows, key=lambda r: str(r.item_id)):
        item = check_row(items.get(row.item_id), row)
        setting = saved.get(item.id)
        before, after = _values(setting), _values(row)
        if before == after:
            continue
        changed += 1
        if not any(after.values()):
            if setting is not None:
                db.delete(setting)
        else:
            if setting is None:
                setting = ItemBranchSetting(
                    item_id=item.id, branch_id=branch_id, created_by=actor_id
                )
                db.add(setting)
            setting.reorder_level = row.reorder_level
            setting.reorder_qty = row.reorder_qty
            setting.max_level = row.max_level
            setting.updated_by = actor_id
        record_audit(
            db,
            actor_id=actor_id,
            action="item.reorder_settings",
            entity_type="inventory_item",
            entity_id=str(item.id),
            details={
                "sku": item.sku, "branch_id": str(branch_id), "before": before, "after": after,
            },
        )
    return changed
