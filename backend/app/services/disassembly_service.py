"""Controlled disassembly, recovery, serial defect marking, and batch reversal service."""

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    SIMPLE_PRODUCT_TYPES,
    ItemType,
    MovementReferenceType,
    MovementType,
    SerialStatus,
)
from app.models.catalogue import InventoryItem, Location
from app.models.disassembly import DisassemblyRecord, DisassemblyRecovery
from app.models.inventory import InventoryBalance
from app.models.manufacturing import (
    AssemblyBatch,
    AssemblyConsumption,
    SerialGenealogy,
    SerialUnit,
)
from app.schemas.disassembly import (
    DisassemblyExecuteRequest,
    DisassemblyRecordOut,
    DisassemblyRecoveryOut,
    SerialDefectRequest,
)
from app.schemas.manufacturing import AssemblyBatchOut, SerialUnitOut
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_location_in_document_branch,
    assert_location_in_scope,
)
from app.services.branch_service import default_branch_id
from app.services.catalogue_service import get_default_location
from app.services.inventory_service import (
    apply_stock_movement,
    get_warehouse_unit_cost,
    lock_item_costs,
    lock_or_create_balance,
    quantize_cost,
    unwind_weighted_average_cost,
    update_weighted_average_cost,
    validate_quantity_for_item,
)
from app.services.manufacturing_service import get_batch_detail
from app.services.sequence_service import next_sequence_codes


