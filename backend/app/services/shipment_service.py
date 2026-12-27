"""Shipment lifecycle, atomic inventory deduction, tracking, labels, and returns service."""

import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.enums import (
    ItemType,
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    ReturnCondition,
    ReturnDisposition,
    SerialStatus,
    ShipmentStatus,
)
from app.domain.shipment_rules import validate_shipment_transition
from app.models.accounting import JournalEntry
from app.models.auth import User
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import SerialUnit
from app.models.shipment import (
    Recipient,
    RecipientAddress,
    Shipment,
    ShipmentItem,
    ShipmentReturn,
    ShipmentReturnItem,
    ShipmentSerial,
    ShipmentTrackingEvent,
)
from app.schemas.accounting import JournalLineInput
from app.schemas.shipment import (
    ShipmentAddressSnapshotInput,
    ShipmentCancelRequest,
    ShipmentCreateRequest,
    ShipmentDetailOut,
    ShipmentDispatchRequest,
    ShipmentItemInput,
    ShipmentItemOut,
    ShipmentLabelDataOut,
    ShipmentReturnCreateRequest,
    ShipmentReturnItemOut,
    ShipmentReturnOut,
    ShipmentReturnReleaseRequest,
    ShipmentScanResolveResponse,
    ShipmentSerialOut,
    ShipmentStatusUpdateRequest,
    ShipmentSummaryOut,
    ShipmentTrackingAddRequest,
    ShipmentTrackingEventOut,
    ShipmentUpdateDraftRequest,
)
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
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
    get_warehouse_unit_cost,
    lock_item_costs,
    lock_or_create_balance,
    quantize_cost,
    update_weighted_average_cost,
    validate_quantity_for_item,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings

SHIPPABLE_ITEM_TYPES = frozenset(
    {
        ItemType.GOODS.value,
        ItemType.CUSTOM_MODULE.value,
        ItemType.FINISHED_DEVICE.value,
        ItemType.SERVICE.value,
    }
)


def _resolve_snapshot(
    db: Session,
    *,
    recipient_id: uuid.UUID | None,
    address_id: uuid.UUID | None,
    custom: ShipmentAddressSnapshotInput | None,
) -> tuple[uuid.UUID | None, dict[str, str | None]]:
    if custom is not None:
        return recipient_id, {
            "snap_recipient_name": custom.recipient_name,
            "snap_company_name": custom.company_name,
            "snap_contact_person": custom.contact_person,
            "snap_phone": custom.phone,
            "snap_email": custom.email,
            "snap_address_line": custom.address_line,
            "snap_city": custom.city,
            "snap_district_state": custom.district_state,
            "snap_postal_code": custom.postal_code,
            "snap_country": custom.country,
        }

    if recipient_id is None:
        raise ValidationDomainError(
            "Either a saved recipient or custom recipient address details must be provided"
        )
    rec = db.scalar(
        select(Recipient)
        .options(selectinload(Recipient.addresses))
        .where(Recipient.id == recipient_id)
    )
    if rec is None:
        raise NotFoundError("Recipient not found")

    addr: RecipientAddress | None = None
    if address_id is not None:
        addr = next((a for a in rec.addresses if a.id == address_id), None)
        if addr is None:
            raise NotFoundError("Selected recipient address not found")
    else:
        addr = next((a for a in rec.addresses if a.is_default and not a.is_archived), None)
        if addr is None and rec.addresses:
            addr = rec.addresses[0]

    if addr is None:
        raise ValidationDomainError(
            f"Recipient '{rec.name}' has no saved addresses; select or enter a delivery address"
        )

    return rec.id, {
        "snap_recipient_name": rec.name,
        "snap_company_name": rec.company_name,
        "snap_contact_person": rec.contact_person,
        "snap_phone": rec.phone,
        "snap_email": rec.email,
        "snap_address_line": addr.address_line,
        "snap_city": addr.city,
        "snap_district_state": addr.district_state,
        "snap_postal_code": addr.postal_code,
        "snap_country": addr.country,
    }


def _apply_draft_items(
    db: Session, shipment: Shipment, items_input: list[ShipmentItemInput]
) -> None:
    """Validate and replace line items & selected serials on a Draft shipment."""
    for old_serial in list(shipment.serials):
        db.delete(old_serial)
    for old_item in list(shipment.items):
        db.delete(old_item)
    db.flush()

    seen_items: set[uuid.UUID] = set()
    seen_serials: set[str] = set()

    for line in items_input:
        if line.item_id in seen_items:
            raise ValidationDomainError("Duplicate item line in shipment; combine quantities")
        seen_items.add(line.item_id)

        item = db.get(InventoryItem, line.item_id)
        if item is None or item.is_archived:
            raise NotFoundError(f"Active item {line.item_id} not found")
        if item.item_type not in SHIPPABLE_ITEM_TYPES:
            raise ValidationDomainError(
                f"Item '{item.sku}' has type '{item.item_type}'; only custom modules, "
                "finished devices, and services can be included in shipments"
            )
        validate_quantity_for_item(item, line.quantity)

        # 0 on the price list = no price.
        unit_price = line.unit_price if line.unit_price is not None else item.selling_price or None
        s_item = ShipmentItem(
            shipment_id=shipment.id,
            item_id=item.id,
            quantity=line.quantity,
            unit_cost=item.unit_cost,
            unit_price=unit_price,
            notes=line.notes,
        )
        db.add(s_item)
        db.flush()

        if line.serial_numbers:
            if not item.is_serialized:
                raise ValidationDomainError(
                    f"Item '{item.sku}' is quantity-based and does not take serial numbers"
                )
            if Decimal(len(line.serial_numbers)) != line.quantity:
                raise ValidationDomainError(
                    f"Serialized item '{item.sku}' requires exactly {int(line.quantity)} "
                    f"serial numbers (got {len(line.serial_numbers)})"
                )
            for raw_sn in line.serial_numbers:
                sn = raw_sn.strip()
                if sn in seen_serials:
                    raise ConflictError(f"Duplicate serial number '{sn}' in shipment")
                seen_serials.add(sn)
                su = db.scalar(select(SerialUnit).where(SerialUnit.serial_number == sn))
                if su is None:
                    raise NotFoundError(f"Serial unit '{sn}' not found")
                if su.item_id != item.id:
                    raise ValidationDomainError(f"Serial '{sn}' does not belong to {item.sku}")
                if (
                    su.status != SerialStatus.IN_STOCK.value
                    or su.current_location_id != shipment.source_location_id
                ):
                    raise ConflictError(
                        f"Serial '{sn}' is not available in stock at source location"
                    )
                db.add(
                    ShipmentSerial(
                        shipment_id=shipment.id,
                        shipment_item_id=s_item.id,
                        serial_unit_id=su.id,
                    )
                )


