"""Core inventory, composition, manufacturing, where-used, and serial reports."""

import csv
import io
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.domain.branch_scope import BranchScope
from app.models.auth import User
from app.models.bom import BomHeader, BomLine, FactoryModuleComposition
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance
from app.models.manufacturing import AssemblyBatch, AssemblyConsumption, SerialGenealogy, SerialUnit
from app.services.bom_service import get_component_accounting_summary
from app.services.branch_service import default_branch_id
from app.services.catalogue_service import list_items_with_stock

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: Any) -> str:
    """Neutralise spreadsheet formula injection while keeping plain numbers intact."""
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_PREFIXES):
        try:
            float(text)
        except ValueError:
            return "'" + text
    return text


def dict_rows_to_csv(rows: list[dict[str, Any]], fieldnames: list[str] | None = None) -> str:
    """Serialize report rows safely to RFC-4180 CSV string."""
    buf = io.StringIO()
    if not rows:
        if fieldnames:
            writer = csv.DictWriter(buf, fieldnames=fieldnames)
            writer.writeheader()
        return buf.getvalue()

    keys = fieldnames or list(rows[0].keys())
    writer = csv.DictWriter(buf, fieldnames=keys, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _csv_safe(row.get(k)) for k in keys})
    return buf.getvalue()