def execute_disassembly(
    db: Session,
    payload: DisassemblyExecuteRequest,
    *,
    actor_id: uuid.UUID,
) -> DisassemblyRecordOut:
    """Atomically disassemble a module/device and record inspected recoveries."""
    source_item = db.get(InventoryItem, payload.source_item_id)
    if source_item is None:
        raise NotFoundError("Source inventory item not found")
    if (
        source_item.item_type in SIMPLE_PRODUCT_TYPES
        or source_item.item_type == ItemType.SERVICE.value
    ):
        raise ValidationDomainError(
            "Goods, individual components and services cannot be disassembled"
        )

    location = (
        get_default_location(db)
        if payload.location_id is None
        else db.get(Location, payload.location_id)
    )
    if location is None or not location.is_active:
        raise NotFoundError("Active storage location not found")
    # Hidden module: head office only (disassembly is not branch-aware).
    assert_location_in_document_branch(location, default_branch_id(db))

    source_serial: SerialUnit | None = None
    qty_to_disassemble = payload.quantity
    if source_item.is_serialized or payload.source_serial_number:
        if not payload.source_serial_number:
            raise ValidationDomainError(
                "Serial number is required to disassemble a serialized item"
            )
        if qty_to_disassemble != Decimal("1"):
            raise ValidationDomainError("Serialized disassembly operates on 1 unit at a time")
        source_serial = db.scalar(
            select(SerialUnit)
            .where(SerialUnit.serial_number == payload.source_serial_number.strip())
            .with_for_update()
        )
        if source_serial is None:
            raise NotFoundError(f"Serial '{payload.source_serial_number}' not found")
        if source_serial.item_id != source_item.id:
            raise ValidationDomainError("Serial does not belong to the selected source item")
        if (
            source_serial.status != SerialStatus.IN_STOCK.value
            or source_serial.current_location_id != location.id
        ):
            raise ConflictError(
                f"Serial '{source_serial.serial_number}' is not in stock at {location.code}"
            )
    else:
        validate_quantity_for_item(source_item, qty_to_disassemble)

    # Collect and lock all touched item balances in sorted order
    touched_item_ids = sorted(
        {source_item.id, *[r.recovered_item_id for r in payload.recoveries]},
        key=str,
    )
    locked_balances: dict[uuid.UUID, InventoryBalance] = {}
    for iid in touched_item_ids:
        locked_balances[iid] = lock_or_create_balance(
            db, item_id=iid, location_id=location.id
        )
    lock_item_costs(db, touched_item_ids)

    dis_code = next_sequence_codes(db, prefix="QST-DIS", count=1)[0]

    # Deduct disassembled source unit from available stock
    apply_stock_movement(
        db,
        item=source_item,
        location_id=location.id,
        quantity_delta=-qty_to_disassemble,
        movement_type=MovementType.DISASSEMBLY_OUT,
        performed_by=actor_id,
        source_location_id=location.id,
        reference_type=MovementReferenceType.DISASSEMBLY,
        reference_id=dis_code,
        reason=payload.reason,
        lock_already_held=True,
    )
    if source_serial is not None:
        source_serial.status = SerialStatus.DISASSEMBLED.value
        source_serial.current_location_id = None

    dis_record = DisassemblyRecord(
        disassembly_code=dis_code,
        source_item_id=source_item.id,
        source_serial_id=source_serial.id if source_serial else None,
        location_id=location.id,
        quantity_disassembled=qty_to_disassemble,
        reason=payload.reason,
        performed_by=actor_id,
    )
    db.add(dis_record)
    db.flush()

    # Record each inspected recovery explicitly; ONLY 'usable' returns to available stock
    for rec in payload.recoveries:
        rec_item = db.get(InventoryItem, rec.recovered_item_id)
        if rec_item is None:
            raise NotFoundError(f"Recovered item {rec.recovered_item_id} not found")
        validate_quantity_for_item(rec_item, rec.quantity)

        rec_serial: SerialUnit | None = None
        if rec.recovered_serial_number:
            rec_serial = db.scalar(
                select(SerialUnit)
                .where(SerialUnit.serial_number == rec.recovered_serial_number.strip())
                .with_for_update()
            )
            if rec_serial is None:
                raise NotFoundError(f"Recovered serial '{rec.recovered_serial_number}' not found")
            if rec.quantity != Decimal("1"):
                raise ValidationDomainError("Recovered serial unit must have quantity 1")

        db.add(
            DisassemblyRecovery(
                disassembly_id=dis_record.id,
                recovered_item_id=rec_item.id,
                recovered_serial_id=rec_serial.id if rec_serial else None,
                quantity=rec.quantity,
                condition=rec.condition,
                notes=rec.notes,
            )
        )

        if rec.condition == "usable":
            apply_stock_movement(
                db,
                item=rec_item,
                location_id=location.id,
                quantity_delta=rec.quantity,
                movement_type=MovementType.DISASSEMBLY_RECOVERY,
                performed_by=actor_id,
                dest_location_id=location.id,
                reference_type=MovementReferenceType.DISASSEMBLY,
                reference_id=dis_code,
                reason=f"Usable recovery from {dis_code}",
                lock_already_held=True,
            )
            if rec_serial is not None:
                rec_serial.status = SerialStatus.IN_STOCK.value
                rec_serial.current_location_id = location.id
        else:
            # Damaged / scrap / unknown parts remain quarantined and NEVER available
            locked_balances[rec_item.id].quantity_quarantined += rec.quantity
            if rec_serial is not None:
                rec_serial.status = (
                    SerialStatus.SCRAPPED.value
                    if rec.condition == "scrap"
                    else SerialStatus.DAMAGED.value
                )
                rec_serial.current_location_id = None

    record_audit(
        db,
        actor_id=actor_id,
        action="disassembly.execute",
        entity_type="disassembly_record",
        entity_id=str(dis_record.id),
        details={
            "disassembly_code": dis_code,
            "source_sku": source_item.sku,
            "quantity": str(qty_to_disassemble),
            "recoveries": len(payload.recoveries),
        },
    )
    db.commit()
    return get_disassembly_detail(db, dis_record.id)


def get_disassembly_detail(db: Session, disassembly_id: uuid.UUID) -> DisassemblyRecordOut:
    rec = db.scalar(
        select(DisassemblyRecord)
        .options(
            joinedload(DisassemblyRecord.source_item),
            joinedload(DisassemblyRecord.source_serial),
            joinedload(DisassemblyRecord.location),
            joinedload(DisassemblyRecord.recoveries).joinedload(
                DisassemblyRecovery.recovered_item
            ),
            joinedload(DisassemblyRecord.recoveries).joinedload(
                DisassemblyRecovery.recovered_serial
            ),
        )
        .where(DisassemblyRecord.id == disassembly_id)
    )
    if rec is None:
        raise NotFoundError("Disassembly record not found")

    return DisassemblyRecordOut(
        id=rec.id,
        disassembly_code=rec.disassembly_code,
        source_item_id=rec.source_item_id,
        source_sku=rec.source_item.sku,
        source_name=rec.source_item.name,
        source_serial_number=rec.source_serial.serial_number if rec.source_serial else None,
        location_id=rec.location_id,
        location_code=rec.location.code,
        quantity_disassembled=rec.quantity_disassembled,
        reason=rec.reason,
        performed_by=rec.performed_by,
        created_at=rec.created_at,
        recoveries=[
            DisassemblyRecoveryOut(
                id=r.id,
                recovered_item_id=r.recovered_item_id,
                recovered_sku=r.recovered_item.sku,
                recovered_name=r.recovered_item.name,
                recovered_serial_number=(
                    r.recovered_serial.serial_number if r.recovered_serial else None
                ),
                quantity=r.quantity,
                condition=r.condition,
                notes=r.notes,
            )
            for r in rec.recoveries
        ],
    )


