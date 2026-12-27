"""Custom module manufacturing and finished device assembly transactional service."""

import json
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    ItemType,
    MovementReferenceType,
    MovementType,
    SerialStatus,
)
from app.models.auth import User
from app.models.barcode import Barcode
from app.models.bom import BomHeader, BomLine
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance
from app.models.manufacturing import (
    AssemblyBatch,
    AssemblyConsumption,
    SerialGenealogy,
    SerialUnit,
)
from app.models.shipment import Shipment, ShipmentSerial
from app.schemas.manufacturing import (
    AssemblyBatchOut,
    AssemblyConsumptionOut,
    AssemblyExecuteRequest,
    AssemblyPreviewRequest,
    AssemblyPreviewResponse,
    AssemblyRequirementLine,
    GenealogyChildNode,
    SerialDetailOut,
    SerialParentRef,
    SerialUnitOut,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_location_in_document_branch
from app.services.branch_service import default_branch_id
from app.services.catalogue_service import get_default_location
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    lock_item_costs,
    lock_or_create_balance,
    quantize_cost,
    update_weighted_average_cost,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings


def _resolve_bom_for_output(
    db: Session,
    *,
    output_item: InventoryItem,
    bom_id: uuid.UUID | None,
) -> BomHeader:
    stmt = (
        select(BomHeader)
        .options(joinedload(BomHeader.lines).joinedload(BomLine.child_item))
        .where(BomHeader.output_item_id == output_item.id)
    )
    if bom_id is not None:
        stmt = stmt.where(BomHeader.id == bom_id)
    else:
        stmt = stmt.where(BomHeader.is_active.is_(True))

    bom = db.scalar(stmt)
    if bom is None:
        raise NotFoundError(
            f"No active BOM found for {output_item.sku}. Define and activate a BOM first."
        )
    if not bom.lines:
        raise ValidationDomainError(f"BOM v{bom.version} for {output_item.sku} has no lines")
    return bom


def _resolve_location(db: Session, location_id: uuid.UUID | None) -> Location:
    if location_id is None:
        return get_default_location(db)
    loc = db.get(Location, location_id)
    if loc is None or not loc.is_active:
        raise NotFoundError("Active storage location not found")
    # Hidden module: head office only (manufacturing is not branch-aware).
    assert_location_in_document_branch(loc, default_branch_id(db))
    return loc


def preview_assembly(
    db: Session,
    payload: AssemblyPreviewRequest,
    *,
    expected_item_type: ItemType,
) -> AssemblyPreviewResponse:
    """Preview material requirements, loose availability, shortages, and available serials."""
    output_item = db.get(InventoryItem, payload.output_item_id)
    if output_item is None or output_item.is_archived:
        raise NotFoundError("Active output inventory item not found")
    if output_item.item_type != expected_item_type.value:
        raise ValidationDomainError(
            f"Expected item type '{expected_item_type.value}', got '{output_item.item_type}'"
        )

    location = _resolve_location(db, payload.location_id)
    bom = _resolve_bom_for_output(db, output_item=output_item, bom_id=payload.bom_id)

    qty_decimal = Decimal(payload.quantity)
    errors: list[str] = []
    requirements: list[AssemblyRequirementLine] = []
    estimated_total_cost = Decimal("0")

    child_ids = [line.child_item_id for line in bom.lines]
    bal_rows = db.scalars(
        select(InventoryBalance).where(
            InventoryBalance.location_id == location.id,
            InventoryBalance.item_id.in_(child_ids),
        )
    ).all()
    bal_map = {b.item_id: b.quantity_on_hand - b.quantity_reserved for b in bal_rows}
    wh_cost_map = {
        b.item_id: b.unit_cost
        for b in bal_rows
        if b.quantity_on_hand > Decimal("0") or b.unit_cost > Decimal("0")
    }

    serial_rows = db.scalars(
        select(SerialUnit)
        .where(
            SerialUnit.item_id.in_(child_ids),
            SerialUnit.current_location_id == location.id,
            SerialUnit.status == SerialStatus.IN_STOCK.value,
        )
        .order_by(SerialUnit.serial_number.asc())
    ).all()
    serials_by_item: dict[uuid.UUID, list[str]] = {}
    for s in serial_rows:
        serials_by_item.setdefault(s.item_id, []).append(s.serial_number)

    for line in bom.lines:
        child = line.child_item
        required = line.quantity_per_unit * qty_decimal
        available = bal_map.get(child.id, Decimal("0"))
        remaining = available - required
        shortage = max(Decimal("0"), required - available)
        avail_serials = serials_by_item.get(child.id, [])

        if shortage > Decimal("0"):
            errors.append(
                f"Insufficient loose {child.sku} ({child.name}) at {location.code}: "
                f"need {required}, available {available}"
            )
        if child.is_serialized and Decimal(len(avail_serials)) < required:
            errors.append(
                f"Insufficient available serial units for {child.sku} at {location.code}: "
                f"need {required}, serialized units available {len(avail_serials)}"
            )

        unit_cost = quantize_cost(wh_cost_map.get(child.id, child.unit_cost))
        line_cost = quantize_cost(required * unit_cost)
        estimated_total_cost += line_cost
        requirements.append(
            AssemblyRequirementLine(
                child_item_id=child.id,
                child_sku=child.sku,
                child_name=child.name,
                child_item_type=child.item_type,
                unit_of_measure=child.unit_of_measure,
                is_serialized=child.is_serialized,
                quantity_per_unit=line.quantity_per_unit,
                required_quantity=required,
                available_loose_quantity=available,
                remaining_after=remaining,
                shortage_quantity=shortage,
                unit_cost=unit_cost,
                line_cost=line_cost,
                available_serials=avail_serials,
            )
        )

    estimated_total_cost = quantize_cost(estimated_total_cost)
    estimated_unit_cost = quantize_cost(estimated_total_cost / qty_decimal)

    return AssemblyPreviewResponse(
        output_item_id=output_item.id,
        output_sku=output_item.sku,
        output_name=output_item.name,
        output_item_type=output_item.item_type,
        bom_id=bom.id,
        bom_version=bom.version,
        location_id=location.id,
        location_code=location.code,
        quantity=payload.quantity,
        can_execute=len(errors) == 0,
        estimated_unit_cost=estimated_unit_cost,
        estimated_total_cost=estimated_total_cost,
        errors=errors,
        requirements=requirements,
    )


def execute_assembly(
    db: Session,
    payload: AssemblyExecuteRequest,
    *,
    expected_item_type: ItemType,
    actor_id: uuid.UUID,
    idempotency_key: str | None,
) -> AssemblyBatchOut:
    """Atomically lock balances, consume inputs, produce outputs, serials, and genealogy."""
    scope = (
        "manufacturing"
        if expected_item_type == ItemType.CUSTOM_MODULE
        else "assembly"
    )
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    cached = acquire_idempotency_guard(
        db, scope=scope, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return AssemblyBatchOut.model_validate(cached)

    output_item = db.get(InventoryItem, payload.output_item_id)
    if output_item is None or output_item.is_archived:
        raise NotFoundError("Active output inventory item not found")
    if output_item.item_type != expected_item_type.value:
        raise ValidationDomainError(
            f"Expected item type '{expected_item_type.value}', got '{output_item.item_type}'"
        )

    location = _resolve_location(db, payload.location_id)
    bom = _resolve_bom_for_output(db, output_item=output_item, bom_id=payload.bom_id)
    qty_decimal = Decimal(payload.quantity)

    # Lock all consumed and output balance rows in deterministic sorted item_id order
    lock_item_ids = sorted(
        {output_item.id, *[line.child_item_id for line in bom.lines]},
        key=str,
    )
    locked_balances: dict[uuid.UUID, InventoryBalance] = {}
    for item_id in lock_item_ids:
        locked_balances[item_id] = lock_or_create_balance(
            db, item_id=item_id, location_id=location.id
        )
    lock_item_costs(db, lock_item_ids)

    # Validate stock availability & serialized child allocations before mutating anything
    consumed_serial_units_by_item: dict[uuid.UUID, list[SerialUnit]] = {}
    for line in bom.lines:
        child = line.child_item
        required = line.quantity_per_unit * qty_decimal
        bal = locked_balances[child.id]
        available = bal.quantity_on_hand - bal.quantity_reserved
        if available < required:
            raise ConflictError(
                f"Insufficient available stock for {child.sku} at {location.code}: "
                f"need {required}, available {available}"
            )

        if child.is_serialized:
            if required != required.to_integral_value():
                raise ValidationDomainError(
                    f"Serialized item {child.sku} requires whole-unit quantity"
                )
            req_count = int(required)
            requested_serials = payload.consumed_serials.get(child.id, [])
            if requested_serials:
                if len(requested_serials) != req_count or len(set(requested_serials)) != req_count:
                    raise ValidationDomainError(
                        f"Expected {req_count} unique serial numbers for {child.sku}"
                    )
                serial_objs = list(
                    db.scalars(
                        select(SerialUnit)
                        .where(SerialUnit.serial_number.in_(requested_serials))
                        .order_by(SerialUnit.id.asc())
                        .with_for_update()
                    ).all()
                )
                if len(serial_objs) != req_count:
                    raise NotFoundError(f"One or more serials for {child.sku} not found")
                for s_obj in serial_objs:
                    if (
                        s_obj.item_id != child.id
                        or s_obj.current_location_id != location.id
                        or s_obj.status != SerialStatus.IN_STOCK.value
                    ):
                        raise ConflictError(
                            f"Serial {s_obj.serial_number} is unavailable at {location.code}"
                        )
                consumed_serial_units_by_item[child.id] = serial_objs
            else:
                # Auto-select oldest available serial units if caller didn't pick specific ones
                serial_objs = list(
                    db.scalars(
                        select(SerialUnit)
                        .where(
                            SerialUnit.item_id == child.id,
                            SerialUnit.current_location_id == location.id,
                            SerialUnit.status == SerialStatus.IN_STOCK.value,
                        )
                        .order_by(SerialUnit.created_at.asc(), SerialUnit.serial_number.asc())
                        .limit(req_count)
                        .with_for_update()
                    ).all()
                )
                if len(serial_objs) != req_count:
                    raise ConflictError(
                        f"Only {len(serial_objs)} serialized units of {child.sku} available "
                        f"at {location.code}, need {req_count}"
                    )
                consumed_serial_units_by_item[child.id] = serial_objs

    batch_code = next_sequence_codes(db, prefix="QST-BATCH", count=1)[0]
    ref_type = (
        MovementReferenceType.MANUFACTURING
        if expected_item_type == ItemType.CUSTOM_MODULE
        else MovementReferenceType.ASSEMBLY
    )

    line_costs: dict[uuid.UUID, Decimal] = {}
    line_unit_costs: dict[uuid.UUID, Decimal] = {}
    from app.services.inventory_service import get_warehouse_unit_cost

    for line in bom.lines:
        req = line.quantity_per_unit * qty_decimal
        wh_cost = get_warehouse_unit_cost(db, item=line.child_item, location_id=location.id)
        line_unit_costs[line.child_item_id] = wh_cost
        line_costs[line.child_item_id] = quantize_cost(req * wh_cost)
    total_consumed_cost = quantize_cost(sum(line_costs.values(), Decimal("0")))
    batch_unit_cost = quantize_cost(total_consumed_cost / qty_decimal)

    bom_snapshot = {
        "bom_id": str(bom.id),
        "version": bom.version,
        "output_sku": output_item.sku,
        "unit_cost": str(batch_unit_cost),
        "total_cost": str(total_consumed_cost),
        "lines": [
            {
                "child_item_id": str(line.child_item_id),
                "child_sku": line.child_item.sku,
                "child_name": line.child_item.name,
                "child_item_type": line.child_item.item_type,
                "quantity_per_unit": str(line.quantity_per_unit),
                "total_consumed": str(line.quantity_per_unit * qty_decimal),
                "unit_cost": str(line_unit_costs[line.child_item_id]),
                "line_cost": str(line_costs[line.child_item_id]),
            }
            for line in bom.lines
        ],
    }

    batch = AssemblyBatch(
        batch_code=batch_code,
        batch_type=expected_item_type.value,
        output_item_id=output_item.id,
        bom_id=bom.id,
        bom_snapshot=bom_snapshot,
        output_quantity=qty_decimal,
        unit_cost=batch_unit_cost,
        total_cost=total_consumed_cost,
        location_id=location.id,
        status="completed",
        notes=payload.notes,
        performed_by=actor_id,
    )
    db.add(batch)
    db.flush()

    # Deduct consumed inputs & record consumption rows
    for line in bom.lines:
        child = line.child_item
        required = line.quantity_per_unit * qty_decimal
        line_cost = line_costs[child.id]
        apply_stock_movement(
            db,
            item=child,
            location_id=location.id,
            quantity_delta=-required,
            movement_type=MovementType.ASSEMBLY_CONSUMPTION,
            performed_by=actor_id,
            source_location_id=location.id,
            reference_type=ref_type,
            reference_id=batch_code,
            unit_cost=line_unit_costs[child.id],
            total_cost=-line_cost,
            reason=f"Consumed for {batch_code} ({output_item.sku})",
            lock_already_held=True,
        )

        serials_for_line = consumed_serial_units_by_item.get(child.id, [])
        if serials_for_line:
            for s_obj in serials_for_line:
                s_obj.status = SerialStatus.CONSUMED_IN_ASSEMBLY.value
                s_obj.current_location_id = None
                db.add(
                    AssemblyConsumption(
                        batch_id=batch.id,
                        consumed_item_id=child.id,
                        location_id=location.id,
                        quantity_consumed=Decimal("1"),
                        consumed_serial_id=s_obj.id,
                    )
                )
        else:
            db.add(
                AssemblyConsumption(
                    batch_id=batch.id,
                    consumed_item_id=child.id,
                    location_id=location.id,
                    quantity_consumed=required,
                    consumed_serial_id=None,
                )
            )

    # Update output item weighted-average unit cost before crediting output balance
    update_weighted_average_cost(
        db,
        item=output_item,
        added_qty=qty_decimal,
        incoming_unit_cost=batch_unit_cost,
        location_id=location.id,
    )

    # Credit output item stock
    apply_stock_movement(
        db,
        item=output_item,
        location_id=location.id,
        quantity_delta=qty_decimal,
        movement_type=MovementType.ASSEMBLY_OUTPUT,
        performed_by=actor_id,
        dest_location_id=location.id,
        reference_type=ref_type,
        reference_id=batch_code,
        unit_cost=batch_unit_cost,
        total_cost=total_consumed_cost,
        reason=f"Produced in {batch_code}",
        lock_already_held=True,
    )

    # Generate output serial numbers and barcodes when serialized tracking is enabled
    created_serials: list[SerialUnit] = []
    if output_item.is_serialized:
        sys_settings = get_system_settings(db)
        prefix = (
            sys_settings.serial_prefix_custom_module
            if expected_item_type == ItemType.CUSTOM_MODULE
            else sys_settings.serial_prefix_finished_device
        )
        codes = next_sequence_codes(db, prefix=prefix, count=payload.quantity)
        for serial_code in codes:
            su = SerialUnit(
                serial_number=serial_code,
                item_id=output_item.id,
                batch_id=batch.id,
                current_location_id=location.id,
                status=SerialStatus.IN_STOCK.value,
            )
            db.add(su)
            db.flush()
            created_serials.append(su)
            db.add(
                Barcode(
                    barcode_value=serial_code,
                    symbology="CODE128",
                    entity_type="serial_unit",
                    serial_unit_id=su.id,
                    is_active=True,
                    created_by=actor_id,
                )
            )

        # Link genealogy per BOM line so multi-unit batches distribute each module's serials evenly
        if created_serials:
            parent_count = len(created_serials)
            for line in bom.lines:
                line_serials = consumed_serial_units_by_item.get(line.child_item_id, [])
                if not line_serials:
                    continue
                if len(line_serials) % parent_count != 0:
                    continue
                per_parent_for_line = len(line_serials) // parent_count
                for parent_idx, parent_su in enumerate(created_serials):
                    start = parent_idx * per_parent_for_line
                    for child_su in line_serials[start : start + per_parent_for_line]:
                        db.add(
                            SerialGenealogy(
                                parent_serial_id=parent_su.id,
                                child_serial_id=child_su.id,
                                batch_id=batch.id,
                                quantity=Decimal("1"),
                            )
                        )

    record_audit(
        db,
        actor_id=actor_id,
        action=f"{scope}.execute",
        entity_type="assembly_batch",
        entity_id=str(batch.id),
        details={
            "batch_code": batch_code,
            "output_sku": output_item.sku,
            "quantity": payload.quantity,
            "serial_count": len(created_serials),
        },
    )
    db.flush()

    result = get_batch_detail(db, batch.id)
    store_idempotency_result(
        db,
        scope=scope,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=json.loads(result.model_dump_json()),
        actor_id=actor_id,
    )
    db.commit()
    return result


def list_batches(
    db: Session,
    *,
    batch_type: ItemType | None = None,
    output_item_id: uuid.UUID | None = None,
) -> list[AssemblyBatchOut]:
    stmt = (
        select(AssemblyBatch)
        .options(
            joinedload(AssemblyBatch.output_item),
            joinedload(AssemblyBatch.location),
            joinedload(AssemblyBatch.consumptions).joinedload(AssemblyConsumption.consumed_item),
            joinedload(AssemblyBatch.consumptions).joinedload(AssemblyConsumption.consumed_serial),
            joinedload(AssemblyBatch.output_serials),
        )
        .order_by(AssemblyBatch.created_at.desc())
    )
    if batch_type is not None:
        stmt = stmt.where(AssemblyBatch.batch_type == batch_type.value)
    if output_item_id is not None:
        stmt = stmt.where(AssemblyBatch.output_item_id == output_item_id)

    batches = db.scalars(stmt).unique().all()
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    return [_to_batch_out(b, users.get(b.performed_by, "unknown")) for b in batches]


def get_batch_detail(db: Session, batch_id: uuid.UUID) -> AssemblyBatchOut:
    batch = db.scalar(
        select(AssemblyBatch)
        .options(
            joinedload(AssemblyBatch.output_item),
            joinedload(AssemblyBatch.location),
            joinedload(AssemblyBatch.consumptions).joinedload(AssemblyConsumption.consumed_item),
            joinedload(AssemblyBatch.consumptions).joinedload(AssemblyConsumption.consumed_serial),
            joinedload(AssemblyBatch.output_serials),
        )
        .where(AssemblyBatch.id == batch_id)
    )
    if batch is None:
        raise NotFoundError("Assembly batch not found")
    user = db.get(User, batch.performed_by)
    return _to_batch_out(batch, user.username if user else "unknown")


def _build_genealogy_lookup(
    db: Session,
) -> tuple[
    dict[uuid.UUID, tuple[uuid.UUID, str, str, str, str, str]],
    dict[uuid.UUID, int],
]:
    """Return child_id -> (parent_id, sn, sku, name, type, status) and child_count maps."""
    links = db.execute(
        select(
            SerialGenealogy.child_serial_id,
            SerialGenealogy.parent_serial_id,
            SerialUnit.serial_number,
            InventoryItem.sku,
            InventoryItem.name,
            InventoryItem.item_type,
            SerialUnit.status,
        )
        .join(SerialUnit, SerialGenealogy.parent_serial_id == SerialUnit.id)
        .join(InventoryItem, SerialUnit.item_id == InventoryItem.id)
    ).all()
    parent_by_child: dict[uuid.UUID, tuple[uuid.UUID, str, str, str, str, str]] = {}
    child_count_by_parent: dict[uuid.UUID, int] = {}
    for child_id, parent_id, psn, psku, pname, ptype, pstatus in links:
        parent_by_child[child_id] = (parent_id, psn, psku, pname, ptype, pstatus)
        child_count_by_parent[parent_id] = child_count_by_parent.get(parent_id, 0) + 1
    return parent_by_child, child_count_by_parent


def _resolve_root_ancestor(
    serial_id: uuid.UUID,
    parent_by_child: dict[uuid.UUID, tuple[uuid.UUID, str, str, str, str, str]],
) -> tuple[tuple[str, str, str] | None, list[SerialParentRef]]:
    chain: list[SerialParentRef] = []
    visited: set[uuid.UUID] = {serial_id}
    curr = serial_id
    while curr in parent_by_child:
        parent_id, psn, psku, pname, ptype, pstatus = parent_by_child[curr]
        if parent_id in visited:
            break
        visited.add(parent_id)
        chain.append(
            SerialParentRef(
                serial_number=psn,
                item_sku=psku,
                item_name=pname,
                item_type=ptype,
                status=pstatus,
            )
        )
        curr = parent_id
    root = (chain[-1].serial_number, chain[-1].item_sku, chain[-1].item_name) if chain else None
    return root, chain


def serial_visible(
    scope: BranchScope | None,
    location_branch_id: uuid.UUID | None,
    *,
    head_office_visible: bool,
) -> bool:
    """Serials follow their current location's branch; serials without a location (consumed,
    shipped, scrapped by the head-office-only hidden modules) only while the head office is in
    scope. Same rule as ``report_serial_traceability``."""
    if scope is None:
        return True
    if location_branch_id is None:
        return head_office_visible
    return scope.is_visible(location_branch_id)


def head_office_in_scope(db: Session, scope: BranchScope | None) -> bool:
    return scope is None or scope.is_visible(default_branch_id(db))


def list_serials(
    db: Session,
    *,
    scope: BranchScope | None = None,
    item_id: uuid.UUID | None = None,
    item_type: ItemType | None = None,
    status_filter: str | None = None,
    only_unattached: bool = False,
    search: str | None = None,
) -> list[SerialUnitOut]:
    parent_by_child, child_count_by_parent = _build_genealogy_lookup(db)

    stmt = (
        select(SerialUnit, InventoryItem, AssemblyBatch, Location, Barcode)
        .join(InventoryItem, SerialUnit.item_id == InventoryItem.id)
        .outerjoin(AssemblyBatch, SerialUnit.batch_id == AssemblyBatch.id)
        .outerjoin(Location, SerialUnit.current_location_id == Location.id)
        .outerjoin(Barcode, Barcode.serial_unit_id == SerialUnit.id)
        .order_by(SerialUnit.created_at.desc(), SerialUnit.serial_number.desc())
    )
    if item_id is not None:
        stmt = stmt.where(SerialUnit.item_id == item_id)
    if item_type is not None:
        stmt = stmt.where(InventoryItem.item_type == item_type.value)
    if only_unattached:
        stmt = stmt.where(SerialUnit.status == SerialStatus.IN_STOCK.value)
    elif status_filter:
        stmt = stmt.where(SerialUnit.status == status_filter)

    rows = db.execute(stmt).all()
    clean_search = search.strip().lower() if search and search.strip() else None
    ho_visible = head_office_in_scope(db, scope)
    results: list[SerialUnitOut] = []
    for su, item, batch, loc, bc in rows:
        if not serial_visible(
            scope, loc.branch_id if loc else None, head_office_visible=ho_visible
        ):
            continue
        imm = parent_by_child.get(su.id)
        root_info, chain = _resolve_root_ancestor(su.id, parent_by_child)
        if clean_search:
            haystack = " ".join(
                [
                    su.serial_number,
                    item.sku,
                    item.name,
                    *[p.serial_number for p in chain],
                    *[p.item_sku for p in chain],
                ]
            ).lower()
            if clean_search not in haystack:
                continue

        results.append(
            SerialUnitOut(
                id=su.id,
                serial_number=su.serial_number,
                item_id=item.id,
                item_sku=item.sku,
                item_name=item.name,
                item_type=item.item_type,
                batch_id=su.batch_id,
                batch_code=batch.batch_code if batch else None,
                current_location_id=su.current_location_id,
                location_code=loc.code if loc else None,
                status=su.status,
                barcode_value=bc.barcode_value if bc else None,
                parent_serial_number=imm[1] if imm else None,
                parent_item_sku=imm[2] if imm else None,
                parent_item_name=imm[3] if imm else None,
                root_machine_serial=root_info[0] if root_info else None,
                root_machine_sku=root_info[1] if root_info else None,
                root_machine_name=root_info[2] if root_info else None,
                child_count=child_count_by_parent.get(su.id, 0),
                notes=su.notes,
                created_at=su.created_at,
            )
        )
    return results


def get_serial_detail(
    db: Session, serial_number: str, *, scope: BranchScope | None = None
) -> SerialDetailOut:
    """Serial genealogy detail; with a scope a serial outside it is 404."""
    clean_sn = serial_number.strip()
    row = db.execute(
        select(SerialUnit, InventoryItem, AssemblyBatch, Location, Barcode)
        .join(InventoryItem, SerialUnit.item_id == InventoryItem.id)
        .outerjoin(AssemblyBatch, SerialUnit.batch_id == AssemblyBatch.id)
        .outerjoin(Location, SerialUnit.current_location_id == Location.id)
        .outerjoin(Barcode, Barcode.serial_unit_id == SerialUnit.id)
        .where(
            or_(
                func.lower(SerialUnit.serial_number) == clean_sn.lower(),
                func.lower(Barcode.barcode_value) == clean_sn.lower(),
            )
        )
    ).first()
    if row is None:
        raise NotFoundError(f"Serial unit '{clean_sn}' not found")
    su, item, batch, loc, bc = row
    if not serial_visible(
        scope, loc.branch_id if loc else None, head_office_visible=head_office_in_scope(db, scope)
    ):
        raise NotFoundError(f"Serial unit '{clean_sn}' not found")

    parent_by_child, child_count_by_parent = _build_genealogy_lookup(db)
    imm = parent_by_child.get(su.id)
    root_info, parent_chain = _resolve_root_ancestor(su.id, parent_by_child)

    parent_links = db.execute(
        select(SerialUnit.serial_number)
        .join(SerialGenealogy, SerialGenealogy.parent_serial_id == SerialUnit.id)
        .where(SerialGenealogy.child_serial_id == su.id)
    ).scalars().all()

    child_tree = _build_serial_genealogy_tree(db, su)

    ship_rows = db.execute(
        select(Shipment)
        .join(ShipmentSerial, ShipmentSerial.shipment_id == Shipment.id)
        .where(ShipmentSerial.serial_unit_id == su.id)
        .order_by(Shipment.created_at.desc())
    ).scalars().all()
    shipment_history = [
        {
            "shipment_id": str(sh.id),
            "shipment_code": sh.shipment_code,
            "status": sh.status,
            "recipient_name": sh.snap_recipient_name,
            "city": sh.snap_city,
            "country": sh.snap_country,
            "tracking_number": sh.tracking_number,
            "created_at": sh.created_at.isoformat(),
        }
        for sh in ship_rows
    ]

    return SerialDetailOut(
        id=su.id,
        serial_number=su.serial_number,
        item_id=item.id,
        item_sku=item.sku,
        item_name=item.name,
        item_type=item.item_type,
        batch_id=su.batch_id,
        batch_code=batch.batch_code if batch else None,
        current_location_id=su.current_location_id,
        location_code=loc.code if loc else None,
        status=su.status,
        barcode_value=bc.barcode_value if bc else None,
        parent_serial_number=imm[1] if imm else None,
        parent_item_sku=imm[2] if imm else None,
        parent_item_name=imm[3] if imm else None,
        root_machine_serial=root_info[0] if root_info else None,
        root_machine_sku=root_info[1] if root_info else None,
        root_machine_name=root_info[2] if root_info else None,
        child_count=child_count_by_parent.get(su.id, 0),
        notes=su.notes,
        created_at=su.created_at,
        parent_serials=list(parent_links),
        parent_chain=parent_chain,
        child_tree=child_tree,
        shipment_history=shipment_history,
    )


def _build_serial_genealogy_tree(db: Session, su: SerialUnit) -> list[GenealogyChildNode]:
    """Recursively trace consumed child serials and non-serialized batch components."""
    nodes: list[GenealogyChildNode] = []
    # Linked child serials via SerialGenealogy
    child_links = db.execute(
        select(SerialGenealogy, SerialUnit, InventoryItem)
        .join(SerialUnit, SerialGenealogy.child_serial_id == SerialUnit.id)
        .join(InventoryItem, SerialUnit.item_id == InventoryItem.id)
        .where(SerialGenealogy.parent_serial_id == su.id)
    ).all()
    linked_child_item_ids: set[uuid.UUID] = set()
    for _link, child_su, child_item in child_links:
        linked_child_item_ids.add(child_item.id)
        nodes.append(
            GenealogyChildNode(
                item_id=child_item.id,
                sku=child_item.sku,
                name=child_item.name,
                item_type=child_item.item_type,
                quantity=Decimal("1"),
                serial_number=child_su.serial_number,
                status=child_su.status,
                children=_build_serial_genealogy_tree(db, child_su),
            )
        )

    # Non-serialized (or batch-level) consumptions from this serial's batch
    if su.batch_id is not None:
        batch = db.get(AssemblyBatch, su.batch_id)
        if batch is not None:
            consumptions = db.scalars(
                select(AssemblyConsumption)
                .options(joinedload(AssemblyConsumption.consumed_item))
                .where(AssemblyConsumption.batch_id == batch.id)
            ).all()
            seen_non_serial: dict[uuid.UUID, Decimal] = {}
            items_cache: dict[uuid.UUID, InventoryItem] = {}
            for c in consumptions:
                if c.consumed_item_id in linked_child_item_ids:
                    continue
                seen_non_serial[c.consumed_item_id] = (
                    seen_non_serial.get(c.consumed_item_id, Decimal("0"))
                    + c.quantity_consumed
                )
                items_cache[c.consumed_item_id] = c.consumed_item

            for cid, total_qty in seen_non_serial.items():
                citem = items_cache[cid]
                per_unit = total_qty / batch.output_quantity
                sub_children = (
                    _expand_non_serial_module_children(
                        db, module_item_id=citem.id, visited={su.item_id, citem.id}
                    )
                    if citem.item_type == ItemType.CUSTOM_MODULE.value
                    else []
                )
                nodes.append(
                    GenealogyChildNode(
                        item_id=citem.id,
                        sku=citem.sku,
                        name=citem.name,
                        item_type=citem.item_type,
                        quantity=per_unit,
                        serial_number=None,
                        status=None,
                        children=sub_children,
                    )
                )

    return nodes


def _expand_non_serial_module_children(
    db: Session, *, module_item_id: uuid.UUID, visited: set[uuid.UUID]
) -> list[GenealogyChildNode]:
    """Expand sub-components for non-serialized custom modules from active BOM."""
    bom = db.scalar(
        select(BomHeader)
        .options(joinedload(BomHeader.lines).joinedload(BomLine.child_item))
        .where(BomHeader.output_item_id == module_item_id, BomHeader.is_active.is_(True))
    )
    if bom is None:
        return []
    result: list[GenealogyChildNode] = []
    for line in bom.lines:
        citem = line.child_item
        nested: list[GenealogyChildNode] = []
        if (
            citem.item_type == ItemType.CUSTOM_MODULE.value
            and citem.id not in visited
        ):
            nested = _expand_non_serial_module_children(
                db, module_item_id=citem.id, visited=visited | {citem.id}
            )
        result.append(
            GenealogyChildNode(
                item_id=citem.id,
                sku=citem.sku,
                name=citem.name,
                item_type=citem.item_type,
                quantity=line.quantity_per_unit,
                serial_number=None,
                status=None,
                children=nested,
            )
        )
    return result


def _to_batch_out(batch: AssemblyBatch, username: str) -> AssemblyBatchOut:
    return AssemblyBatchOut(
        id=batch.id,
        batch_code=batch.batch_code,
        batch_type=batch.batch_type,
        output_item_id=batch.output_item_id,
        output_sku=batch.output_item.sku,
        output_name=batch.output_item.name,
        bom_id=batch.bom_id,
        bom_snapshot=batch.bom_snapshot,
        output_quantity=batch.output_quantity,
        unit_cost=batch.unit_cost,
        total_cost=batch.total_cost,
        location_id=batch.location_id,
        location_code=batch.location.code,
        status=batch.status,
        notes=batch.notes,
        performed_by=batch.performed_by,
        performed_by_username=username,
        created_at=batch.created_at,
        consumptions=[
            AssemblyConsumptionOut(
                id=c.id,
                consumed_item_id=c.consumed_item_id,
                consumed_sku=c.consumed_item.sku,
                consumed_name=c.consumed_item.name,
                consumed_item_type=c.consumed_item.item_type,
                quantity_consumed=c.quantity_consumed,
                consumed_serial_id=c.consumed_serial_id,
                consumed_serial_number=(
                    c.consumed_serial.serial_number if c.consumed_serial else None
                ),
            )
            for c in batch.consumptions
        ],
        output_serials=[
            SerialUnitOut(
                id=su.id,
                serial_number=su.serial_number,
                item_id=batch.output_item_id,
                item_sku=batch.output_item.sku,
                item_name=batch.output_item.name,
                item_type=batch.output_item.item_type,
                batch_id=batch.id,
                batch_code=batch.batch_code,
                current_location_id=su.current_location_id,
                location_code=batch.location.code if su.current_location_id else None,
                status=su.status,
                barcode_value=su.serial_number,
                notes=su.notes,
                created_at=su.created_at,
            )
            for su in sorted(batch.output_serials, key=lambda x: x.serial_number)
        ],
    )


def get_batch_snapshot_components(batch: AssemblyBatch) -> list[dict[str, Any]]:
    """Helper returning BOM snapshot lines safely."""
    lines = batch.bom_snapshot.get("lines", [])
    return lines if isinstance(lines, list) else []