def report_loose_stock(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """Item stock totals of the scope's branches (location branch)."""
    items, _total = list_items_with_stock(db, page=1, page_size=5000, scope=scope)
    return [
        {
            "item_id": str(i.id),
            "sku": i.sku,
            "name": i.name,
            "item_type": i.item_type,
            "category": i.category_name or "",
            "unit_of_measure": i.unit_of_measure,
            "on_hand": str(i.total_on_hand),
            "reserved": str(i.total_reserved),
            "available_loose": str(i.total_available),
            "quarantined": str(i.total_quarantined),
            "min_threshold": str(i.min_stock_threshold),
            "stock_status": i.stock_status,
        }
        for i in items
    ]


def report_low_stock(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    all_rows = report_loose_stock(db, scope=scope)
    return [r for r in all_rows if r["stock_status"] in {"low_stock", "out_of_stock"}]


def report_total_accounted(db: Session) -> list[dict[str, Any]]:
    summary = get_component_accounting_summary(db)
    return [
        {
            "item_id": str(s.item_id),
            "sku": s.sku,
            "name": s.name,
            "unit_of_measure": s.unit_of_measure,
            "loose_on_hand": str(s.loose_on_hand),
            "loose_available": str(s.loose_available),
            "embedded_in_custom_modules": str(s.embedded_in_custom_modules),
            "embedded_in_finished_devices": str(s.embedded_in_finished_devices),
            "informational_in_factory_modules": str(s.informational_in_factory_modules),
            "total_accounted": str(s.total_accounted),
        }
        for s in summary
    ]


def report_embedded_grouped(db: Session) -> list[dict[str, Any]]:
    summary = get_component_accounting_summary(db)
    rows: list[dict[str, Any]] = []
    for comp in summary:
        for src in comp.sources:
            rows.append(
                {
                    "container_type": src.container_type,
                    "container_sku": src.container_sku,
                    "container_name": src.container_name,
                    "container_on_hand_qty": str(src.container_on_hand_qty),
                    "component_sku": comp.sku,
                    "component_name": comp.name,
                    "embedded_qty": str(src.embedded_component_qty),
                    "is_informational": src.is_informational,
                }
            )
    return rows


def report_manufacturing_history(db: Session) -> list[dict[str, Any]]:
    batches = db.scalars(
        select(AssemblyBatch)
        .options(
            joinedload(AssemblyBatch.output_item),
            joinedload(AssemblyBatch.location),
            joinedload(AssemblyBatch.consumptions).joinedload(AssemblyConsumption.consumed_item),
        )
        .order_by(AssemblyBatch.created_at.desc())
    ).unique().all()
    users = {u.id: u.username for u in db.scalars(select(User)).all()}

    rows: list[dict[str, Any]] = []
    for b in batches:
        consumed_summary = ", ".join(
            f"{c.quantity_consumed}x {c.consumed_item.sku}" for c in b.consumptions
        )
        rows.append(
            {
                "batch_code": b.batch_code,
                "batch_type": b.batch_type,
                "output_sku": b.output_item.sku,
                "output_name": b.output_item.name,
                "output_quantity": str(b.output_quantity),
                "location_code": b.location.code,
                "status": b.status,
                "consumed_summary": consumed_summary,
                "performed_by": users.get(b.performed_by, "unknown"),
                "created_at": b.created_at.isoformat(),
            }
        )
    return rows


def report_where_used(db: Session, *, item_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    bom_stmt = (
        select(BomLine, BomHeader, InventoryItem)
        .join(BomHeader, BomLine.bom_id == BomHeader.id)
        .join(InventoryItem, BomHeader.output_item_id == InventoryItem.id)
        .where(BomHeader.is_active.is_(True))
    )
    if item_id is not None:
        bom_stmt = bom_stmt.where(BomLine.child_item_id == item_id)

    child_items = {i.id: i for i in db.scalars(select(InventoryItem)).all()}

    for line, hdr, out_item in db.execute(bom_stmt).all():
        child = child_items.get(line.child_item_id)
        rows.append(
            {
                "usage_source": "active_bom",
                "component_sku": child.sku if child else "",
                "component_name": child.name if child else "",
                "used_in_sku": out_item.sku,
                "used_in_name": out_item.name,
                "used_in_type": out_item.item_type,
                "reference": f"BOM v{hdr.version}",
                "quantity": str(line.quantity_per_unit),
                "is_informational": False,
            }
        )

    fc_stmt = select(FactoryModuleComposition).options(
        joinedload(FactoryModuleComposition.factory_module_item),
        joinedload(FactoryModuleComposition.component_item),
    )
    if item_id is not None:
        fc_stmt = fc_stmt.where(FactoryModuleComposition.component_item_id == item_id)
    for fc in db.scalars(fc_stmt).all():
        rows.append(
            {
                "usage_source": "factory_composition",
                "component_sku": fc.component_item.sku,
                "component_name": fc.component_item.name,
                "used_in_sku": fc.factory_module_item.sku,
                "used_in_name": fc.factory_module_item.name,
                "used_in_type": fc.factory_module_item.item_type,
                "reference": "Informational",
                "quantity": str(fc.quantity_per_module),
                "is_informational": True,
            }
        )

    cons_stmt = (
        select(AssemblyConsumption, AssemblyBatch, InventoryItem)
        .join(AssemblyBatch, AssemblyConsumption.batch_id == AssemblyBatch.id)
        .join(InventoryItem, AssemblyBatch.output_item_id == InventoryItem.id)
        .where(AssemblyBatch.status == "completed")
    )
    if item_id is not None:
        cons_stmt = cons_stmt.where(AssemblyConsumption.consumed_item_id == item_id)

    agg_batches: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = {}
    batch_meta: dict[tuple[uuid.UUID, uuid.UUID], tuple[AssemblyBatch, InventoryItem]] = {}
    for cons, batch, out_item in db.execute(cons_stmt).all():
        key = (cons.consumed_item_id, batch.id)
        agg_batches[key] = agg_batches.get(key, Decimal("0")) + cons.quantity_consumed
        batch_meta[key] = (batch, out_item)

    for (cid, bid), total_qty in agg_batches.items():
        batch, out_item = batch_meta[(cid, bid)]
        child = child_items.get(cid)
        rows.append(
            {
                "usage_source": "manufactured_batch",
                "component_sku": child.sku if child else "",
                "component_name": child.name if child else "",
                "used_in_sku": out_item.sku,
                "used_in_name": out_item.name,
                "used_in_type": out_item.item_type,
                "reference": batch.batch_code,
                "quantity": str(total_qty),
                "is_informational": False,
            }
        )

    return rows


def report_serial_traceability(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """Serials whose current location is in the scope's branches; serials without a location
    (consumed / shipped by the head-office-only hidden modules) while the head office is in
    scope."""
    from app.services.manufacturing_service import (
        _build_genealogy_lookup,
        _resolve_root_ancestor,
    )

    serials = db.scalars(
        select(SerialUnit)
        .options(
            joinedload(SerialUnit.item),
            joinedload(SerialUnit.batch),
            joinedload(SerialUnit.current_location),
        )
        .order_by(SerialUnit.created_at.desc())
    ).all()
    head_office_visible = scope.is_visible(default_branch_id(db))
    serials = [
        su
        for su in serials
        if (su.current_location is None and head_office_visible)
        or (su.current_location is not None and scope.is_visible(su.current_location.branch_id))
    ]

    parent_by_child, _child_counts = _build_genealogy_lookup(db)
    children_by_parent: dict[uuid.UUID, list[str]] = {}
    for link in db.execute(
        select(SerialGenealogy.parent_serial_id, SerialUnit.serial_number).join(
            SerialUnit, SerialGenealogy.child_serial_id == SerialUnit.id
        )
    ).all():
        children_by_parent.setdefault(link[0], []).append(link[1])

    rows: list[dict[str, Any]] = []
    for su in serials:
        imm = parent_by_child.get(su.id)
        root_info, _chain = _resolve_root_ancestor(su.id, parent_by_child)
        attached_children = sorted(children_by_parent.get(su.id, []))
        rows.append(
            {
                "serial_number": su.serial_number,
                "item_sku": su.item.sku,
                "item_name": su.item.name,
                "item_type": su.item.item_type,
                "status": su.status,
                "batch_code": su.batch.batch_code if su.batch else "",
                "location_code": su.current_location.code if su.current_location else "",
                "parent_serial": imm[1] if imm else "",
                "parent_item_sku": imm[2] if imm else "",
                "root_machine_serial": root_info[0] if root_info else "",
                "root_machine_sku": root_info[1] if root_info else "",
                "attached_child_serials": ", ".join(attached_children),
                "created_at": su.created_at.isoformat(),
            }
        )
    return rows


def report_inventory_valuation(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """QuickBooks-style asset valuation report across all active items (scope's stock)."""
    items, _total = list_items_with_stock(db, page=1, page_size=5000, scope=scope)
    rows: list[dict[str, Any]] = []
    for i in items:
        retail_val = (
            (i.total_on_hand * i.selling_price).quantize(Decimal("0.0001"))
            if i.selling_price is not None
            else None
        )
        rows.append(
            {
                "item_id": str(i.id),
                "sku": i.sku,
                "name": i.name,
                "item_type": i.item_type,
                "category": i.category_name or "",
                "unit_of_measure": i.unit_of_measure,
                "loose_on_hand": str(i.total_on_hand),
                "unit_cost": str(i.unit_cost),
                "loose_stock_value": str(i.total_stock_value),
                "selling_price": str(i.selling_price) if i.selling_price is not None else "",
                "potential_retail_value": str(retail_val) if retail_val is not None else "",
            }
        )
    rows.sort(key=lambda r: Decimal(r["loose_stock_value"]), reverse=True)
    return rows


def report_embedded_valuation(db: Session) -> list[dict[str, Any]]:
    """Valuation of loose vs. embedded component stock in custom modules & machines."""
    summary = get_component_accounting_summary(db)
    cost_by_id = {
        i.id: i.unit_cost for i in db.scalars(select(InventoryItem)).all()
    }
    rows: list[dict[str, Any]] = []
    for s in summary:
        unit_cost = cost_by_id.get(s.item_id, Decimal("0"))
        embedded_physical = s.embedded_in_custom_modules + s.embedded_in_finished_devices
        loose_val = (s.loose_on_hand * unit_cost).quantize(Decimal("0.0001"))
        emb_val = (embedded_physical * unit_cost).quantize(Decimal("0.0001"))
        total_val = (loose_val + emb_val).quantize(Decimal("0.0001"))
        rows.append(
            {
                "sku": s.sku,
                "name": s.name,
                "unit_of_measure": s.unit_of_measure,
                "unit_cost": str(unit_cost),
                "loose_on_hand": str(s.loose_on_hand),
                "embedded_in_custom_modules": str(s.embedded_in_custom_modules),
                "embedded_in_finished_devices": str(s.embedded_in_finished_devices),
                "loose_value": str(loose_val),
                "embedded_value": str(emb_val),
                "total_physical_value": str(total_val),
            }
        )
    return rows


def report_warehouse_valuation(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """Warehouse-level inventory valuation using per-warehouse weighted-average cost, for the
    warehouses of the scope's branches."""
    rows_raw = db.execute(
        scope.filter(
            select(InventoryBalance, InventoryItem, Location)
            .join(InventoryItem, InventoryBalance.item_id == InventoryItem.id)
            .join(Location, InventoryBalance.location_id == Location.id)
            .where(InventoryItem.is_archived.is_(False), InventoryItem.item_type != "service")
            .order_by(Location.code.asc(), InventoryItem.sku.asc()),
            Location.branch_id,
        )
    ).all()
    rows: list[dict[str, Any]] = []
    for bal, item, loc in rows_raw:
        if (
            bal.quantity_on_hand == Decimal("0")
            and bal.quantity_in_transit == Decimal("0")
            and bal.quantity_quarantined == Decimal("0")
        ):
            continue
        val = (bal.quantity_on_hand * bal.unit_cost).quantize(Decimal("0.0001"))
        rows.append(
            {
                "warehouse_code": loc.code,
                "warehouse_name": loc.name,
                "sku": item.sku,
                "name": item.name,
                "item_type": item.item_type,
                "unit_of_measure": item.unit_of_measure,
                "on_hand": str(bal.quantity_on_hand),
                "reserved": str(bal.quantity_reserved),
                "in_transit": str(bal.quantity_in_transit),
                "warehouse_unit_cost": str(bal.unit_cost),
                "warehouse_stock_value": str(val),
            }
        )
    return rows