def mark_serial_defect_or_scrap(
    db: Session,
    serial_number: str,
    payload: SerialDefectRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> SerialUnitOut:
    """Mark an in-stock serialized unit as damaged or scrapped and deduct available balance.

    With a scope the serial's location must be in the active write branch (404 for a branch
    the user cannot access, 422 for another accessible branch); a serial without a location
    is visible only while the head office is in scope."""
    su = db.scalar(
        select(SerialUnit)
        .where(SerialUnit.serial_number == serial_number.strip())
        .with_for_update()
    )
    if su is None:
        raise NotFoundError(f"Serial '{serial_number}' not found")
    if scope is not None:
        if su.current_location_id is not None:
            assert_location_in_scope(
                db,
                scope,
                su.current_location_id,
                for_write=True,
                message=f"Serial '{serial_number}' not found",
            )
        elif not scope.is_visible(default_branch_id(db)):
            raise NotFoundError(f"Serial '{serial_number}' not found")
    if su.status != SerialStatus.IN_STOCK.value or su.current_location_id is None:
        raise ConflictError(
            f"Serial '{su.serial_number}' cannot be marked {payload.status} "
            f"while status is '{su.status}'"
        )

    item = db.get(InventoryItem, su.item_id)
    loc = db.get(Location, su.current_location_id)
    if item is None or loc is None:
        raise NotFoundError("Item or location missing for serial unit")

    bal = lock_or_create_balance(db, item_id=item.id, location_id=loc.id)
    apply_stock_movement(
        db,
        item=item,
        location_id=loc.id,
        quantity_delta=Decimal("-1"),
        movement_type=MovementType.DEFECT_SCRAP,
        performed_by=actor_id,
        reference_type=MovementReferenceType.DEFECT,
        reference_id=su.serial_number,
        scanned_barcode=su.serial_number,
        reason=payload.reason,
        lock_already_held=True,
    )
    bal.quantity_quarantined += Decimal("1")
    su.status = payload.status
    su.current_location_id = None
    su.notes = payload.reason

    record_audit(
        db,
        actor_id=actor_id,
        action=f"serial.{payload.status}",
        entity_type="serial_unit",
        entity_id=str(su.id),
        details={"serial_number": su.serial_number, "reason": payload.reason},
    )
    db.commit()
    return SerialUnitOut(
        id=su.id,
        serial_number=su.serial_number,
        item_id=item.id,
        item_sku=item.sku,
        item_name=item.name,
        item_type=item.item_type,
        batch_id=su.batch_id,
        batch_code=None,
        current_location_id=None,
        location_code=None,
        status=su.status,
        barcode_value=su.serial_number,
        notes=su.notes,
        created_at=su.created_at,
    )


def reverse_assembly_batch(
    db: Session,
    batch_id: uuid.UUID,
    *,
    reason: str,
    actor_id: uuid.UUID,
) -> AssemblyBatchOut:
    """Admin-only atomic reversal of a manufacturing or device assembly batch."""
    batch = db.scalar(
        select(AssemblyBatch)
        .options(
            selectinload(AssemblyBatch.output_item),
            selectinload(AssemblyBatch.consumptions).selectinload(
                AssemblyConsumption.consumed_item
            ),
            selectinload(AssemblyBatch.output_serials),
        )
        .where(AssemblyBatch.id == batch_id)
        .with_for_update(of=AssemblyBatch)
    )
    if batch is None:
        raise NotFoundError("Assembly batch not found")
    if batch.status == "reversed":
        raise ConflictError("Batch has already been reversed")

    # Ensure output serials are still in_stock at batch location
    for su in batch.output_serials:
        if su.status != SerialStatus.IN_STOCK.value or su.current_location_id != batch.location_id:
            raise ConflictError(
                f"Cannot reverse batch because output serial {su.serial_number} "
                f"has status '{su.status}'"
            )

    item_ids = sorted(
        {batch.output_item_id, *[c.consumed_item_id for c in batch.consumptions]},
        key=str,
    )
    for iid in item_ids:
        lock_or_create_balance(db, item_id=iid, location_id=batch.location_id)
    lock_item_costs(db, item_ids)

    # Deduct output quantity via reversal movement and unwind weighted-average cost
    rev_out_unit_cost = (
        batch.unit_cost
        if batch.unit_cost is not None
        else get_warehouse_unit_cost(db, item=batch.output_item, location_id=batch.location_id)
    )
    unwind_weighted_average_cost(
        db,
        item=batch.output_item,
        removed_qty=batch.output_quantity,
        removed_unit_cost=batch.unit_cost,
        location_id=batch.location_id,
    )
    apply_stock_movement(
        db,
        item=batch.output_item,
        location_id=batch.location_id,
        quantity_delta=-batch.output_quantity,
        movement_type=MovementType.REVERSAL,
        performed_by=actor_id,
        reference_type=MovementReferenceType.REVERSAL,
        reference_id=batch.batch_code,
        unit_cost=rev_out_unit_cost,
        total_cost=quantize_cost(-batch.output_quantity * rev_out_unit_cost),
        reason=f"Reversal of {batch.batch_code}: {reason}",
        lock_already_held=True,
    )

    # Restore consumed components and any consumed child serials
    consumed_serial_ids = [
        c.consumed_serial_id for c in batch.consumptions if c.consumed_serial_id is not None
    ]
    consumed_serials_map: dict[uuid.UUID, SerialUnit] = {}
    if consumed_serial_ids:
        for csu in db.scalars(
            select(SerialUnit)
            .where(SerialUnit.id.in_(consumed_serial_ids))
            .order_by(SerialUnit.id.asc())
            .with_for_update()
        ).all():
            consumed_serials_map[csu.id] = csu

    snap_unit_costs: dict[str, Decimal] = {}
    snap_lines = batch.bom_snapshot.get("lines", [])
    if isinstance(snap_lines, list):
        for sline in snap_lines:
            if isinstance(sline, dict) and sline.get("child_item_id") and sline.get("unit_cost"):
                snap_unit_costs[str(sline["child_item_id"])] = Decimal(str(sline["unit_cost"]))

    for c in batch.consumptions:
        restored_unit_cost = snap_unit_costs.get(
            str(c.consumed_item_id),
            get_warehouse_unit_cost(db, item=c.consumed_item, location_id=c.location_id),
        )
        update_weighted_average_cost(
            db,
            item=c.consumed_item,
            added_qty=c.quantity_consumed,
            incoming_unit_cost=restored_unit_cost,
            location_id=c.location_id,
        )
        apply_stock_movement(
            db,
            item=c.consumed_item,
            location_id=c.location_id,
            quantity_delta=c.quantity_consumed,
            movement_type=MovementType.REVERSAL,
            performed_by=actor_id,
            reference_type=MovementReferenceType.REVERSAL,
            reference_id=batch.batch_code,
            unit_cost=restored_unit_cost,
            total_cost=quantize_cost(c.quantity_consumed * restored_unit_cost),
            reason=f"Restored from reversed {batch.batch_code}: {reason}",
            lock_already_held=True,
        )
        if c.consumed_serial_id and c.consumed_serial_id in consumed_serials_map:
            csu = consumed_serials_map[c.consumed_serial_id]
            csu.status = SerialStatus.IN_STOCK.value
            csu.current_location_id = c.location_id

    for su in batch.output_serials:
        su.status = SerialStatus.DISASSEMBLED.value
        su.current_location_id = None
        su.notes = f"Batch reversed: {reason}"

    # Remove genealogy links from reversed batch
    for link in db.scalars(
        select(SerialGenealogy).where(SerialGenealogy.batch_id == batch.id)
    ).all():
        db.delete(link)

    batch.status = "reversed"
    record_audit(
        db,
        actor_id=actor_id,
        action="assembly_batch.reverse",
        entity_type="assembly_batch",
        entity_id=str(batch.id),
        details={"batch_code": batch.batch_code, "reason": reason},
    )
    db.commit()
    return get_batch_detail(db, batch.id)