def create_shipment(
    db: Session, payload: ShipmentCreateRequest, *, actor_id: uuid.UUID
) -> ShipmentDetailOut:
    """Create a Draft shipment with historical recipient/address snapshot & barcode."""
    source_loc = (
        get_default_location(db)
        if payload.source_location_id is None
        else db.get(Location, payload.source_location_id)
    )
    if source_loc is None or not source_loc.is_active:
        raise NotFoundError("Active source location not found")
    # Hidden module: head office only (shipments post on the head office).
    assert_location_in_document_branch(source_loc, default_branch_id(db))

    rec_id, snap = _resolve_snapshot(
        db,
        recipient_id=payload.recipient_id,
        address_id=payload.address_id,
        custom=payload.custom_recipient,
    )

    sys_settings = get_system_settings(db)
    shipment_code = next_sequence_codes(db, prefix=sys_settings.shipment_prefix, count=1)[0]

    shipment = Shipment(
        shipment_code=shipment_code,
        recipient_id=rec_id,
        source_location_id=source_loc.id,
        status=ShipmentStatus.DRAFT.value,
        snap_recipient_name=snap["snap_recipient_name"] or "",
        snap_company_name=snap["snap_company_name"],
        snap_contact_person=snap["snap_contact_person"],
        snap_phone=snap["snap_phone"],
        snap_email=snap["snap_email"],
        snap_address_line=snap["snap_address_line"] or "",
        snap_city=snap["snap_city"] or "",
        snap_district_state=snap["snap_district_state"],
        snap_postal_code=snap["snap_postal_code"],
        snap_country=snap["snap_country"] or "",
        origin_address=payload.origin_address.strip(),
        current_location=source_loc.name,
        courier_name=payload.courier_name.strip() if payload.courier_name else None,
        tracking_number=payload.tracking_number.strip() if payload.tracking_number else None,
        shipment_date=payload.shipment_date,
        expected_delivery_date=payload.expected_delivery_date,
        notes=payload.notes,
        created_by=actor_id,
    )
    db.add(shipment)
    db.flush()

    db.add(
        Barcode(
            barcode_value=shipment_code,
            symbology="CODE128",
            entity_type="shipment",
            shipment_id=shipment.id,
            is_active=True,
            created_by=actor_id,
        )
    )

    if payload.items:
        _apply_draft_items(db, shipment, payload.items)

    db.add(
        ShipmentTrackingEvent(
            shipment_id=shipment.id,
            previous_status=None,
            new_status=ShipmentStatus.DRAFT.value,
            location=source_loc.name,
            description="Shipment draft created",
            updated_by=actor_id,
        )
    )
    db.commit()
    db.expire_all()
    return get_shipment_detail(db, shipment.id)


def update_draft_shipment(
    db: Session,
    shipment_id: uuid.UUID,
    payload: ShipmentUpdateDraftRequest,
    *,
    actor_id: uuid.UUID,
) -> ShipmentDetailOut:
    shipment = db.scalar(
        select(Shipment)
        .options(selectinload(Shipment.items), selectinload(Shipment.serials))
        .where(Shipment.id == shipment_id)
        .with_for_update(of=Shipment)
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")
    if shipment.status != ShipmentStatus.DRAFT.value:
        raise ConflictError("Only Draft shipments can be edited")

    if (
        payload.recipient_id is not None
        or payload.address_id is not None
        or payload.custom_recipient is not None
    ):
        rec_id, snap = _resolve_snapshot(
            db,
            recipient_id=payload.recipient_id or shipment.recipient_id,
            address_id=payload.address_id,
            custom=payload.custom_recipient,
        )
        shipment.recipient_id = rec_id
        shipment.snap_recipient_name = snap["snap_recipient_name"] or ""
        shipment.snap_company_name = snap["snap_company_name"]
        shipment.snap_contact_person = snap["snap_contact_person"]
        shipment.snap_phone = snap["snap_phone"]
        shipment.snap_email = snap["snap_email"]
        shipment.snap_address_line = snap["snap_address_line"] or ""
        shipment.snap_city = snap["snap_city"] or ""
        shipment.snap_district_state = snap["snap_district_state"]
        shipment.snap_postal_code = snap["snap_postal_code"]
        shipment.snap_country = snap["snap_country"] or ""

    if payload.origin_address is not None:
        shipment.origin_address = payload.origin_address.strip()
    if payload.courier_name is not None:
        shipment.courier_name = payload.courier_name.strip() or None
    if payload.tracking_number is not None:
        shipment.tracking_number = payload.tracking_number.strip() or None
    if payload.shipment_date is not None:
        shipment.shipment_date = payload.shipment_date
    if payload.expected_delivery_date is not None:
        shipment.expected_delivery_date = payload.expected_delivery_date
    if payload.notes is not None:
        shipment.notes = payload.notes
    if payload.items is not None:
        _apply_draft_items(db, shipment, payload.items)

    record_audit(
        db,
        actor_id=actor_id,
        action="shipment.update_draft",
        entity_type="shipment",
        entity_id=str(shipment.id),
        details={"shipment_code": shipment.shipment_code},
    )
    db.commit()
    db.expire_all()
    return get_shipment_detail(db, shipment.id)


def _journal_branch_id(db: Session, journal_entry_id: uuid.UUID) -> uuid.UUID:
    """Branch of an existing journal (reversals must post on the original's branch)."""
    je = db.get(JournalEntry, journal_entry_id)
    if je is None:
        raise NotFoundError("Journal entry being reversed was not found")
    return je.branch_id


def confirm_shipment(
    db: Session,
    shipment_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    idempotency_key: str | None,
) -> ShipmentDetailOut:
    """Atomically deduct inventory, allocate serials, and move Draft -> Prepared."""
    req_hash = hash_request_payload({"shipment_id": str(shipment_id), "action": "confirm"})
    cached = acquire_idempotency_guard(
        db, scope="shipment_confirm", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return ShipmentDetailOut.model_validate(cached)

    shipment = db.scalar(
        select(Shipment)
        .options(
            selectinload(Shipment.items).selectinload(ShipmentItem.item),
            selectinload(Shipment.serials).selectinload(ShipmentSerial.serial_unit),
            selectinload(Shipment.source_location),
        )
        .where(Shipment.id == shipment_id)
        .with_for_update(of=Shipment)
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")

    validate_shipment_transition(shipment.status, ShipmentStatus.PREPARED)
    if not shipment.items:
        raise ValidationDomainError("Cannot confirm an empty shipment without items")

    # Lock inventory balances for physical items in deterministic sorted item_id order
    for s_item in sorted(shipment.items, key=lambda x: str(x.item_id)):
        if s_item.item.item_type != ItemType.SERVICE.value:
            lock_or_create_balance(
                db, item_id=s_item.item_id, location_id=shipment.source_location_id
            )
    lock_item_costs(db, (s_item.item_id for s_item in shipment.items))

    serials_by_item_line: dict[uuid.UUID, list[ShipmentSerial]] = {}
    for ss in shipment.serials:
        serials_by_item_line.setdefault(ss.shipment_item_id, []).append(ss)

    # Lock all allocated serial units in deterministic order
    serial_ids = sorted([ss.serial_unit_id for ss in shipment.serials], key=str)
    locked_serials: dict[uuid.UUID, SerialUnit] = {}
    if serial_ids:
        for su in db.scalars(
            select(SerialUnit)
            .where(SerialUnit.id.in_(serial_ids))
            .order_by(SerialUnit.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all():
            locked_serials[su.id] = su

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    sni_acc_id = acc_defaults["sni"]
    default_inv_acc_id = acc_defaults["inventory"]

    je_lines: list[JournalLineInput] = []
    total_sni_val = Decimal("0")
    created_movements = []

    # Validate & deduct each shipment item atomically
    for s_item in shipment.items:
        item = s_item.item
        allocated_links = serials_by_item_line.get(s_item.id, [])
        if item.is_serialized:
            if Decimal(len(allocated_links)) != s_item.quantity:
                raise ValidationDomainError(
                    f"Serialized item '{item.sku}' requires {int(s_item.quantity)} selected "
                    f"serial numbers before confirming shipment"
                )
            for link in allocated_links:
                su = locked_serials[link.serial_unit_id]
                if (
                    su.status != SerialStatus.IN_STOCK.value
                    or su.current_location_id != shipment.source_location_id
                ):
                    raise ConflictError(
                        f"Serial '{su.serial_number}' is no longer available in stock"
                    )
                su.status = SerialStatus.RESERVED.value
                su.current_location_id = None

        wh_unit_cost = get_warehouse_unit_cost(
            db, item=item, location_id=shipment.source_location_id
        )
        s_item.unit_cost = wh_unit_cost
        if s_item.unit_price is None:
            s_item.unit_price = item.selling_price or None
        if item.item_type != ItemType.SERVICE.value:
            mv = apply_stock_movement(
                db,
                item=item,
                location_id=shipment.source_location_id,
                quantity_delta=-s_item.quantity,
                movement_type=MovementType.SHIPMENT_OUT,
                performed_by=actor_id,
                source_location_id=shipment.source_location_id,
                reference_type=MovementReferenceType.SHIPMENT,
                reference_id=shipment.shipment_code,
                scanned_barcode=shipment.shipment_code,
                unit_cost=wh_unit_cost,
                total_cost=quantize_cost(-s_item.quantity * wh_unit_cost),
                reason=f"Allocated and deducted for shipment {shipment.shipment_code}",
                lock_already_held=True,
            )
            db.flush()
            created_movements.append(mv)
            line_cogs = quantize_money(s_item.quantity * wh_unit_cost)
            inv_acc_id = (
                item.inventory_account_id
                or shipment.source_location.inventory_account_id
                or default_inv_acc_id
            )
            if line_cogs > Decimal("0") and inv_acc_id is not None:
                je_lines.append(
                    JournalLineInput(
                        account_id=inv_acc_id,
                        debit=Decimal("0"),
                        credit=line_cogs,
                        recipient_id=shipment.recipient_id,
                        location_id=shipment.source_location_id,
                        item_id=item.id,
                        description=f"Shipped {item.sku} on {shipment.shipment_code}",
                    )
                )
                total_sni_val += line_cogs
        elif item.is_recurring:
            from app.services.subscription_service import create_subscription_record

            whole_periods = (
                int(s_item.quantity)
                if s_item.quantity == s_item.quantity.to_integral_value() and s_item.quantity >= 1
                else 1
            )
            create_subscription_record(
                db,
                service_item=item,
                recipient_id=shipment.recipient_id,
                party_name=shipment.snap_company_name or shipment.snap_recipient_name,
                direction="customer",
                reference_label=shipment.shipment_code,
                billing_period_months=item.billing_period_months or 12,
                periods_per_cycle=whole_periods,
                start_date=shipment.shipment_date or date.today(),
                next_renewal_date=None,
                recurring_cost=item.unit_cost,
                recurring_price=s_item.unit_price,
                auto_renew=True,
                notes=s_item.notes or f"Created from shipment {shipment.shipment_code}",
                actor_id=actor_id,
                source_shipment_id=shipment.id,
            )

    total_sni_val = quantize_money(total_sni_val)
    if total_sni_val > Decimal("0") and je_lines and sni_acc_id is not None:
        je_lines.insert(
            0,
            JournalLineInput(
                account_id=sni_acc_id,
                debit=total_sni_val,
                credit=Decimal("0"),
                recipient_id=shipment.recipient_id,
                location_id=shipment.source_location_id,
                description=f"Shipped Not Invoiced ({shipment.shipment_code})",
            ),
        )
        je = create_and_post_journal_entry(
            db,
            entry_date=shipment.shipment_date or date.today(),
            memo=f"Shipment Dispatch Allocation {shipment.shipment_code}",
            lines=je_lines,
            source_type=JournalSourceType.SHIPMENT,
            source_id=str(shipment.id),
            source_reference=shipment.shipment_code,
            actor_id=actor_id,
            # Shipments (hidden module) post on the head office.
            branch_id=default_branch_id(db),
            commit=False,
        )
        shipment.journal_entry_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je.id

    now = datetime.now(UTC)
    shipment.status = ShipmentStatus.PREPARED.value
    shipment.confirmed_by = actor_id
    shipment.confirmed_at = now

    db.add(
        ShipmentTrackingEvent(
            shipment_id=shipment.id,
            previous_status=ShipmentStatus.DRAFT.value,
            new_status=ShipmentStatus.PREPARED.value,
            location=shipment.source_location.name,
            description="Shipment confirmed; inventory deducted and units prepared",
            updated_by=actor_id,
        )
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="shipment.confirm",
        entity_type="shipment",
        entity_id=str(shipment.id),
        details={"shipment_code": shipment.shipment_code},
    )
    db.flush()

    detail = get_shipment_detail(db, shipment.id)
    store_idempotency_result(
        db,
        scope="shipment_confirm",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=json.loads(detail.model_dump_json()),
        actor_id=actor_id,
    )
    db.commit()
    db.expire_all()
    return detail


def dispatch_shipment(
    db: Session,
    shipment_id: uuid.UUID,
    payload: ShipmentDispatchRequest,
    *,
    actor_id: uuid.UUID,
) -> ShipmentDetailOut:
    shipment = db.scalar(
        select(Shipment)
        .options(selectinload(Shipment.serials))
        .where(Shipment.id == shipment_id)
        .with_for_update(of=Shipment)
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")

    prev_status, next_status = validate_shipment_transition(
        shipment.status, ShipmentStatus.DISPATCHED
    )

    if payload.courier_name is not None:
        shipment.courier_name = payload.courier_name.strip() or None
    if payload.tracking_number is not None:
        shipment.tracking_number = payload.tracking_number.strip() or None
    if payload.shipment_date is not None:
        shipment.shipment_date = payload.shipment_date
    elif shipment.shipment_date is None:
        shipment.shipment_date = date.today()
    if payload.location is not None:
        shipment.current_location = payload.location.strip()

    now = datetime.now(UTC)
    shipment.status = next_status.value
    shipment.dispatched_by = actor_id
    shipment.dispatched_at = now

    serial_ids = [ss.serial_unit_id for ss in shipment.serials]
    if serial_ids:
        for su in db.scalars(
            select(SerialUnit).where(SerialUnit.id.in_(serial_ids)).with_for_update()
        ).all():
            su.status = SerialStatus.SHIPPED.value

    db.add(
        ShipmentTrackingEvent(
            shipment_id=shipment.id,
            previous_status=prev_status.value,
            new_status=next_status.value,
            location=shipment.current_location,
            description=payload.description or "Shipment dispatched from warehouse",
            updated_by=actor_id,
        )
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="shipment.dispatch",
        entity_type="shipment",
        entity_id=str(shipment.id),
        details={
            "shipment_code": shipment.shipment_code,
            "courier": shipment.courier_name,
            "tracking_number": shipment.tracking_number,
        },
    )
    db.commit()
    db.expire_all()
    return get_shipment_detail(db, shipment.id)


def update_shipment_status(
    db: Session,
    shipment_id: uuid.UUID,
    payload: ShipmentStatusUpdateRequest,
    *,
    actor_id: uuid.UUID,
) -> ShipmentDetailOut:
    """Advance shipment status along valid lifecycle transitions."""
    if payload.status in {
        ShipmentStatus.PREPARED,
        ShipmentStatus.DISPATCHED,
        ShipmentStatus.CANCELLED,
        ShipmentStatus.RETURNED,
    }:
        raise ValidationDomainError(
            f"Use the dedicated workflow endpoint for transitioning to '{payload.status.value}'"
        )

    shipment = db.scalar(
        select(Shipment)
        .options(selectinload(Shipment.serials))
        .where(Shipment.id == shipment_id)
        .with_for_update(of=Shipment)
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")

    prev_status, next_status = validate_shipment_transition(shipment.status, payload.status)
    shipment.status = next_status.value
    if payload.location:
        shipment.current_location = payload.location.strip()
    if next_status == ShipmentStatus.DELIVERED:
        shipment.actual_delivery_date = payload.actual_delivery_date or date.today()
        serial_ids = [ss.serial_unit_id for ss in shipment.serials]
        if serial_ids:
            for su in db.scalars(
                select(SerialUnit).where(SerialUnit.id.in_(serial_ids)).with_for_update()
            ).all():
                su.status = SerialStatus.DELIVERED.value

    db.add(
        ShipmentTrackingEvent(
            shipment_id=shipment.id,
            previous_status=prev_status.value,
            new_status=next_status.value,
            location=payload.location.strip() if payload.location else shipment.current_location,
            description=payload.description or f"Status updated to {next_status.value}",
            updated_by=actor_id,
        )
    )
    db.commit()
    db.expire_all()
    return get_shipment_detail(db, shipment.id)


def add_tracking_update(
    db: Session,
    shipment_id: uuid.UUID,
    payload: ShipmentTrackingAddRequest,
    *,
    actor_id: uuid.UUID,
) -> ShipmentDetailOut:
    """Record manual location/checkpoint tracking update without changing status."""
    shipment = db.get(Shipment, shipment_id)
    if shipment is None:
        raise NotFoundError("Shipment not found")
    if shipment.status in {ShipmentStatus.DRAFT.value, ShipmentStatus.CANCELLED.value}:
        raise ValidationDomainError(
            f"Cannot add tracking checkpoints to a '{shipment.status}' shipment"
        )

    shipment.current_location = payload.location.strip()
    db.add(
        ShipmentTrackingEvent(
            shipment_id=shipment.id,
            previous_status=shipment.status,
            new_status=shipment.status,
            location=payload.location.strip(),
            description=payload.description.strip(),
            updated_by=actor_id,
        )
    )
    db.commit()
    db.expire_all()
    return get_shipment_detail(db, shipment.id)


def cancel_shipment(
    db: Session,
    shipment_id: uuid.UUID,
    payload: ShipmentCancelRequest,
    *,
    actor_id: uuid.UUID,
) -> ShipmentDetailOut:
    """Cancel Draft (no stock impact) or Prepared shipment (reverses deducted stock)."""
    shipment = db.scalar(
        select(Shipment)
        .options(
            selectinload(Shipment.items).selectinload(ShipmentItem.item),
            selectinload(Shipment.serials),
        )
        .where(Shipment.id == shipment_id)
        .with_for_update(of=Shipment)
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")

    if shipment.invoice_id is not None:
        raise ConflictError(
            "Cannot cancel a shipment linked to a Sales Invoice; reverse the invoice first."
        )

    prev_status, next_status = validate_shipment_transition(
        shipment.status, ShipmentStatus.CANCELLED
    )

    if prev_status == ShipmentStatus.PREPARED:
        from app.models.service_subscription import ServiceSubscription

        db.execute(
            delete(ServiceSubscription).where(
                ServiceSubscription.source_shipment_id == shipment.id,
                ServiceSubscription.renewal_count == 0,
            )
        )
        bootstrap_accounting_defaults(db)
        acc_defaults = get_settings_for_account_resolution(db)
        sni_acc_id = acc_defaults["sni"]
        default_inv_acc_id = acc_defaults["inventory"]
        rev_je_lines: list[JournalLineInput] = []
        rev_sni_total = Decimal("0")
        restored: list[StockMovement] = []
        stock_lines = [
            s_item
            for s_item in sorted(shipment.items, key=lambda x: str(x.item_id))
            if s_item.item.item_type != ItemType.SERVICE.value
        ]
        for s_item in stock_lines:
            lock_or_create_balance(
                db, item_id=s_item.item_id, location_id=shipment.source_location_id
            )
        lock_item_costs(db, (s_item.item_id for s_item in stock_lines))

        for s_item in stock_lines:
            eff_cogs = (
                s_item.unit_cost if s_item.unit_cost is not None else s_item.item.unit_cost
            )
            line_cogs = quantize_money(s_item.quantity * eff_cogs)
            movement = apply_stock_movement(
                db,
                item=s_item.item,
                location_id=shipment.source_location_id,
                quantity_delta=s_item.quantity,
                movement_type=MovementType.REVERSAL,
                performed_by=actor_id,
                reference_type=MovementReferenceType.REVERSAL,
                reference_id=shipment.shipment_code,
                unit_cost=eff_cogs,
                total_cost=quantize_cost(s_item.quantity * eff_cogs),
                reason=f"Cancelled prepared shipment {shipment.shipment_code}: {payload.reason}",
                lock_already_held=True,
            )
            restored.append(movement)
            inv_acc_id = (
                s_item.item.inventory_account_id
                or shipment.source_location.inventory_account_id
                or default_inv_acc_id
            )
            if line_cogs > Decimal("0") and inv_acc_id is not None:
                rev_je_lines.append(
                    JournalLineInput(
                        account_id=inv_acc_id,
                        debit=line_cogs,
                        credit=Decimal("0"),
                        recipient_id=shipment.recipient_id,
                        location_id=shipment.source_location_id,
                        item_id=s_item.item_id,
                        description=f"Restore inventory for cancelled {shipment.shipment_code}",
                    )
                )
                rev_sni_total += line_cogs

        if (
            shipment.journal_entry_id is not None
            and rev_sni_total > Decimal("0")
            and sni_acc_id is not None
        ):
            rev_je_lines.append(
                JournalLineInput(
                    account_id=sni_acc_id,
                    debit=Decimal("0"),
                    credit=quantize_money(rev_sni_total),
                    recipient_id=shipment.recipient_id,
                    location_id=shipment.source_location_id,
                    description=f"Reverse Shipped Not Invoiced ({shipment.shipment_code})",
                )
            )
            rev_je = create_and_post_journal_entry(
                db,
                entry_date=date.today(),
                memo=f"Reverse Shipment {shipment.shipment_code}: {payload.reason}",
                lines=rev_je_lines,
                source_type=JournalSourceType.REVERSAL,
                source_id=str(shipment.id),
                source_reference=shipment.shipment_code,
                reversed_entry_id=shipment.journal_entry_id,
                actor_id=actor_id,
                branch_id=_journal_branch_id(db, shipment.journal_entry_id),
                commit=False,
            )
            for movement in restored:
                movement.journal_entry_id = rev_je.id
            orig_je = db.get(JournalEntry, shipment.journal_entry_id)
            if orig_je is not None:
                orig_je.status = JournalStatus.REVERSED.value

        serial_ids = sorted([ss.serial_unit_id for ss in shipment.serials], key=str)
        if serial_ids:
            for su in db.scalars(
                select(SerialUnit)
                .where(SerialUnit.id.in_(serial_ids))
                .order_by(SerialUnit.id.asc())
                .with_for_update()
            ).all():
                su.status = SerialStatus.IN_STOCK.value
                su.current_location_id = shipment.source_location_id

    shipment.status = next_status.value
    db.add(
        ShipmentTrackingEvent(
            shipment_id=shipment.id,
            previous_status=prev_status.value,
            new_status=next_status.value,
            location=shipment.current_location,
            description=f"Cancelled: {payload.reason}",
            updated_by=actor_id,
        )
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="shipment.cancel",
        entity_type="shipment",
        entity_id=str(shipment.id),
        details={
            "shipment_code": shipment.shipment_code,
            "previous_status": prev_status.value,
            "reason": payload.reason,
        },
    )
    db.commit()
    db.expire_all()
    return get_shipment_detail(db, shipment.id)


def delete_draft_shipment(
    db: Session,
    shipment_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
) -> None:
    """Delete a draft shipment that has never confirmed or deducted stock."""
    shipment = db.scalar(
        select(Shipment).where(Shipment.id == shipment_id).with_for_update()
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")
    if shipment.status != ShipmentStatus.DRAFT.value:
        raise ConflictError(
            "Only draft shipments can be deleted; cancel prepared shipments instead."
        )
    code = shipment.shipment_code
    db.delete(shipment)
    record_audit(
        db,
        actor_id=actor_id,
        action="shipment.delete",
        entity_type="shipment",
        entity_id=str(shipment_id),
        details={"shipment_code": code},
    )
    db.commit()


def process_shipment_return(
    db: Session,
    shipment_id: uuid.UUID,
    payload: ShipmentReturnCreateRequest,
    *,
    actor_id: uuid.UUID,
) -> ShipmentDetailOut:
    """Register returned items into quarantine/inspection; never auto-release to available stock."""
    shipment = db.scalar(
        select(Shipment)
        .options(
            selectinload(Shipment.items).selectinload(ShipmentItem.item),
            selectinload(Shipment.serials).selectinload(ShipmentSerial.serial_unit),
            selectinload(Shipment.returns).selectinload(ShipmentReturn.items),
        )
        .where(Shipment.id == shipment_id)
        .with_for_update(of=Shipment)
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")

    allowed_return_from = {
        ShipmentStatus.DELIVERED.value,
        ShipmentStatus.DELIVERY_FAILED.value,
        ShipmentStatus.RETURNED.value,
    }
    if shipment.status not in allowed_return_from:
        raise ValidationDomainError(
            f"Cannot register a return for shipment in '{shipment.status}' status"
        )

    shipped_by_item = {si.item_id: si for si in shipment.items}
    shipped_serial_map = {
        ss.serial_unit.serial_number: ss.serial_unit for ss in shipment.serials
    }

    already_returned_qty: dict[uuid.UUID, Decimal] = {}
    already_returned_serials: set[uuid.UUID] = set()
    for ret in shipment.returns:
        for ri in ret.items:
            already_returned_qty[ri.item_id] = (
                already_returned_qty.get(ri.item_id, Decimal("0")) + ri.quantity
            )
            if ri.serial_unit_id:
                already_returned_serials.add(ri.serial_unit_id)

    return_code = next_sequence_codes(db, prefix="QST-RET", count=1)[0]
    ret_header = ShipmentReturn(
        shipment_id=shipment.id,
        return_code=return_code,
        reason=payload.reason.strip(),
        notes=payload.notes,
        processed_by=actor_id,
    )
    db.add(ret_header)
    db.flush()

    for line in payload.items:
        si = shipped_by_item.get(line.item_id)
        if si is None:
            raise ValidationDomainError("Returned item was not part of this shipment")
        if si.item.item_type == ItemType.SERVICE.value:
            raise ValidationDomainError(
                f"Service item '{si.item.sku}' cannot be returned to warehouse quarantine"
            )
        validate_quantity_for_item(si.item, line.quantity)

        prior = already_returned_qty.get(line.item_id, Decimal("0"))
        if prior + line.quantity > si.quantity:
            raise ConflictError(
                f"Returned quantity exceeds shipped quantity for {si.item.sku}"
            )
        already_returned_qty[line.item_id] = prior + line.quantity

        su: SerialUnit | None = None
        if si.item.is_serialized or line.serial_number:
            if not line.serial_number:
                raise ValidationDomainError(
                    f"Serial number is required when returning serialized item {si.item.sku}"
                )
            if line.quantity != Decimal("1"):
                raise ValidationDomainError("Serialized return lines must have quantity 1")
            su = shipped_serial_map.get(line.serial_number.strip())
            if su is None:
                raise ValidationDomainError(
                    f"Serial '{line.serial_number}' was not shipped in {shipment.shipment_code}"
                )
            if su.id in already_returned_serials:
                raise ConflictError(
                    f"Serial '{su.serial_number}' was already recorded in a previous return"
                )
            already_returned_serials.add(su.id)
            su.status = SerialStatus.RETURNED_PENDING.value
            su.current_location_id = None

        # Place returned units into quarantine (NEVER directly into available stock!)
        bal = lock_or_create_balance(
            db, item_id=si.item_id, location_id=shipment.source_location_id
        )
        bal.quantity_quarantined += line.quantity

        db.add(
            ShipmentReturnItem(
                shipment_return_id=ret_header.id,
                item_id=si.item_id,
                serial_unit_id=su.id if su else None,
                quantity=line.quantity,
                condition=line.condition.value,
                disposition_status=ReturnDisposition.PENDING_RELEASE.value,
                notes=line.notes,
            )
        )

    prev_status = shipment.status
    shipment.status = ShipmentStatus.RETURNED.value
    db.add(
        ShipmentTrackingEvent(
            shipment_id=shipment.id,
            previous_status=prev_status,
            new_status=ShipmentStatus.RETURNED.value,
            location=shipment.current_location,
            description=f"Return {return_code} logged ({payload.reason.strip()})",
            updated_by=actor_id,
        )
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="shipment.return",
        entity_type="shipment",
        entity_id=str(shipment.id),
        details={"shipment_code": shipment.shipment_code, "return_code": return_code},
    )
    db.commit()
    db.expire_all()
    return get_shipment_detail(db, shipment.id)


def release_returned_item(
    db: Session,
    shipment_id: uuid.UUID,
    return_item_id: uuid.UUID,
    payload: ShipmentReturnReleaseRequest,
    *,
    actor_id: uuid.UUID,
) -> ShipmentDetailOut:
    """Authorized inspection disposition: release good items or quarantine defects."""
    ret_item = db.scalar(
        select(ShipmentReturnItem)
        .options(
            selectinload(ShipmentReturnItem.shipment_return),
            selectinload(ShipmentReturnItem.item),
            selectinload(ShipmentReturnItem.serial_unit),
        )
        .where(ShipmentReturnItem.id == return_item_id)
        .with_for_update(of=ShipmentReturnItem)
    )
    if ret_item is None or ret_item.shipment_return.shipment_id != shipment_id:
        raise NotFoundError("Shipment return item not found")
    if ret_item.disposition_status != ReturnDisposition.PENDING_RELEASE.value:
        raise ConflictError(
            f"Return item has already been dispositioned as '{ret_item.disposition_status}'"
        )

    shipment = db.get(Shipment, shipment_id)
    if shipment is None:
        raise NotFoundError("Shipment not found")

    target_loc = (
        db.get(Location, payload.location_id)
        if payload.location_id
        else db.get(Location, shipment.source_location_id)
    )
    if target_loc is None or not target_loc.is_active:
        raise NotFoundError("Target active storage location not found")
    # Hidden module: head office only (shipments post on the head office).
    assert_location_in_document_branch(target_loc, default_branch_id(db))

    # Release quarantine count from source location first
    quar_bal = lock_or_create_balance(
        db, item_id=ret_item.item_id, location_id=shipment.source_location_id
    )
    quar_bal.quantity_quarantined = max(
        Decimal("0"), quar_bal.quantity_quarantined - ret_item.quantity
    )

    if payload.action == "release_to_stock":
        if ret_item.condition in {
            ReturnCondition.DAMAGED.value,
            ReturnCondition.DEFECTIVE.value,
        }:
            raise ValidationDomainError(
                f"Cannot release '{ret_item.condition}' item into available stock"
            )
        orig_line_cost = db.scalar(
            select(ShipmentItem.unit_cost).where(
                ShipmentItem.shipment_id == shipment_id,
                ShipmentItem.item_id == ret_item.item_id,
            )
        )
        restore_cost = (
            quantize_cost(orig_line_cost)
            if orig_line_cost is not None
            else quantize_cost(ret_item.item.unit_cost)
        )
        if ret_item.item.item_type != ItemType.SERVICE.value:
            update_weighted_average_cost(
                db,
                item=ret_item.item,
                added_qty=ret_item.quantity,
                incoming_unit_cost=restore_cost,
                location_id=target_loc.id,
            )
        mv = apply_stock_movement(
            db,
            item=ret_item.item,
            location_id=target_loc.id,
            quantity_delta=ret_item.quantity,
            movement_type=MovementType.RETURN_TO_STOCK,
            performed_by=actor_id,
            dest_location_id=target_loc.id,
            reference_type=MovementReferenceType.SHIPMENT_RETURN,
            reference_id=ret_item.shipment_return.return_code,
            scanned_barcode=(
                ret_item.serial_unit.serial_number if ret_item.serial_unit else None
            ),
            unit_cost=restore_cost,
            total_cost=quantize_cost(ret_item.quantity * restore_cost),
            reason=payload.notes or f"Released from return {ret_item.shipment_return.return_code}",
        )
        ret_item.disposition_status = ReturnDisposition.RELEASED_TO_STOCK.value
        if ret_item.serial_unit is not None:
            ret_item.serial_unit.status = SerialStatus.IN_STOCK.value
            ret_item.serial_unit.current_location_id = target_loc.id

        # Keep GL aligned if physical stock returned to warehouse
        restore_val = quantize_money(ret_item.quantity * restore_cost)
        if ret_item.item.item_type != ItemType.SERVICE.value and restore_val > Decimal("0"):
            bootstrap_accounting_defaults(db)
            acc_defaults = get_settings_for_account_resolution(db)
            inv_acc_id = (
                ret_item.item.inventory_account_id
                or target_loc.inventory_account_id
                or acc_defaults["inventory"]
            )
            credit_acc = (
                acc_defaults["cogs"]
                if shipment.invoice_id is not None
                else acc_defaults["sni"]
            )
            if inv_acc_id is not None and credit_acc is not None:
                je = create_and_post_journal_entry(
                    db,
                    entry_date=date.today(),
                    memo=f"Shipment Return Stock Release {ret_item.shipment_return.return_code}",
                    lines=[
                        JournalLineInput(
                            account_id=inv_acc_id,
                            debit=restore_val,
                            credit=Decimal("0"),
                            recipient_id=shipment.recipient_id,
                            location_id=target_loc.id,
                            item_id=ret_item.item_id,
                            description=f"Restock {ret_item.item.sku}",
                        ),
                        JournalLineInput(
                            account_id=credit_acc,
                            debit=Decimal("0"),
                            credit=restore_val,
                            recipient_id=shipment.recipient_id,
                            location_id=target_loc.id,
                            item_id=ret_item.item_id,
                            description=f"Release from {shipment.shipment_code}",
                        ),
                    ],
                    source_type=JournalSourceType.SHIPMENT,
                    source_id=str(ret_item.id),
                    source_reference=ret_item.shipment_return.return_code,
                    actor_id=actor_id,
                    # Shipments (hidden module) post on the head office.
                    branch_id=default_branch_id(db),
                    commit=False,
                )
                mv.journal_entry_id = je.id
    elif payload.action == "quarantine_defect":
        quar_bal.quantity_quarantined += ret_item.quantity
        ret_item.disposition_status = ReturnDisposition.QUARANTINED_DEFECT.value
        if ret_item.serial_unit is not None:
            ret_item.serial_unit.status = SerialStatus.DAMAGED.value
            ret_item.serial_unit.current_location_id = None
    else:
        ret_item.disposition_status = ReturnDisposition.SCRAPPED.value
        if ret_item.serial_unit is not None:
            ret_item.serial_unit.status = SerialStatus.SCRAPPED.value
            ret_item.serial_unit.current_location_id = None

    ret_item.inspected_by = actor_id
    ret_item.inspected_at = datetime.now(UTC)
    if payload.notes:
        ret_item.notes = payload.notes

    record_audit(
        db,
        actor_id=actor_id,
        action="shipment.return_release",
        entity_type="shipment_return_item",
        entity_id=str(ret_item.id),
        details={
            "return_code": ret_item.shipment_return.return_code,
            "action": payload.action,
            "condition": ret_item.condition,
        },
    )
    db.commit()
    return get_shipment_detail(db, shipment_id)


def scan_for_shipment(
    db: Session, code: str, *, can_read_shipments: bool = True
) -> ShipmentScanResolveResponse:
    """Resolve barcode for shipment preparation OR direct shipment barcode inspection. A shipment
    the caller may not read is an unknown code."""
    from app.services.barcode_service import extract_qr_lookup_candidates, find_scan

    clean = code.replace("\x00", "").strip()
    match = find_scan(db, clean)

    unknown = ShipmentScanResolveResponse(
        scan_kind="unknown",
        barcode_value=clean,
        eligible_for_shipment=False,
        message=(
            match.message
            if match.status == "invalid" and match.message is not None
            else f"Unknown barcode '{clean}'"
        ),
    )

    if match.shipment_id is not None:
        if not can_read_shipments:
            return unknown
        detail = get_shipment_detail(db, match.shipment_id)
        return ShipmentScanResolveResponse(
            scan_kind="shipment",
            barcode_value=match.code,
            eligible_for_shipment=False,
            message=f"Shipment {detail.shipment_code} ({detail.status})",
            shipment=detail,
        )

    # A shipment whose barcode was deleted is still found by its code, also inside a QR text.
    direct_shipment = None
    if match.item_id is None and can_read_shipments:
        codes = {c.lower() for c in (clean, *extract_qr_lookup_candidates(clean))}
        direct_shipment = db.scalar(
            select(Shipment)
            .where(func.lower(Shipment.shipment_code).in_(codes))
            .order_by(Shipment.shipment_code)
            .limit(1)
        )
    if direct_shipment is not None:
        detail = get_shipment_detail(db, direct_shipment.id)
        return ShipmentScanResolveResponse(
            scan_kind="shipment",
            barcode_value=direct_shipment.shipment_code,
            eligible_for_shipment=False,
            message=f"Shipment {detail.shipment_code} ({detail.status})",
            shipment=detail,
        )

    su: SerialUnit | None = None
    if match.serial_unit_id is not None:
        su = db.get(SerialUnit, match.serial_unit_id)
    if su is not None:
        item = db.get(InventoryItem, su.item_id)
        if item is None:
            raise NotFoundError("Item not found")
        eligible = (
            item.item_type in SHIPPABLE_ITEM_TYPES
            and su.status == SerialStatus.IN_STOCK.value
        )
        msg = (
            "Ready to add to shipment"
            if eligible
            else f"Serial {su.serial_number} is not available for shipment (status: {su.status})"
        )
        return ShipmentScanResolveResponse(
            scan_kind="serial_unit",
            barcode_value=su.serial_number,
            eligible_for_shipment=eligible,
            message=msg,
            item_id=item.id,
            item_sku=item.sku,
            item_name=item.name,
            item_type=item.item_type,
            is_serialized=item.is_serialized,
            serial_number=su.serial_number,
            available_quantity=Decimal("1") if eligible else Decimal("0"),
            quantity=Decimal("1"),
        )

    item_match: InventoryItem | None = None
    if match.item_id is not None:
        item_match = db.get(InventoryItem, match.item_id)
    if item_match is not None:
        avail_sum = db.scalar(
            select(
                func.coalesce(
                    func.sum(
                        InventoryBalance.quantity_on_hand - InventoryBalance.quantity_reserved
                    ),
                    0,
                )
            ).where(InventoryBalance.item_id == item_match.id)
        )
        avail = Decimal(avail_sum or 0)
        is_service = item_match.item_type == ItemType.SERVICE.value
        eligible = is_service or (
            item_match.item_type in SHIPPABLE_ITEM_TYPES and avail > Decimal("0")
        )
        msg = (
            ("Service ready to add to order" if is_service else "Available for shipment")
            if eligible
            else (
                "Only goods, custom modules, finished devices, and services can be included"
                if item_match.item_type not in SHIPPABLE_ITEM_TYPES
                else "No stock available"
            )
        )
        return ShipmentScanResolveResponse(
            scan_kind="item",
            barcode_value=clean,
            eligible_for_shipment=eligible,
            message=msg,
            item_id=item_match.id,
            item_sku=item_match.sku,
            item_name=item_match.name,
            item_type=item_match.item_type,
            is_serialized=item_match.is_serialized,
            available_quantity=avail,
            quantity=quantize_cost(match.quantity * match.unit_factor),
        )

    return unknown


def list_shipments(
    db: Session,
    *,
    search: str | None = None,
    status_filter: str | None = None,
    recipient_id: uuid.UUID | None = None,
    courier: str | None = None,
    item_type: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[ShipmentSummaryOut]:
    stmt = (
        select(Shipment)
        .options(
            selectinload(Shipment.source_location),
            selectinload(Shipment.items).selectinload(ShipmentItem.item),
        )
        .order_by(Shipment.created_at.desc())
    )
    if status_filter:
        stmt = stmt.where(Shipment.status == status_filter)
    if recipient_id is not None:
        stmt = stmt.where(Shipment.recipient_id == recipient_id)
    if courier and courier.strip():
        stmt = stmt.where(Shipment.courier_name.ilike(f"%{courier.strip()}%"))
    if date_from is not None:
        stmt = stmt.where(Shipment.shipment_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Shipment.shipment_date <= date_to)
    if search and search.strip():
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            Shipment.shipment_code.ilike(term)
            | Shipment.snap_recipient_name.ilike(term)
            | Shipment.snap_company_name.ilike(term)
            | Shipment.tracking_number.ilike(term)
        )

    shipments = db.scalars(stmt).all()
    results: list[ShipmentSummaryOut] = []
    for sh in shipments:
        if item_type and not any(si.item.item_type == item_type for si in sh.items):
            continue
        total_qty = sum((si.quantity for si in sh.items), Decimal("0"))
        cogs_values = [
            si.quantity * si.unit_cost for si in sh.items if si.unit_cost is not None
        ]
        price_values = [
            si.quantity * si.unit_price for si in sh.items if si.unit_price is not None
        ]
        total_cogs = quantize_cost(sum(cogs_values, Decimal("0"))) if cogs_values else None
        total_price = quantize_cost(sum(price_values, Decimal("0"))) if price_values else None
        results.append(
            ShipmentSummaryOut(
                id=sh.id,
                shipment_code=sh.shipment_code,
                recipient_id=sh.recipient_id,
                source_location_id=sh.source_location_id,
                source_location_code=sh.source_location.code,
                status=sh.status,
                snap_recipient_name=sh.snap_recipient_name,
                snap_company_name=sh.snap_company_name,
                snap_city=sh.snap_city,
                snap_country=sh.snap_country,
                courier_name=sh.courier_name,
                tracking_number=sh.tracking_number,
                current_location=sh.current_location,
                shipment_date=sh.shipment_date,
                expected_delivery_date=sh.expected_delivery_date,
                actual_delivery_date=sh.actual_delivery_date,
                total_quantity=total_qty,
                total_cogs=total_cogs,
                total_price=total_price,
                journal_entry_id=sh.journal_entry_id,
                invoice_id=sh.invoice_id,
                created_at=sh.created_at,
            )
        )
    return results


def get_shipment_detail(db: Session, shipment_id: uuid.UUID) -> ShipmentDetailOut:
    sh = db.scalar(
        select(Shipment)
        .options(
            selectinload(Shipment.source_location),
            selectinload(Shipment.items).selectinload(ShipmentItem.item),
            selectinload(Shipment.serials)
            .selectinload(ShipmentSerial.serial_unit)
            .selectinload(SerialUnit.batch),
            selectinload(Shipment.tracking_events),
            selectinload(Shipment.returns)
            .selectinload(ShipmentReturn.items)
            .selectinload(ShipmentReturnItem.item),
            selectinload(Shipment.returns)
            .selectinload(ShipmentReturn.items)
            .selectinload(ShipmentReturnItem.serial_unit),
        )
        .where(Shipment.id == shipment_id)
    )
    if sh is None:
        raise NotFoundError("Shipment not found")

    users = {u.id: u.username for u in db.scalars(select(User)).all()}

    serials_by_line: dict[uuid.UUID, list[ShipmentSerialOut]] = {}
    for ss in sh.serials:
        su = ss.serial_unit
        serials_by_line.setdefault(ss.shipment_item_id, []).append(
            ShipmentSerialOut(
                serial_unit_id=su.id,
                serial_number=su.serial_number,
                barcode_value=su.serial_number,
                batch_code=su.batch.batch_code if su.batch else None,
                status=su.status,
            )
        )

    total_qty = sum((si.quantity for si in sh.items), Decimal("0"))
    cogs_values = [
        si.quantity * si.unit_cost for si in sh.items if si.unit_cost is not None
    ]
    price_values = [
        si.quantity * si.unit_price for si in sh.items if si.unit_price is not None
    ]
    total_cogs = quantize_cost(sum(cogs_values, Decimal("0"))) if cogs_values else None
    total_price = quantize_cost(sum(price_values, Decimal("0"))) if price_values else None
    return ShipmentDetailOut(
        id=sh.id,
        shipment_code=sh.shipment_code,
        recipient_id=sh.recipient_id,
        source_location_id=sh.source_location_id,
        source_location_code=sh.source_location.code,
        status=sh.status,
        snap_recipient_name=sh.snap_recipient_name,
        snap_company_name=sh.snap_company_name,
        snap_contact_person=sh.snap_contact_person,
        snap_phone=sh.snap_phone,
        snap_email=sh.snap_email,
        snap_address_line=sh.snap_address_line,
        snap_city=sh.snap_city,
        snap_district_state=sh.snap_district_state,
        snap_postal_code=sh.snap_postal_code,
        snap_country=sh.snap_country,
        origin_address=sh.origin_address,
        current_location=sh.current_location,
        courier_name=sh.courier_name,
        tracking_number=sh.tracking_number,
        shipment_date=sh.shipment_date,
        expected_delivery_date=sh.expected_delivery_date,
        actual_delivery_date=sh.actual_delivery_date,
        notes=sh.notes,
        total_quantity=total_qty,
        total_cogs=total_cogs,
        total_price=total_price,
        journal_entry_id=sh.journal_entry_id,
        invoice_id=sh.invoice_id,
        created_by=sh.created_by,
        confirmed_by=sh.confirmed_by,
        confirmed_at=sh.confirmed_at,
        dispatched_by=sh.dispatched_by,
        dispatched_at=sh.dispatched_at,
        created_at=sh.created_at,
        items=[
            ShipmentItemOut(
                id=si.id,
                item_id=si.item_id,
                item_sku=si.item.sku,
                item_name=si.item.name,
                item_type=si.item.item_type,
                unit_of_measure=si.item.unit_of_measure,
                is_serialized=si.item.is_serialized,
                quantity=si.quantity,
                unit_cost=si.unit_cost,
                unit_price=si.unit_price,
                line_total=(
                    quantize_cost(si.quantity * si.unit_price)
                    if si.unit_price is not None
                    else None
                ),
                notes=si.notes,
                serials=sorted(
                    serials_by_line.get(si.id, []), key=lambda s: s.serial_number
                ),
            )
            for si in sh.items
        ],
        tracking_events=[
            ShipmentTrackingEventOut(
                id=ev.id,
                previous_status=ev.previous_status,
                new_status=ev.new_status,
                location=ev.location,
                description=ev.description,
                updated_by=ev.updated_by,
                updated_by_username=users.get(ev.updated_by, "unknown"),
                created_at=ev.created_at,
            )
            for ev in sh.tracking_events
        ],
        returns=[
            ShipmentReturnOut(
                id=ret.id,
                shipment_id=ret.shipment_id,
                return_code=ret.return_code,
                reason=ret.reason,
                notes=ret.notes,
                processed_by=ret.processed_by,
                created_at=ret.created_at,
                items=[
                    ShipmentReturnItemOut(
                        id=ri.id,
                        item_id=ri.item_id,
                        item_sku=ri.item.sku,
                        item_name=ri.item.name,
                        serial_unit_id=ri.serial_unit_id,
                        serial_number=(
                            ri.serial_unit.serial_number if ri.serial_unit else None
                        ),
                        quantity=ri.quantity,
                        condition=ri.condition,
                        disposition_status=ri.disposition_status,
                        inspected_by=ri.inspected_by,
                        inspected_at=ri.inspected_at,
                        notes=ri.notes,
                    )
                    for ri in ret.items
                ],
            )
            for ret in sh.returns
        ],
    )


def get_shipment_label_data(db: Session, shipment_id: uuid.UUID) -> ShipmentLabelDataOut:
    sh = db.get(Shipment, shipment_id)
    if sh is None:
        raise NotFoundError("Shipment not found")

    sys_settings = get_system_settings(db)
    addr_parts = [
        sh.snap_address_line,
        sh.snap_city,
        sh.snap_district_state,
        sh.snap_postal_code,
        sh.snap_country,
    ]
    full_addr = ", ".join(p for p in addr_parts if p)

    return ShipmentLabelDataOut(
        company_name=sys_settings.company_name,
        shipment_code=sh.shipment_code,
        recipient_name=sh.snap_recipient_name,
        company_name_recipient=sh.snap_company_name,
        delivery_address=full_addr,
        contact_number=sh.snap_phone,
        courier_name=sh.courier_name,
        tracking_number=sh.tracking_number,
        shipment_barcode=sh.shipment_code,
    )
