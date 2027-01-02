"""Transactional inventory ledger, balance projection, and reconciliation service."""

import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import (
    and_,
    bindparam,
    case,
    cast,
    column,
    delete,
    func,
    literal,
    null,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.sql import in_array
from app.domain.barcodes import (
    ScaleFormat,
    clean_scan,
    is_gtin,
    same_code_texts,
    scale_format_of,
    scale_formats,
    scan_key,
)
from app.domain.batches import Part
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    BatchEntryType,
    ItemType,
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    NegativeStockPolicy,
    SerialStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.stock_rules import NEGATIVE_STOCK_TYPES
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.auth import User
from app.models.barcode import Barcode
from app.models.batch import BatchBalance, ItemBatch, StockBatchEntry
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import SerialUnit
from app.models.settings import SystemSetting
from app.models.stock_rules import StockCostSettlement
from app.schemas.accounting import JournalLineInput
from app.schemas.batches import BatchIn, BatchQuantityOut
from app.schemas.inventory import (
    AdjustStockRequest,
    BalanceOut,
    BatchDiscrepancy,
    ReceiveStockRequest,
    ReconciliationDiscrepancy,
    ReconciliationResponse,
    StockMovementOut,
    StockValueCheck,
    TransferStockRequest,
)
from app.services import batch_service
from app.services.accounting_service import (
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
    validate_adjustment_offset_account,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_location_in_scope,
    default_location_for_branch,
    location_branch_id,
)
from app.services.expired_stock import expired_stmt
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.sorting import order_by_sort
from app.services.stock_count_guard import assert_not_being_counted

RAW_REVERSAL_BLOCKED_TYPES = frozenset(
    {
        MovementType.ASSEMBLY_CONSUMPTION.value,
        MovementType.ASSEMBLY_OUTPUT.value,
        MovementType.SHIPMENT_OUT.value,
        MovementType.PURCHASE_RETURN_OUT.value,
        MovementType.SALES_OUT.value,
        MovementType.REVERSAL.value,
        # One leg alone would leave the goods in two places or in none.
        MovementType.TRANSFER_OUT.value,
        MovementType.TRANSFER_IN.value,
        MovementType.TRANSFER_SHORTFALL.value,
    }
)

DELETE_BLOCKED_MOVEMENT_TYPES = frozenset(
    {
        MovementType.ASSEMBLY_CONSUMPTION.value,
        MovementType.ASSEMBLY_OUTPUT.value,
        MovementType.SHIPMENT_OUT.value,
        MovementType.PURCHASE_RETURN_OUT.value,
        MovementType.SALES_OUT.value,
        MovementType.DISASSEMBLY_OUT.value,
        MovementType.DISASSEMBLY_RECOVERY.value,
        MovementType.RETURN_TO_STOCK.value,
        MovementType.DEFECT_SCRAP.value,
        MovementType.REVERSAL.value,
        MovementType.TRANSFER_OUT.value,
        MovementType.TRANSFER_IN.value,
        MovementType.TRANSFER_SHORTFALL.value,
    }
)


ROUNDING_STEP = Decimal("0.0001")
# Numbers of opening stock imports, also the reference of their movements.
OPENING_STOCK_PREFIX = "OPEN-STK"


def quantize_cost(value: Decimal) -> Decimal:
    """Round cost/value deterministically to 4 decimal places."""
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def get_warehouse_unit_cost(
    db: Session, *, item: InventoryItem, location_id: uuid.UUID
) -> Decimal:
    """Return warehouse-specific moving WAC (fallback to item reference cost)."""
    bal = db.scalar(
        select(InventoryBalance).where(
            InventoryBalance.item_id == item.id,
            InventoryBalance.location_id == location_id,
        )
    )
    if bal is not None and (bal.quantity_on_hand > Decimal("0") or bal.unit_cost > Decimal("0")):
        return quantize_cost(bal.unit_cost)
    return quantize_cost(item.unit_cost)


def sync_item_blended_unit_cost(db: Session, item: InventoryItem) -> Decimal:
    """Keep item.unit_cost aligned as blended WAC across warehouses with stock > 0."""
    sync_blended_unit_costs(db, [item])
    return item.unit_cost


def sync_blended_unit_costs(db: Session, items: Collection[InventoryItem]) -> None:
    """``sync_item_blended_unit_cost`` for many items in one query."""
    stocked = [i for i in items if i.item_type != ItemType.SERVICE.value]
    if not stocked:
        return
    rows: dict[uuid.UUID, list[tuple[Decimal, Decimal]]] = {}
    for item_id, quantity, cost in db.execute(
        select(
            InventoryBalance.item_id, InventoryBalance.quantity_on_hand, InventoryBalance.unit_cost
        ).where(
            in_array(InventoryBalance.item_id, [i.id for i in stocked]),
            InventoryBalance.quantity_on_hand > 0,
        )
    ):
        rows.setdefault(item_id, []).append((quantity, cost))
    for item in stocked:
        if found := rows.get(item.id):
            total_val = sum((q * c for q, c in found), Decimal("0"))
            item.unit_cost = quantize_cost(total_val / sum((q for q, _ in found), Decimal("0")))


def get_total_item_on_hand(db: Session, item_id: uuid.UUID) -> Decimal:
    """Return total quantity on hand across all storage locations."""
    total = db.scalar(
        select(func.coalesce(func.sum(InventoryBalance.quantity_on_hand), 0)).where(
            InventoryBalance.item_id == item_id
        )
    )
    return Decimal(total or 0)


def update_weighted_average_cost(
    db: Session,
    *,
    item: InventoryItem,
    added_qty: Decimal,
    incoming_unit_cost: Decimal,
    location_id: uuid.UUID | None = None,
) -> Decimal:
    """Recalculate per-warehouse moving weighted-average cost BEFORE adding added_qty.

    While on hand is below zero the held cost stays as it is: ``apply_stock_movement`` needs it to
    settle the difference, and then sets the new cost itself.
    """
    if added_qty <= Decimal("0"):
        return (
            get_warehouse_unit_cost(db, item=item, location_id=location_id)
            if location_id is not None
            else item.unit_cost
        )

    clean_incoming = quantize_cost(incoming_unit_cost)
    if location_id is not None:
        bal = lock_or_create_balance(db, item_id=item.id, location_id=location_id)
        if bal.quantity_on_hand < Decimal("0"):
            return bal.unit_cost
        prev_qty = max(Decimal("0"), bal.quantity_on_hand)
        if prev_qty == Decimal("0"):
            new_wh_cost = clean_incoming
        else:
            total_wh_val = (prev_qty * bal.unit_cost) + (added_qty * clean_incoming)
            new_wh_cost = quantize_cost(total_wh_val / (prev_qty + added_qty))
        bal.unit_cost = new_wh_cost

        # Compute updated blended item reference cost across all warehouses
        all_bals = db.scalars(
            select(InventoryBalance).where(InventoryBalance.item_id == item.id)
        ).all()
        blended_qty = Decimal("0")
        blended_val = Decimal("0")
        for b in all_bals:
            q = (prev_qty + added_qty) if b.location_id == location_id else b.quantity_on_hand
            c = new_wh_cost if b.location_id == location_id else b.unit_cost
            if q > Decimal("0"):
                blended_qty += q
                blended_val += q * c
        if blended_qty > Decimal("0"):
            item.unit_cost = quantize_cost(blended_val / blended_qty)
        else:
            item.unit_cost = new_wh_cost
        return new_wh_cost

    prev_qty = max(Decimal("0"), get_total_item_on_hand(db, item.id))
    if prev_qty == Decimal("0"):
        new_cost = clean_incoming
    else:
        total_val = (prev_qty * item.unit_cost) + (added_qty * clean_incoming)
        new_cost = quantize_cost(total_val / (prev_qty + added_qty))
    item.unit_cost = new_cost
    return new_cost


def unwind_weighted_average_cost(
    db: Session,
    *,
    item: InventoryItem,
    removed_qty: Decimal,
    removed_unit_cost: Decimal | None,
    location_id: uuid.UUID | None = None,
) -> None:
    """Recompute per-warehouse weighted-average cost BEFORE deducting a reversed/deleted receipt."""
    if removed_qty <= Decimal("0") or removed_unit_cost is None:
        return

    if location_id is not None:
        bal = lock_or_create_balance(db, item_id=item.id, location_id=location_id)
        prev_qty = bal.quantity_on_hand
        remaining_qty = prev_qty - removed_qty
        if remaining_qty > Decimal("0"):
            remaining_val = (prev_qty * bal.unit_cost) - (removed_qty * removed_unit_cost)
            if remaining_val >= Decimal("0"):
                bal.unit_cost = quantize_cost(remaining_val / remaining_qty)
        elif remaining_qty == Decimal("0"):
            bal.unit_cost = Decimal("0")

        all_bals = db.scalars(
            select(InventoryBalance).where(InventoryBalance.item_id == item.id)
        ).all()
        blended_qty = Decimal("0")
        blended_val = Decimal("0")
        for b in all_bals:
            q = (
                max(Decimal("0"), remaining_qty)
                if b.location_id == location_id
                else b.quantity_on_hand
            )
            if q > Decimal("0"):
                blended_qty += q
                blended_val += q * b.unit_cost
        if blended_qty > Decimal("0"):
            item.unit_cost = quantize_cost(blended_val / blended_qty)
        return

    prev_qty = get_total_item_on_hand(db, item.id)
    remaining_qty = prev_qty - removed_qty
    if remaining_qty <= Decimal("0"):
        return
    remaining_val = (prev_qty * item.unit_cost) - (removed_qty * removed_unit_cost)
    if remaining_val >= Decimal("0"):
        item.unit_cost = quantize_cost(remaining_val / remaining_qty)


def validate_quantity_for_item(item: InventoryItem, quantity: Decimal) -> None:
    """Enforce positive quantities, and whole ones for items counted only in whole units.

    A serial number is one whole unit, so serialized items never take fractions.
    """
    if quantity <= Decimal("0"):
        raise ValidationDomainError("Quantity must be strictly positive")
    if (item.whole_units_only or item.is_serialized) and quantity != quantity.to_integral_value():
        raise ValidationDomainError(
            f"Item '{item.sku}' only takes whole {item.unit_of_measure} and cannot use "
            f"fractional quantity {quantity}"
        )


def may_go_negative(item: InventoryItem) -> bool:
    """Items whose stock may ever go below zero, whatever the settings say. A serial number is
    a real unit that must be there, and so is a batch."""
    return (
        item.item_type in NEGATIVE_STOCK_TYPES
        and not item.is_serialized
        and not item.tracks_batches
    )


def policy_allows(item_policy: str, company_allows: bool) -> bool:
    if item_policy == NegativeStockPolicy.INHERIT.value:
        return company_allows
    return item_policy == NegativeStockPolicy.ALLOW.value


def company_allows_negative(db: Session) -> bool:
    """The company setting as it is in the database now."""
    return bool(
        db.scalar(select(SystemSetting.allow_negative_stock).where(SystemSetting.id == 1))
    )


def negative_allowed(db: Session, item: InventoryItem) -> bool:
    """May a sale take ``item`` below zero? Call it after locking the balance: the settings are
    read from the database, so a change that was just saved counts."""
    if not may_go_negative(item):
        return False
    policy = db.scalar(
        select(InventoryItem.negative_stock_policy).where(InventoryItem.id == item.id)
    )
    return policy is not None and policy_allows(policy, company_allows_negative(db))


def ensure_stock_tracked_item(item: InventoryItem, action: str) -> None:
    if item.item_type == ItemType.SERVICE.value:
        raise ValidationDomainError(
            f"Service item '{item.sku}' is non-stock and cannot be used for {action}"
        )


def _serial_prefix_for_item(db: Session, item: InventoryItem) -> str:
    sys_settings = get_system_settings(db)
    if item.item_type == ItemType.CUSTOM_MODULE.value:
        return sys_settings.serial_prefix_custom_module
    if item.item_type == ItemType.FINISHED_DEVICE.value:
        return sys_settings.serial_prefix_finished_device
    if item.item_type == ItemType.FACTORY_MODULE.value:
        return "QST-FM"
    if item.item_type == ItemType.GOODS.value:
        return "QST-GDS"
    return "QST-CMP"


def normalize_serial_list(raw_serials: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen_lower: set[str] = set()
    for entry in raw_serials:
        sn = entry.strip()
        if not sn:
            continue
        if len(sn) > 64 or any(ord(ch) < 32 for ch in sn):
            raise ValidationDomainError(f"Invalid serial number '{sn}'")
        low = sn.lower()
        if low in seen_lower:
            raise ValidationDomainError(f"Duplicate serial number '{sn}' in submission")
        seen_lower.add(low)
        cleaned.append(sn)
    return cleaned


def validate_received_serials(
    db: Session,
    *,
    item: InventoryItem,
    quantity: Decimal,
    serial_numbers: list[str],
    actor_id: uuid.UUID,
) -> list[str]:
    """Validate incoming serial numbers without mutating balances or sequence counters."""
    cleaned = typed_serials(item, quantity, serial_numbers)
    if cleaned:
        assert_serials_free(
            cleaned,
            find_taken_serials(db, cleaned),
            may_be_product_number=has_permission(db.get(User, actor_id), "barcodes:write"),
        )
    return cleaned


def typed_serials(
    item: InventoryItem, quantity: Decimal, serial_numbers: list[str]
) -> list[str]:
    """Clean serial numbers of a line, as many as it has units; empty when none were typed."""
    cleaned = normalize_serial_list(serial_numbers)
    if not item.is_serialized:
        if cleaned:
            raise ValidationDomainError(
                f"Item '{item.sku}' is not individually serialized and cannot accept serial numbers"
            )
        return []

    if quantity != quantity.to_integral_value():
        raise ValidationDomainError(
            f"Serialized item '{item.sku}' requires a whole-unit quantity"
        )
    expected_count = int(quantity)
    if not cleaned:
        return []

    if len(cleaned) != expected_count:
        raise ValidationDomainError(
            f"Expected {expected_count} serial number(s) for '{item.sku}', got {len(cleaned)}"
        )

    keys = [scan_key(s) for s in cleaned]
    if len(set(keys)) != len(keys):
        times = Counter(keys)
        double = next(s for s, key in zip(cleaned, keys, strict=True) if times[key] > 1)
        raise ValidationDomainError(f"Duplicate serial number '{double}' in submission")
    return cleaned


@dataclass(frozen=True)
class TakenSerials:
    """Codes in the database that typed serial numbers could collide with."""

    serials: dict[str, str]  # lower case -> stored
    active_codes: dict[str, str]  # scan key -> stored
    code_values: frozenset[str]  # barcodes switched off keep their exact text
    skus: frozenset[str]  # lower case
    formats: list[ScaleFormat]


def find_taken_serials(db: Session, serials: Collection[str]) -> TakenSerials:
    """One set of queries for all serial numbers of a line, or of a file."""
    lower = {s.lower() for s in serials}
    codes = db.execute(
        select(Barcode.scan_key, Barcode.barcode_value, Barcode.is_active).where(
            or_(
                and_(in_array(Barcode.scan_key, {scan_key(s) for s in serials}), Barcode.is_active),
                in_array(Barcode.barcode_value, set(serials)),
            )
        )
    ).all()
    texts = {text for s in serials for text in same_code_texts(s)}
    return TakenSerials(
        serials={
            s.lower(): s
            for s in db.scalars(
                select(SerialUnit.serial_number).where(
                    in_array(func.lower(SerialUnit.serial_number), lower)
                )
            )
        },
        active_codes={c.scan_key: c.barcode_value for c in codes if c.is_active},
        code_values=frozenset(c.barcode_value for c in codes),
        skus=frozenset(
            db.scalars(
                select(func.lower(InventoryItem.sku)).where(
                    in_array(func.lower(InventoryItem.sku), texts)
                )
            )
        ),
        formats=scale_formats(get_system_settings(db).scale_barcode_formats),
    )


def assert_serials_free(
    serials: list[str], taken: TakenSerials, *, may_be_product_number: bool
) -> None:
    """A received serial may not be known already, nor take over a code that means a product:
    scanning the product would then find the serial. Real serials can look like a product number,
    so those are left to users who may add barcodes."""
    for serial in serials:
        if (known := taken.serials.get(serial.lower())) is not None:
            raise ConflictError(f"Serial number '{known}' is already registered")
    for serial in serials:
        code = taken.active_codes.get(scan_key(serial))
        if code is None and serial in taken.code_values:
            code = serial
        if code is not None:
            raise ConflictError(f"Barcode / serial '{code}' is already registered")
    for serial in serials:
        if not taken.skus.isdisjoint(same_code_texts(serial)):
            raise ConflictError(f"Serial number '{serial}' is the SKU of an item")
    numbers = []
    for serial in serials:
        if scale_format_of(scan_key(serial), taken.formats) is not None:
            raise ValidationDomainError(
                f"Serial number '{serial}' is a label of the weighing scale"
            )
        if is_gtin(clean_scan(serial)):
            numbers.append(serial)
    if numbers and not may_be_product_number:
        raise ForbiddenError(
            f"Serial number '{numbers[0]}' is also a valid product barcode number. Check that you "
            "scanned the serial number; if it is right, ask a user who may add barcodes to "
            "receive it"
        )


def create_received_serial_units(
    db: Session,
    *,
    item: InventoryItem,
    location: Location,
    quantity: Decimal,
    serial_numbers: list[str],
    source_movement_id: uuid.UUID,
    actor_id: uuid.UUID,
) -> list[SerialUnit]:
    """Create SerialUnit + Barcode rows for incoming serialized stock (scanned or auto)."""
    cleaned = validate_received_serials(
        db, item=item, quantity=quantity, serial_numbers=serial_numbers, actor_id=actor_id
    )
    return add_serial_units(
        db,
        item=item,
        location=location,
        quantity=quantity,
        serials=cleaned,
        source_movement_id=source_movement_id,
        actor_id=actor_id,
    )


def add_serial_units(
    db: Session,
    *,
    item: InventoryItem,
    location: Location,
    quantity: Decimal,
    serials: list[str],
    source_movement_id: uuid.UUID,
    actor_id: uuid.UUID,
) -> list[SerialUnit]:
    """``create_received_serial_units`` for serial numbers that were checked already."""
    if not item.is_serialized:
        return []

    final_serials = serials or next_sequence_codes(
        db, prefix=_serial_prefix_for_item(db, item), count=int(quantity)
    )
    created = [
        SerialUnit(
            serial_number=sn,
            item_id=item.id,
            batch_id=None,
            source_movement_id=source_movement_id,
            current_location_id=location.id,
            status=SerialStatus.IN_STOCK.value,
        )
        for sn in final_serials
    ]
    db.add_all(created)
    db.flush()
    db.add_all(
        Barcode(
            barcode_value=su.serial_number,
            symbology="CODE128",
            entity_type="serial_unit",
            serial_unit_id=su.id,
            is_active=True,
            created_by=actor_id,
        )
        for su in created
    )
    try:
        db.flush()
    except IntegrityError as exc:
        # Somebody registered one of them as a barcode since the check above.
        raise ConflictError("A serial number was just registered as a barcode") from exc
    return created


def pick_in_stock_serials_for_location(
    db: Session,
    *,
    item: InventoryItem,
    location: Location,
    quantity: Decimal,
    requested_serials: list[str],
) -> list[SerialUnit]:
    if not item.is_serialized:
        return []
    if quantity != quantity.to_integral_value():
        raise ValidationDomainError(
            f"Serialized item '{item.sku}' requires whole-unit quantity"
        )
    req_count = int(quantity)
    cleaned = normalize_serial_list(requested_serials)
    db.flush()
    if cleaned:
        if len(cleaned) != req_count:
            raise ValidationDomainError(
                f"Expected {req_count} serial number(s) for '{item.sku}', got {len(cleaned)}"
            )
        serial_objs = list(
            db.scalars(
                select(SerialUnit)
                .where(func.lower(SerialUnit.serial_number).in_([s.lower() for s in cleaned]))
                .order_by(SerialUnit.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            ).all()
        )
        if len(serial_objs) != req_count:
            raise NotFoundError(f"One or more serial numbers for '{item.sku}' were not found")
        for su in serial_objs:
            if (
                su.item_id != item.id
                or su.current_location_id != location.id
                or su.status != SerialStatus.IN_STOCK.value
            ):
                raise ConflictError(
                    f"Serial '{su.serial_number}' is unavailable at {location.code} "
                    f"(status: {su.status})"
                )
        return serial_objs

    serial_objs = list(
        db.scalars(
            select(SerialUnit)
            .where(
                SerialUnit.item_id == item.id,
                SerialUnit.current_location_id == location.id,
                SerialUnit.status == SerialStatus.IN_STOCK.value,
            )
            .order_by(SerialUnit.created_at.asc(), SerialUnit.serial_number.asc())
            .limit(req_count)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )
    if len(serial_objs) != req_count:
        raise ConflictError(
            f"Only {len(serial_objs)} in-stock serial unit(s) available for '{item.sku}' "
            f"at {location.code}, need {req_count}"
        )
    return serial_objs


def lock_or_create_balance(
    db: Session, *, item_id: uuid.UUID, location_id: uuid.UUID
) -> InventoryBalance:
    """Safely ensure balance row exists and acquire a PostgreSQL FOR UPDATE row lock.

    The row is read again under the lock, also when this session had loaded it before.
    """
    db.flush()
    stmt = (
        pg_insert(InventoryBalance)
        .values(
            id=uuid.uuid4(),
            item_id=item_id,
            location_id=location_id,
            quantity_on_hand=Decimal("0"),
            quantity_reserved=Decimal("0"),
            quantity_quarantined=Decimal("0"),
        )
        .on_conflict_do_nothing(constraint="uq_inventory_balances_item_location")
    )
    db.execute(stmt)
    balance = db.scalar(
        select(InventoryBalance)
        .where(
            InventoryBalance.item_id == item_id,
            InventoryBalance.location_id == location_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if balance is None:
        raise RuntimeError("Failed to lock inventory balance row")
    return balance


def lock_balances(
    db: Session, pairs: Collection[tuple[uuid.UUID, uuid.UUID]]
) -> dict[tuple[uuid.UUID, uuid.UUID], InventoryBalance]:
    """``lock_or_create_balance`` for many (item, location) pairs in two statements, in item and
    then location order. Keep the answer: the session forgets rows that nobody holds."""
    if not pairs:
        return {}
    db.flush()
    ordered = sorted(pairs, key=lambda p: (str(p[0]), str(p[1])))
    id_array = ARRAY(PG_UUID(as_uuid=True))
    wanted = (
        func.unnest(
            bindparam("item_ids", [p[0] for p in ordered], type_=id_array),
            bindparam("location_ids", [p[1] for p in ordered], type_=id_array),
        )
        .table_valued(
            column("item_id", PG_UUID(as_uuid=True)), column("location_id", PG_UUID(as_uuid=True))
        )
        .render_derived(name="wanted")
    )
    zero = literal(Decimal("0"))
    db.execute(
        pg_insert(InventoryBalance)
        .from_select(
            ["id", "item_id", "location_id", "quantity_on_hand", "quantity_reserved",
             "quantity_quarantined"],
            select(
                func.gen_random_uuid(), wanted.c.item_id, wanted.c.location_id, zero, zero, zero
            ).order_by(wanted.c.item_id, wanted.c.location_id),
            include_defaults=False,
        )
        .on_conflict_do_nothing(constraint="uq_inventory_balances_item_location")
    )
    return {
        (b.item_id, b.location_id): b
        for b in db.scalars(
            select(InventoryBalance)
            .join(
                wanted,
                and_(
                    wanted.c.item_id == InventoryBalance.item_id,
                    wanted.c.location_id == InventoryBalance.location_id,
                ),
            )
            .order_by(InventoryBalance.item_id, InventoryBalance.location_id)
            .with_for_update(of=InventoryBalance)
            .execution_options(populate_existing=True)
        )
    }


def average_in(balance: InventoryBalance, *, quantity: Decimal, unit_cost: Decimal) -> Decimal:
    """Set the cost of a locked balance for goods that come in next (never below zero stock).
    Returns by how much the stock value will rise, not rounded: the average has four decimals, so
    with stock already there it is not exactly quantity x cost."""
    before = balance.quantity_on_hand * balance.unit_cost
    after = balance.quantity_on_hand + quantity
    balance.unit_cost = quantize_cost((before + quantity * unit_cost) / after)
    return after * balance.unit_cost - before


def average_out(balance: InventoryBalance, *, quantity: Decimal, value: Decimal) -> None:
    """Set the cost of a locked balance before goods with this value are taken out again."""
    rest = balance.quantity_on_hand - quantity
    left = balance.quantity_on_hand * balance.unit_cost - value
    balance.unit_cost = (
        quantize_cost(max(left, Decimal("0")) / rest) if rest > Decimal("0") else Decimal("0")
    )


def lock_item_costs(db: Session, item_ids: Iterable[uuid.UUID]) -> None:
    """Lock the item rows of a document in item order, and read them again.

    Every movement updates ``inventory_items.unit_cost``, which all branches share. A document
    with several lines calls this after it has locked all its balances: without it two documents
    with the same items in another line order wait for each other. Always balances first, then
    items; that is also the order of a single movement.
    """
    ids = sorted(set(item_ids), key=str)
    if not ids:
        return
    db.flush()
    db.scalars(
        select(InventoryItem)
        .where(InventoryItem.id.in_(ids))
        .order_by(InventoryItem.id)
        .with_for_update(of=InventoryItem, key_share=True)
        .execution_options(populate_existing=True)
    ).all()


def arrived_below_zero(db: Session, movement: StockMovement) -> bool:
    """Did ``movement`` bring goods in while on hand was below zero? Undoing it then has to put
    the cost difference right (``settlement_lines`` of ``apply_stock_movement``)."""
    if movement.quantity_delta <= Decimal("0"):
        return False
    before = db.scalar(
        select(func.coalesce(func.sum(StockMovement.quantity_delta), 0)).where(
            StockMovement.item_id == movement.item_id,
            StockMovement.location_id == movement.location_id,
            StockMovement.created_at < movement.created_at,
        )
    )
    return Decimal(before or 0) < Decimal("0")


def settled_amount(db: Session, movement: StockMovement) -> Decimal:
    """Cost difference booked with ``movement`` (0 when there was none)."""
    amount = db.scalar(
        select(StockCostSettlement.amount).where(
            StockCostSettlement.stock_movement_id == movement.id
        )
    )
    return Decimal(amount or 0)


def apply_stock_movement(
    db: Session,
    *,
    item: InventoryItem,
    location_id: uuid.UUID,
    quantity_delta: Decimal,
    movement_type: MovementType,
    performed_by: uuid.UUID,
    source_location_id: uuid.UUID | None = None,
    dest_location_id: uuid.UUID | None = None,
    reference_type: MovementReferenceType | None = None,
    reference_id: str | None = None,
    reversed_movement_id: uuid.UUID | None = None,
    scanned_barcode: str | None = None,
    reason: str | None = None,
    unit_cost: Decimal | None = None,
    total_cost: Decimal | None = None,
    journal_entry_id: uuid.UUID | None = None,
    lock_already_held: bool = False,
    locked: InventoryBalance | None = None,
    allow_negative: bool = False,
    settlement_lines: list[JournalLineInput] | None = None,
    settlement_in_journal: Decimal = Decimal("0"),
    batches: Sequence[Part] | None = None,
) -> StockMovement:
    """Append a ledger movement and update balance within the caller's DB transaction.

    ``locked``: the balance, for imports with thousands of rows. The caller read it under
    ``lock_balances`` and the item under ``lock_item_costs`` in this transaction, so neither is
    read again, and calls ``sync_blended_unit_costs`` after the last row.

    ``allow_negative``: the movement may take stock below zero when the settings allow it. Only
    posting a sale passes it. The goods then leave at the held cost of the balance, which stays
    fixed until stock is back at zero.

    ``settlement_lines``: when goods arrive while stock is below zero at another cost than the
    held one, the lines for the difference are added to this list, and the caller must post them
    in the journal of the movement. ``total_cost`` must be the value that journal books to
    Inventory. Without a list such an arrival is refused (409), so that no path can forget it.

    For goods going out the list is only passed to undo an arrival below zero: the goods leave at
    the cost they have now, and the difference to the value in the journal goes the same way.
    ``settlement_in_journal``: the part of it the caller's journal already has, because it mirrors
    the lines of the original.

    ``batches``: for an item that tracks batches or expiry dates, the batches the document planned
    (``batch_service.plan_out`` / ``arrivals``, after the locks). Without them a reversal takes the
    batches of the original, goods out follow the automatic order, and goods in are refused.
    """
    if quantity_delta == Decimal("0"):
        raise ValidationDomainError("Movement delta cannot be zero")

    balance = locked
    if balance is None and lock_already_held:
        balance = db.scalar(
            select(InventoryBalance).where(
                InventoryBalance.item_id == item.id,
                InventoryBalance.location_id == location_id,
            )
        )
    if balance is None:
        balance = lock_or_create_balance(db, item_id=item.id, location_id=location_id)
    if locked is None and item.item_type == ItemType.GOODS.value:
        # The flags as they are now: tracking may have been switched on since the item was read.
        lock_item_costs(db, [item.id])

    old_on_hand = balance.quantity_on_hand
    new_on_hand = old_on_hand + quantity_delta
    if quantity_delta < Decimal("0") and new_on_hand < balance.quantity_reserved:
        available = old_on_hand - balance.quantity_reserved
        may_cross = (
            allow_negative
            and balance.quantity_reserved == Decimal("0")
            and negative_allowed(db, item)
        )
        if not may_cross:
            raise ConflictError(
                f"Insufficient available stock for {item.sku}: available {available}, "
                f"requested deduction {abs(quantity_delta)}",
                code="insufficient_stock",
            )

    parts = batch_service.parts_for_movement(
        db,
        item=item,
        location_id=location_id,
        quantity_delta=quantity_delta,
        movement_type=movement_type,
        reference_type=reference_type,
        reversed_movement_id=reversed_movement_id,
        batches=batches,
        actor_id=performed_by,
    )

    fallback_cost = (
        balance.unit_cost
        if (balance.quantity_on_hand > Decimal("0") or balance.unit_cost > Decimal("0"))
        else item.unit_cost
    )
    eff_unit_cost = (
        quantize_cost(unit_cost)
        if unit_cost is not None
        else quantize_cost(fallback_cost)
    )
    eff_total_cost = (
        quantize_cost(total_cost)
        if total_cost is not None
        else quantize_cost(quantity_delta * eff_unit_cost)
    )

    if quantity_delta < Decimal("0") and new_on_hand < Decimal("0"):
        if eff_unit_cost <= Decimal("0"):
            raise ValidationDomainError(
                f"'{item.sku}' has no cost price, so it cannot be sold below zero stock. "
                "Set its cost first"
            )
        if balance.unit_cost == Decimal("0"):
            balance.unit_cost = eff_unit_cost  # hold the cost this sale is booked at

    held_cost = balance.unit_cost
    settlement = Decimal("0")
    if quantity_delta > Decimal("0") and old_on_hand < Decimal("0"):
        new_cost = eff_unit_cost if new_on_hand >= Decimal("0") else held_cost
        # Value booked by the document, less the change of the stock value.
        settlement = eff_total_cost - (
            quantize_cost(new_on_hand * new_cost) - quantize_cost(old_on_hand * held_cost)
        )
        if settlement_lines is None:
            if abs(settlement) > ROUNDING_STEP:
                raise ConflictError(
                    f"Stock of '{item.sku}' is below zero; correct it with a stock adjustment "
                    "first"
                )
            settlement = Decimal("0")  # only the rounding of quantity x cost
        balance.unit_cost = new_cost
    elif quantity_delta < Decimal("0") and settlement_lines is not None:
        settlement = eff_total_cost - (
            quantize_cost(new_on_hand * held_cost) - quantize_cost(old_on_hand * held_cost)
        )

    balance.quantity_on_hand = new_on_hand
    movement = StockMovement(
        item_id=item.id,
        location_id=location_id,
        # Denormalized branch dimension: always the movement location's branch.
        branch_id=location_branch_id(db, location_id),
        quantity_delta=quantity_delta,
        unit_of_measure=item.unit_of_measure,
        unit_cost=eff_unit_cost,
        total_cost=eff_total_cost,
        movement_type=movement_type.value,
        source_location_id=source_location_id,
        dest_location_id=dest_location_id,
        reference_type=reference_type.value if reference_type else None,
        reference_id=reference_id,
        reversed_movement_id=reversed_movement_id,
        journal_entry_id=journal_entry_id,
        scanned_barcode=scanned_barcode,
        reason=reason,
        performed_by=performed_by,
    )
    db.add(movement)
    db.flush()
    batch_service.write_entries(
        db,
        item=item,
        location_id=location_id,
        branch_id=movement.branch_id,
        parts=parts,
        sign=1 if quantity_delta > Decimal("0") else -1,
        entry_type=BatchEntryType.MOVEMENT,
        actor_id=performed_by,
        stock_movement_id=movement.id,
    )
    settled = min(quantity_delta, -old_on_hand) if quantity_delta > 0 else -quantity_delta
    if settlement != Decimal("0"):
        db.add(
            StockCostSettlement(
                stock_movement_id=movement.id,
                item_id=item.id,
                location_id=location_id,
                branch_id=movement.branch_id,
                quantity_settled=settled,
                held_unit_cost=held_cost,
                incoming_unit_cost=eff_unit_cost,
                amount=settlement,
            )
        )
    to_post = settlement - settlement_in_journal
    if to_post != Decimal("0") and settlement_lines is not None:
        settlement_lines.extend(
            _settlement_journal_lines(
                db, item=item, movement=movement, quantity=settled, amount=to_post
            )
        )
    if locked is None:
        sync_item_blended_unit_cost(db, item)
    return movement


def _settlement_journal_lines(
    db: Session, *, item: InventoryItem, movement: StockMovement, quantity: Decimal, amount: Decimal
) -> list[JournalLineInput]:
    """Goods cost more than booked when they were sold: Dr cost difference / Cr Inventory; less:
    the other way round."""
    settings = get_system_settings(db)
    location = db.get(Location, movement.location_id)
    assert location is not None
    inventory_id = (
        item.inventory_account_id
        or location.inventory_account_id
        or settings.default_inventory_account_id
    )
    # A chosen account that was switched off must not stop goods from coming in.
    difference_id = next(
        (
            account_id
            for account_id in (
                settings.default_negative_stock_account_id,
                item.cogs_account_id,
                settings.default_cogs_account_id,
            )
            if account_id is not None
            and (account := db.get(Account, account_id)) is not None
            and account.is_active
        ),
        None,
    )
    if inventory_id is None or difference_id is None:
        raise ValidationDomainError("Default Inventory / COGS accounts are not configured")
    more, less = max(amount, Decimal("0")), max(-amount, Decimal("0"))
    text = (
        f"Cost difference of {quantity.normalize():f} {item.unit_of_measure} {item.sku} "
        + ("sold before they arrived" if movement.quantity_delta > 0 else "taken out again")
    )
    return [
        JournalLineInput(
            account_id=account_id,
            debit=debit,
            credit=credit,
            location_id=location.id,
            item_id=item.id,
            branch_id=movement.branch_id,
            description=text,
        )
        for account_id, debit, credit in (
            (difference_id, more, less),
            (inventory_id, less, more),
        )
    ]


def _resolve_active_item_and_location(
    db: Session, *, item_id: uuid.UUID, location_id: uuid.UUID | None, scope: BranchScope
) -> tuple[InventoryItem, Location]:
    item = db.get(InventoryItem, item_id)
    if item is None:
        raise NotFoundError("Inventory item not found")
    if item.is_archived:
        raise ValidationDomainError(f"Item '{item.sku}' is archived and cannot receive stock")

    if location_id is None:
        resolved_location = default_location_for_branch(db, scope.require_write_branch())
    else:
        found_location = assert_location_in_scope(
            db, scope, location_id, for_write=True, message="Active storage location not found"
        )
        if not found_location.is_active:
            raise NotFoundError("Active storage location not found")
        resolved_location = found_location

    return item, resolved_location


def receive_stock(
    db: Session,
    payload: ReceiveStockRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
) -> StockMovementOut:
    """Record incoming stock (opening balance, purchase receipt, or return to stock).

    Goods in batches need ``stock:batches`` too, because nothing else says which batch came:
    there is no order, bill or approval. ``actor_role=None``: a call of the system itself."""
    allowed_receive_types = {
        MovementType.OPENING_BALANCE,
        MovementType.PURCHASE_RECEIVE,
        MovementType.RETURN_TO_STOCK,
    }
    if payload.movement_type not in allowed_receive_types:
        raise ValidationDomainError(
            f"Movement type '{payload.movement_type.value}' is not valid for stock receiving"
        )

    if (
        payload.movement_type == MovementType.OPENING_BALANCE
        and (payload.reference_id or "").strip().upper().startswith(OPENING_STOCK_PREFIX)
    ):
        raise ValidationDomainError(
            f"References that start with '{OPENING_STOCK_PREFIX}' belong to the opening stock "
            "import; use another reference"
        )

    item, location = _resolve_active_item_and_location(
        db, item_id=payload.item_id, location_id=payload.location_id, scope=scope
    )
    ensure_stock_tracked_item(item, "stock receiving")
    validate_quantity_for_item(item, payload.quantity)
    cleaned_serials = validate_received_serials(
        db,
        item=item,
        quantity=payload.quantity,
        serial_numbers=payload.serial_numbers,
        actor_id=actor_id,
    )

    ref_type = (
        MovementReferenceType.OPENING
        if payload.movement_type == MovementType.OPENING_BALANCE
        else MovementReferenceType.RECEIPT
    )

    balance = lock_or_create_balance(db, item_id=item.id, location_id=location.id)
    if balance.quantity_on_hand < Decimal("0"):
        # This receipt posts no journal, so a cost difference would be lost.
        raise ConflictError(
            f"Stock of '{item.sku}' is below zero; receive it on a purchase order or correct it "
            "with a stock adjustment"
        )
    lock_item_costs(db, [item.id])
    if (
        item.tracks_batches
        and actor_role is not None
        and not has_permission(actor_role, "stock:batches")
    ):
        raise ForbiddenError(
            f"'{item.sku}' tracks batches or expiry dates. Receive it against a purchase order, "
            "or ask a manager"
        )
    batches = batch_service.arrivals(
        db,
        item,
        payload.batches,
        batch_service.BaseLine(payload.quantity),
        actor_id=actor_id,
        # Expired goods can be counted in at the start, to be written off properly.
        allow_expired=payload.movement_type == MovementType.OPENING_BALANCE,
    )
    eff_unit_cost = (
        quantize_cost(payload.unit_cost)
        if payload.unit_cost is not None
        else get_warehouse_unit_cost(db, item=item, location_id=location.id)
    )
    update_weighted_average_cost(
        db,
        item=item,
        added_qty=payload.quantity,
        incoming_unit_cost=eff_unit_cost,
        location_id=location.id,
    )

    movement = apply_stock_movement(
        db,
        item=item,
        location_id=location.id,
        quantity_delta=payload.quantity,
        movement_type=payload.movement_type,
        performed_by=actor_id,
        dest_location_id=location.id,
        reference_type=ref_type,
        reference_id=payload.reference_id,
        scanned_barcode=payload.scanned_barcode,
        reason=payload.reason,
        unit_cost=eff_unit_cost,
        total_cost=quantize_cost(payload.quantity * eff_unit_cost),
        lock_already_held=True,
        batches=batches,
    )
    db.flush()
    create_received_serial_units(
        db,
        item=item,
        location=location,
        quantity=payload.quantity,
        serial_numbers=cleaned_serials,
        source_movement_id=movement.id,
        actor_id=actor_id,
    )
    db.commit()
    return _load_movement_out(db, movement.id)


def post_adjustment_line(
    db: Session,
    *,
    item: InventoryItem,
    location: Location,
    direction: str,
    quantity: Decimal,
    serial_numbers: list[str],
    reason: str,
    actor_id: uuid.UUID,
    reference_id: str | None = None,
    scanned_barcode: str | None = None,
    lock_already_held: bool = False,
) -> StockMovement:
    """Apply a single validated adjustment movement (increase, decrease, or defect/scrap)."""
    movement, _ = post_adjustment_line_with_serials(
        db,
        item=item,
        location=location,
        direction=direction,
        quantity=quantity,
        serial_numbers=serial_numbers,
        reason=reason,
        actor_id=actor_id,
        reference_id=reference_id,
        scanned_barcode=scanned_barcode,
        lock_already_held=lock_already_held,
    )
    return movement


def post_adjustment_line_with_serials(
    db: Session,
    *,
    item: InventoryItem,
    location: Location,
    direction: str,
    quantity: Decimal,
    serial_numbers: list[str],
    reason: str,
    actor_id: uuid.UUID,
    reference_id: str | None = None,
    scanned_barcode: str | None = None,
    lock_already_held: bool = False,
    settlement_lines: list[JournalLineInput] | None = None,
    batches: Sequence[Part] | None = None,
) -> tuple[StockMovement, list[str]]:
    """Apply an adjustment movement and return (movement, affected_serial_numbers)."""
    ensure_stock_tracked_item(item, "stock adjustment")
    validate_quantity_for_item(item, quantity)

    if direction == "increase":
        movement_type = MovementType.MANUAL_ADJUST_INCREASE
        delta = quantity
        ref_type = MovementReferenceType.ADJUSTMENT
    elif direction == "decrease":
        movement_type = MovementType.MANUAL_ADJUST_DECREASE
        delta = -quantity
        ref_type = MovementReferenceType.ADJUSTMENT
    elif direction == "defect_scrap":
        movement_type = MovementType.DEFECT_SCRAP
        delta = -quantity
        ref_type = MovementReferenceType.DEFECT
    else:
        raise ValidationDomainError(f"Unsupported adjustment direction '{direction}'")

    affected_serials: list[SerialUnit] = []
    cleaned_increase_serials: list[str] = []
    if direction == "increase" and item.is_serialized:
        cleaned_increase_serials = validate_received_serials(
            db, item=item, quantity=quantity, serial_numbers=serial_numbers, actor_id=actor_id
        )
    elif direction != "increase" and item.is_serialized:
        affected_serials = pick_in_stock_serials_for_location(
            db,
            item=item,
            location=location,
            quantity=quantity,
            requested_serials=serial_numbers,
        )
    elif serial_numbers:
        raise ValidationDomainError(
            f"Item '{item.sku}' is not individually serialized and cannot accept serial numbers"
        )

    bal = (
        db.scalar(
            select(InventoryBalance).where(
                InventoryBalance.item_id == item.id,
                InventoryBalance.location_id == location.id,
            )
        )
        if lock_already_held
        else lock_or_create_balance(db, item_id=item.id, location_id=location.id)
    )
    if bal is None:
        bal = lock_or_create_balance(db, item_id=item.id, location_id=location.id)

    if (
        direction == "increase"
        and bal.quantity_on_hand == Decimal("0")
        and bal.unit_cost == Decimal("0")
    ):
        eff_in_cost = quantize_cost(item.unit_cost)
        if eff_in_cost > Decimal("0"):
            bal.unit_cost = eff_in_cost

    movement = apply_stock_movement(
        db,
        item=item,
        location_id=location.id,
        quantity_delta=delta,
        movement_type=movement_type,
        performed_by=actor_id,
        reference_type=ref_type,
        reference_id=reference_id,
        scanned_barcode=scanned_barcode,
        reason=reason,
        lock_already_held=True,
        settlement_lines=settlement_lines,
        batches=batches,
    )
    db.flush()
    recorded_serial_numbers: list[str] = []
    if direction == "increase" and item.is_serialized:
        created_units = create_received_serial_units(
            db,
            item=item,
            location=location,
            quantity=quantity,
            serial_numbers=cleaned_increase_serials,
            source_movement_id=movement.id,
            actor_id=actor_id,
        )
        recorded_serial_numbers = [su.serial_number for su in created_units]
    elif affected_serials:
        next_status = (
            SerialStatus.DAMAGED.value
            if direction == "defect_scrap"
            else SerialStatus.SCRAPPED.value
        )
        for su in affected_serials:
            su.status = next_status
            su.current_location_id = None
            su.notes = reason
            recorded_serial_numbers.append(su.serial_number)

    return movement, recorded_serial_numbers


def _planned_decrease(
    db: Session,
    item: InventoryItem,
    location_id: uuid.UUID,
    batches: list[BatchIn] | None,
    line: batch_service.BaseLine,
) -> list[Part] | None:
    chosen = batch_service.chosen_parts(db, item, batches, line)
    if chosen is None:
        return None  # the automatic order
    demand = batch_service.Demand(
        key=0,
        item=item,
        quantity=line.quantity,
        chosen=chosen,
        expired=batch_service.Expired.ALSO,
    )
    return batch_service.plan_out(db, location_id=location_id, demands=[demand])[0]


def adjust_stock(
    db: Session, payload: AdjustStockRequest, *, actor_id: uuid.UUID, scope: BranchScope
) -> StockMovementOut:
    """Perform an admin-controlled manual stock adjustment or defect/scrap write-off with GL."""
    acc_defaults = get_settings_for_account_resolution(db)
    item = db.get(InventoryItem, payload.item_id)
    if item is None:
        raise NotFoundError("Inventory item not found")
    location = (
        default_location_for_branch(db, scope.require_write_branch())
        if payload.location_id is None
        else assert_location_in_scope(db, scope, payload.location_id, for_write=True)
    )
    if not location.is_active:
        raise NotFoundError("Active storage location not found")

    offset_acc_id = payload.offset_account_id or acc_defaults["inventory_adj"]
    if payload.offset_account_id is not None:
        validate_adjustment_offset_account(
            db, payload.offset_account_id, only_increases=payload.direction == "increase"
        )
    elif offset_acc_id is None:
        raise ValidationDomainError(
            "Default Inventory Adjustment & Shrinkage account not configured"
        )

    # Balance before item, as everywhere; the batches are read and made under both locks.
    lock_or_create_balance(db, item_id=item.id, location_id=location.id)
    lock_item_costs(db, [item.id])
    assert_not_being_counted(db, [item.id], location.id)
    line = batch_service.BaseLine(payload.quantity)
    batches = (
        batch_service.arrivals(
            db, item, payload.batches, line, actor_id=actor_id, allow_expired=True
        )
        if payload.direction == "increase"
        else _planned_decrease(db, item, location.id, payload.batches, line)
    )
    settlement_lines: list[JournalLineInput] = []
    movement, _serials = post_adjustment_line_with_serials(
        db,
        item=item,
        location=location,
        direction=payload.direction,
        quantity=payload.quantity,
        serial_numbers=payload.serial_numbers,
        reason=payload.reason,
        actor_id=actor_id,
        scanned_barcode=payload.scanned_barcode,
        settlement_lines=settlement_lines,
        batches=batches,
    )
    amt = quantize_money(abs(movement.total_cost or Decimal("0")))
    if amt > Decimal("0") and offset_acc_id is not None:
        inv_acc_id = (
            item.inventory_account_id
            or location.inventory_account_id
            or acc_defaults["inventory"]
        )
        if inv_acc_id is None:
            raise ValidationDomainError("Default Inventory Asset account not configured")
        if movement.quantity_delta > Decimal("0"):
            je_lines = [
                JournalLineInput(
                    account_id=inv_acc_id,
                    debit=amt,
                    credit=Decimal("0"),
                    location_id=location.id,
                    item_id=item.id,
                    description=f"Stock adjustment + {item.sku} @ {location.code}",
                ),
                JournalLineInput(
                    account_id=offset_acc_id,
                    debit=Decimal("0"),
                    credit=amt,
                    location_id=location.id,
                    item_id=item.id,
                    description=f"Stock adjustment offset: {payload.reason}",
                ),
            ]
        else:
            je_lines = [
                JournalLineInput(
                    account_id=offset_acc_id,
                    debit=amt,
                    credit=Decimal("0"),
                    location_id=location.id,
                    item_id=item.id,
                    description=f"Stock adjustment ({payload.direction}): {payload.reason}",
                ),
                JournalLineInput(
                    account_id=inv_acc_id,
                    debit=Decimal("0"),
                    credit=amt,
                    location_id=location.id,
                    item_id=item.id,
                    description=f"Stock adjustment - {item.sku} @ {location.code}",
                ),
            ]
        je = create_and_post_journal_entry(
            db,
            entry_date=datetime.now(UTC).date(),
            memo=f"Stock Adjustment {item.sku} ({payload.direction}): {payload.reason}",
            lines=[*je_lines, *settlement_lines],
            source_type=JournalSourceType.STOCK_ADJUSTMENT,
            source_id=str(movement.id),
            source_reference=item.sku,
            actor_id=actor_id,
            branch_id=location.branch_id,
            commit=False,
        )
        movement.journal_entry_id = je.id

    record_audit(
        db,
        actor_id=actor_id,
        action="stock.adjust",
        entity_type="stock_movement",
        entity_id=str(movement.id),
        details={
            "sku": item.sku,
            "location": location.code,
            "movement_type": movement.movement_type,
            "delta": str(movement.quantity_delta),
            "reason": payload.reason,
            "journal_entry_id": (
                str(movement.journal_entry_id) if movement.journal_entry_id else None
            ),
        },
    )
    db.commit()
    return _load_movement_out(db, movement.id)


def transfer_stock(
    db: Session, payload: TransferStockRequest, *, actor_id: uuid.UUID, scope: BranchScope
) -> tuple[StockMovementOut, StockMovementOut]:
    """Atomically transfer loose stock between two storage locations of the active branch.

    Inter-branch moves must use the dispatch/receive workflow (``transfer_service``).
    """
    if payload.source_location_id == payload.dest_location_id:
        raise ValidationDomainError("Source and destination locations must be different")

    item = db.get(InventoryItem, payload.item_id)
    if item is None:
        raise NotFoundError("Inventory item not found")
    ensure_stock_tracked_item(item, "stock transfer")
    source_loc = assert_location_in_scope(
        db,
        scope,
        payload.source_location_id,
        for_write=True,
        message="Source storage location not found",
    )
    dest_loc = assert_location_in_scope(
        db,
        scope,
        payload.dest_location_id,
        for_write=True,
        message="Destination storage location not found",
    )
    if not source_loc.is_active:
        raise NotFoundError("Source storage location not found")
    if not dest_loc.is_active:
        raise NotFoundError("Destination storage location not found")

    validate_quantity_for_item(item, payload.quantity)

    # Lock both location balance rows in deterministic UUID order to prevent deadlocks.
    ordered_loc_ids = sorted([source_loc.id, dest_loc.id])
    for loc_id in ordered_loc_ids:
        lock_or_create_balance(db, item_id=item.id, location_id=loc_id)
    lock_item_costs(db, [item.id])
    line = batch_service.BaseLine(payload.quantity)
    plan = batch_service.plan_out(
        db,
        location_id=source_loc.id,
        demands=[
            batch_service.Demand(
                key=0,
                item=item,
                quantity=payload.quantity,
                chosen=batch_service.chosen_parts(db, item, payload.batches, line),
                expired=batch_service.Expired.CHOSEN,
            )
        ],
    ).get(0)

    moved_serials = pick_in_stock_serials_for_location(
        db,
        item=item,
        location=source_loc,
        quantity=payload.quantity,
        requested_serials=payload.serial_numbers,
    )

    transfer_ref = str(uuid.uuid4())
    src_unit_cost = get_warehouse_unit_cost(db, item=item, location_id=source_loc.id)
    out_move = apply_stock_movement(
        db,
        item=item,
        location_id=source_loc.id,
        quantity_delta=-payload.quantity,
        movement_type=MovementType.TRANSFER_OUT,
        performed_by=actor_id,
        source_location_id=source_loc.id,
        dest_location_id=dest_loc.id,
        reference_type=MovementReferenceType.TRANSFER,
        reference_id=transfer_ref,
        unit_cost=src_unit_cost,
        total_cost=quantize_cost(-payload.quantity * src_unit_cost),
        reason=payload.reason,
        lock_already_held=True,
        batches=plan,
    )
    update_weighted_average_cost(
        db,
        item=item,
        added_qty=payload.quantity,
        incoming_unit_cost=src_unit_cost,
        location_id=dest_loc.id,
    )
    in_move = apply_stock_movement(
        db,
        item=item,
        location_id=dest_loc.id,
        quantity_delta=payload.quantity,
        movement_type=MovementType.TRANSFER_IN,
        performed_by=actor_id,
        source_location_id=source_loc.id,
        dest_location_id=dest_loc.id,
        reference_type=MovementReferenceType.TRANSFER,
        reference_id=transfer_ref,
        unit_cost=src_unit_cost,
        total_cost=quantize_cost(payload.quantity * src_unit_cost),
        reason=payload.reason,
        lock_already_held=True,
        batches=plan,
    )
    for su in moved_serials:
        su.current_location_id = dest_loc.id
    db.flush()
    db.commit()
    return _load_movement_out(db, out_move.id), _load_movement_out(db, in_move.id)


def reverse_movement(
    db: Session,
    movement_id: uuid.UUID,
    *,
    reason: str,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> StockMovementOut:
    """Create a compensating reversal movement for an eligible historical movement."""
    original = db.scalar(
        select(StockMovement).where(StockMovement.id == movement_id).with_for_update()
    )
    if original is None:
        raise NotFoundError("Stock movement not found")
    scope.require_write_branch()
    scope.assert_visible(original.branch_id, "Stock movement not found")
    if original.movement_type in RAW_REVERSAL_BLOCKED_TYPES:
        raise ValidationDomainError(
            f"Movement type '{original.movement_type}' cannot be reversed directly; "
            "use its domain workflow"
        )

    from app.models.stock_adjustment import StockAdjustmentLine

    if db.scalar(
        select(StockAdjustmentLine.id)
        .where(StockAdjustmentLine.movement_id == original.id)
        .limit(1)
    ):
        raise ConflictError(
            "Movement is tied to an approved Stock Adjustment document; "
            "use POST /api/inventory/adjustments/{id}/reverse instead."
        )

    from app.models.purchasing import PurchaseOrderReceiptLine

    if db.scalar(
        select(PurchaseOrderReceiptLine.id)
        .where(PurchaseOrderReceiptLine.stock_movement_id == original.id)
        .limit(1)
    ):
        raise ConflictError(
            "Movement belongs to a purchase order receipt; record a purchase return "
            "instead so the receipt, GRNI and warehouse cost stay in sync."
        )

    if original.journal_entry_id is not None:
        linked_je = db.get(JournalEntry, original.journal_entry_id)
        shared_je = db.scalar(
            select(StockMovement.id)
            .where(
                StockMovement.journal_entry_id == original.journal_entry_id,
                StockMovement.id != original.id,
            )
            .limit(1)
        )
        if (
            linked_je is not None
            and linked_je.source_type != JournalSourceType.STOCK_ADJUSTMENT.value
        ) or shared_je is not None:
            raise ConflictError(
                "Movement was posted to the GL by a document "
                f"({linked_je.source_type if linked_je else 'shared journal'}); "
                "reverse it through that document's workflow."
            )

    existing_reversal = db.scalar(
        select(StockMovement).where(StockMovement.reversed_movement_id == original.id)
    )
    if existing_reversal is not None:
        raise ConflictError("This stock movement has already been reversed")

    item = db.get(InventoryItem, original.item_id)
    if item is None:
        raise NotFoundError("Referenced inventory item not found")

    lock_or_create_balance(db, item_id=item.id, location_id=original.location_id)
    assert_not_being_counted(db, [item.id], original.location_id)
    orig_unit_cost = original.unit_cost if original.unit_cost is not None else item.unit_cost
    if (
        original.movement_type
        in {MovementType.PURCHASE_RECEIVE.value, MovementType.OPENING_BALANCE.value}
        and original.quantity_delta > Decimal("0")
    ):
        unwind_weighted_average_cost(
            db,
            item=item,
            removed_qty=original.quantity_delta,
            removed_unit_cost=original.unit_cost,
            location_id=original.location_id,
        )

    orig_serials = list(
        db.scalars(
            select(SerialUnit)
            .where(SerialUnit.source_movement_id == original.id)
            .with_for_update()
        ).all()
    )
    for su in orig_serials:
        if (
            su.status != SerialStatus.IN_STOCK.value
            or su.current_location_id != original.location_id
        ):
            raise ConflictError(
                f"Cannot reverse movement because serial '{su.serial_number}' "
                f"is '{su.status}' or moved from its receiving location."
            )

    orig_je = (
        db.scalar(
            select(JournalEntry)
            .options(joinedload(JournalEntry.lines))
            .where(JournalEntry.id == original.journal_entry_id)
        )
        if original.journal_entry_id is not None
        else None
    )
    # Undoing goods that came in while stock was below zero may leave a cost difference.
    settlement_lines: list[JournalLineInput] | None = (
        []
        if orig_je is not None
        and orig_je.status == JournalStatus.POSTED.value
        and arrived_below_zero(db, original)
        else None
    )
    reversal = apply_stock_movement(
        db,
        item=item,
        location_id=original.location_id,
        quantity_delta=-original.quantity_delta,
        movement_type=MovementType.REVERSAL,
        performed_by=actor_id,
        reference_type=MovementReferenceType.REVERSAL,
        reference_id=str(original.id),
        reversed_movement_id=original.id,
        unit_cost=orig_unit_cost,
        total_cost=quantize_cost(-original.quantity_delta * orig_unit_cost),
        reason=reason,
        settlement_lines=settlement_lines,
        settlement_in_journal=(
            -settled_amount(db, original) if settlement_lines is not None else Decimal("0")
        ),
    )
    if orig_je is not None and orig_je.status == JournalStatus.POSTED.value:
        rev_je_lines = [
            JournalLineInput(
                account_id=ln.account_id,
                debit=ln.credit,
                credit=ln.debit,
                recipient_id=ln.recipient_id,
                location_id=ln.location_id,
                item_id=ln.item_id,
                branch_id=ln.branch_id,
                description=(
                    f"Reversal of {orig_je.entry_number}: {ln.description or ''}"
                ).strip(),
            )
            for ln in orig_je.lines
        ]
        rev_je = create_and_post_journal_entry(
            db,
            entry_date=datetime.now(UTC).date(),
            memo=f"Reversal of movement {original.id} ({orig_je.entry_number}): {reason}",
            lines=[*rev_je_lines, *(settlement_lines or [])],
            source_type=JournalSourceType.REVERSAL,
            source_id=str(original.id),
            source_reference=orig_je.entry_number,
            reversed_entry_id=orig_je.id,
            actor_id=actor_id,
            branch_id=orig_je.branch_id,
            commit=False,
        )
        orig_je.status = JournalStatus.REVERSED.value
        reversal.journal_entry_id = rev_je.id

    if orig_serials:
        orig_su_ids = [su.id for su in orig_serials]
        for su in orig_serials:
            su.status = SerialStatus.SCRAPPED.value
            su.current_location_id = None
            su.notes = f"Reversed receipt: {reason}"
        for bc in db.scalars(
            select(Barcode).where(Barcode.serial_unit_id.in_(orig_su_ids))
        ).all():
            bc.is_active = False
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="stock.reverse",
        entity_type="stock_movement",
        entity_id=str(reversal.id),
        details={
            "reversed_movement_id": str(original.id),
            "delta": str(reversal.quantity_delta),
            "reason": reason,
        },
    )
    db.commit()
    return _load_movement_out(db, reversal.id)


def serials_have_history(db: Session, serial_ids: Collection[uuid.UUID]) -> bool:
    """Is one of the serial units used by an assembly, disassembly or shipment?"""
    from app.models.disassembly import DisassemblyRecord, DisassemblyRecovery
    from app.models.manufacturing import AssemblyConsumption, SerialGenealogy
    from app.models.shipment import ShipmentReturnItem, ShipmentSerial

    return any(
        db.scalar(select(col.class_.id).where(in_array(col, serial_ids)).limit(1))
        is not None
        for col in (
            AssemblyConsumption.consumed_serial_id,
            SerialGenealogy.parent_serial_id,
            SerialGenealogy.child_serial_id,
            DisassemblyRecord.source_serial_id,
            DisassemblyRecovery.recovered_serial_id,
            ShipmentSerial.serial_unit_id,
            ShipmentReturnItem.serial_unit_id,
        )
    )


def delete_movement(
    db: Session, movement_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> None:
    """Admin-only deletion of standalone ledger movements while keeping balances reconciled."""
    movement = db.scalar(
        select(StockMovement).where(StockMovement.id == movement_id).with_for_update()
    )
    if movement is None:
        raise NotFoundError("Stock movement not found")
    scope.require_write_branch()
    scope.assert_visible(movement.branch_id, "Stock movement not found")
    if movement.movement_type in DELETE_BLOCKED_MOVEMENT_TYPES:
        raise ConflictError(
            f"Movements of type '{movement.movement_type}' belong to a document or undo another "
            "movement and stay in the ledger; reverse or cancel the document, or correct the "
            "stock with an adjustment."
        )

    from app.models.stock_adjustment import StockAdjustmentLine

    if db.scalar(
        select(StockAdjustmentLine.id)
        .where(StockAdjustmentLine.movement_id == movement.id)
        .limit(1)
    ):
        raise ConflictError(
            "Movement is tied to an approved Stock Adjustment document; use Reversal instead."
        )
    if movement.journal_entry_id is not None:
        raise ConflictError(
            "Posted financial/accounting ledger movements cannot be deleted; use Reversal instead."
        )

    referenced_by_reversal = db.scalar(
        select(StockMovement.id)
        .where(StockMovement.reversed_movement_id == movement.id)
        .limit(1)
    )
    if referenced_by_reversal is not None:
        raise ConflictError("This movement was reversed; both movements stay in the ledger.")
    if settled_amount(db, movement) != Decimal("0"):
        raise ConflictError(
            "This movement posted a cost difference; correct the stock with an adjustment."
        )

    bal = lock_or_create_balance(
        db, item_id=movement.item_id, location_id=movement.location_id
    )
    if bal.quantity_on_hand < Decimal("0"):
        raise ConflictError(
            "Stock is below zero; correct it with a stock adjustment before deleting movements."
        )
    new_on_hand = bal.quantity_on_hand - movement.quantity_delta
    if new_on_hand < Decimal("0") or new_on_hand < bal.quantity_reserved:
        raise ConflictError(
            "Cannot delete this movement because that stock has already been used or reserved."
        )

    assert_not_being_counted(db, [movement.item_id], movement.location_id)
    lock_item_costs(db, [movement.item_id])
    del_item = db.get(InventoryItem, movement.item_id)
    if (
        del_item is not None
        and movement.movement_type
        in {MovementType.PURCHASE_RECEIVE.value, MovementType.OPENING_BALANCE.value}
        and movement.quantity_delta > Decimal("0")
    ):
        unwind_weighted_average_cost(
            db,
            item=del_item,
            removed_qty=movement.quantity_delta,
            removed_unit_cost=movement.unit_cost,
            location_id=movement.location_id,
        )

    linked_serials = list(
        db.scalars(
            select(SerialUnit)
            .where(SerialUnit.source_movement_id == movement.id)
            .with_for_update()
        ).all()
    )
    for su in linked_serials:
        if (
            su.status != SerialStatus.IN_STOCK.value
            or su.current_location_id != movement.location_id
        ):
            raise ConflictError(
                f"Cannot delete movement because serial '{su.serial_number}' "
                f"has status '{su.status}' or moved location."
            )

    if linked_serials:
        linked_su_ids = [su.id for su in linked_serials]
        if serials_have_history(db, linked_su_ids):
            raise ConflictError(
                "Cannot delete receipt movement because its serial numbers are referenced "
                "by assembly, disassembly, or shipment history; use Reverse instead."
            )
        db.execute(delete(Barcode).where(Barcode.serial_unit_id.in_(linked_su_ids)))
        db.execute(delete(SerialUnit).where(SerialUnit.id.in_(linked_su_ids)))

    bal.quantity_on_hand = new_on_hand
    if del_item is not None:
        batch_service.undo_deleted_movement(db, del_item, movement)
        sync_item_blended_unit_cost(db, del_item)
    delta_str = str(movement.quantity_delta)
    item_id_str = str(movement.item_id)
    db.delete(movement)
    record_audit(
        db,
        actor_id=actor_id,
        action="stock.delete",
        entity_type="stock_movement",
        entity_id=str(movement_id),
        details={"item_id": item_id_str, "delta": delta_str},
    )
    db.commit()


def list_item_balances(
    db: Session,
    *,
    item_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    scope: BranchScope,
) -> list[BalanceOut]:
    """Balances of the scope's locations; a ``location_id`` outside the scope is 404."""
    if location_id is not None:
        assert_location_in_scope(db, scope, location_id)
    stmt = (
        select(InventoryBalance, InventoryItem, Location)
        .join(InventoryItem, InventoryBalance.item_id == InventoryItem.id)
        .join(Location, InventoryBalance.location_id == Location.id)
        .order_by(InventoryItem.name.asc(), Location.code.asc())
    )
    stmt = scope.filter(stmt, Location.branch_id)
    if item_id is not None:
        stmt = stmt.where(InventoryBalance.item_id == item_id)
    if location_id is not None:
        stmt = stmt.where(InventoryBalance.location_id == location_id)

    rows = db.execute(stmt).all()
    tracked = {item.id for _bal, item, _loc in rows if item.tracks_batches}
    expired: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = {}
    if tracked:
        expired_rows = db.execute(
            expired_stmt(
                BatchBalance.item_id,
                BatchBalance.location_id,
                location_id=location_id,
                item_ids=tracked,
            )
        )
        expired = {(r.item_id, r.location_id): r.quantity for r in expired_rows}
    return [
        BalanceOut(
            item_id=item.id,
            item_sku=item.sku,
            item_name=item.name,
            item_type=item.item_type,
            unit_of_measure=item.unit_of_measure,
            location_id=loc.id,
            location_code=loc.code,
            location_name=loc.name,
            branch_id=loc.branch_id,
            quantity_on_hand=bal.quantity_on_hand,
            quantity_reserved=bal.quantity_reserved,
            quantity_expired=quantity_expired,
            quantity_available=bal.quantity_on_hand - bal.quantity_reserved - quantity_expired,
            quantity_quarantined=bal.quantity_quarantined,
            quantity_in_transit=bal.quantity_in_transit,
            unit_cost=bal.unit_cost,
            stock_value=quantize_cost(bal.quantity_on_hand * bal.unit_cost),
            updated_at=bal.updated_at,
        )
        for bal, item, loc in rows
        for quantity_expired in [expired.get((item.id, loc.id), Decimal("0"))]
    ]


def list_movements(
    db: Session,
    *,
    item_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    movement_type: str | None = None,
    performed_by: uuid.UUID | None = None,
    reference_id: str | None = None,
    batch_id: uuid.UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    sort: str | None = None,
    can_see_costs: bool = True,
    page: int = 1,
    page_size: int = 25,
    scope: BranchScope,
) -> tuple[list[StockMovementOut], int]:
    """Movements of the scope's branches (``stock_movements.branch_id``)."""
    if location_id is not None:
        assert_location_in_scope(db, scope, location_id)
    filters = []
    if item_id is not None:
        filters.append(StockMovement.item_id == item_id)
    if location_id is not None:
        filters.append(StockMovement.location_id == location_id)
    if movement_type:
        filters.append(StockMovement.movement_type == movement_type)
    if performed_by is not None:
        filters.append(StockMovement.performed_by == performed_by)
    if reference_id and reference_id.strip():
        filters.append(StockMovement.reference_id.ilike(f"%{reference_id.strip()}%"))
    if batch_id is not None:
        filters.append(
            StockMovement.id.in_(
                select(StockBatchEntry.stock_movement_id).where(
                    StockBatchEntry.batch_id == batch_id,
                    StockBatchEntry.stock_movement_id.is_not(None),
                )
            )
        )
    if date_from is not None:
        filters.append(StockMovement.created_at >= date_from)
    if date_to is not None:
        filters.append(StockMovement.created_at <= date_to)

    order = order_by_sort(
        sort,
        {
            "created_at": StockMovement.created_at,
            "item": InventoryItem.sku,
            "movement_type": StockMovement.movement_type,
            "location": Location.code,
            "quantity": StockMovement.quantity_delta,
            "unit_cost": StockMovement.unit_cost,
            "total_cost": StockMovement.total_cost,
            "reference": StockMovement.reference_id,
            "user": User.username,
        },
        cost_keys=frozenset({"unit_cost", "total_cost"}),
        can_see_costs=can_see_costs,
    )
    count_stmt = scope.filter(
        select(func.count()).select_from(StockMovement), StockMovement.branch_id
    )
    if filters:
        count_stmt = count_stmt.where(*filters)
    total = int(db.scalar(count_stmt) or 0)

    stmt = (
        select(StockMovement, InventoryItem, Location, User)
        .join(InventoryItem, StockMovement.item_id == InventoryItem.id)
        .join(Location, StockMovement.location_id == Location.id)
        .join(User, StockMovement.performed_by == User.id)
    )
    stmt = scope.filter(stmt, StockMovement.branch_id)
    if filters:
        stmt = stmt.where(*filters)
    rows = db.execute(
        stmt.order_by(*order, StockMovement.created_at.desc(), StockMovement.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    batches = batch_service.describe_movements(db, (row[0].id for row in rows))
    return [
        _row_to_movement_out(m, item, loc, user, batches.get(m.id))
        for m, item, loc, user in rows
    ], total


def reconcile_balances(
    db: Session, scope: BranchScope | None = None
) -> ReconciliationResponse:
    """Verify every (item_id, location_id) balance matches SUM(stock_movements.quantity_delta).

    With a scope only the scope's locations are checked and reported. Balances and movements are
    read in one statement: a sale that is booked meanwhile is in both or in none.
    """
    ledger = (
        select(
            StockMovement.item_id,
            StockMovement.location_id,
            func.sum(StockMovement.quantity_delta).label("quantity"),
        )
        .group_by(StockMovement.item_id, StockMovement.location_id)
        .subquery()
    )
    balance_qty = func.coalesce(InventoryBalance.quantity_on_hand, 0)
    ledger_qty = func.coalesce(ledger.c.quantity, 0)
    joined = (
        select()
        .select_from(InventoryBalance)
        .join(
            ledger,
            and_(
                ledger.c.item_id == InventoryBalance.item_id,
                ledger.c.location_id == InventoryBalance.location_id,
            ),
            full=True,
        )
        .join(
            Location,
            Location.id == func.coalesce(InventoryBalance.location_id, ledger.c.location_id),
        )
        .join(
            InventoryItem,
            InventoryItem.id == func.coalesce(InventoryBalance.item_id, ledger.c.item_id),
        )
    )
    if scope is not None:
        joined = scope.filter(joined, Location.branch_id)
    checked, wrong = db.execute(
        joined.add_columns(func.count(), func.count().filter(balance_qty != ledger_qty))
    ).tuples().one()
    discrepancies = (
        [
            ReconciliationDiscrepancy(
                item_id=r.item_id,
                item_sku=r.sku,
                item_name=r.name,
                unit_of_measure=r.unit_of_measure,
                location_id=r.location_id,
                location_code=r.code,
                balance_on_hand=r.balance,
                ledger_sum=r.ledger,
                difference=r.balance - r.ledger,
            )
            for r in db.execute(
                joined.add_columns(
                    InventoryItem.id.label("item_id"),
                    InventoryItem.sku,
                    InventoryItem.name,
                    InventoryItem.unit_of_measure,
                    Location.id.label("location_id"),
                    Location.code,
                    balance_qty.label("balance"),
                    ledger_qty.label("ledger"),
                )
                .where(balance_qty != ledger_qty)
                .order_by(InventoryItem.sku, Location.code)
            )
        ]
        if wrong
        else []
    )
    batch_discrepancies = _check_batches(db, scope)
    return ReconciliationResponse(
        is_reconciled=not discrepancies and not batch_discrepancies,
        checked_pairs=checked,
        discrepancies=discrepancies,
        batch_discrepancies=batch_discrepancies,
    )


def stock_value_check(db: Session, scope: BranchScope) -> StockValueCheck:
    """Stock at cost against the inventory accounts of the ledger, both for the scope's branches.
    Only for users who may see the ledger and cost prices."""
    stock = db.scalar(
        scope.filter(
            select(func.sum(InventoryBalance.quantity_on_hand * InventoryBalance.unit_cost))
            .join(InventoryItem, InventoryItem.id == InventoryBalance.item_id)
            .join(Location, Location.id == InventoryBalance.location_id)
            .where(InventoryItem.item_type != ItemType.SERVICE.value),
            Location.branch_id,
        )
    )
    booked = db.scalar(
        select(func.sum(JournalLine.debit - JournalLine.credit))
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(
            Account.account_subtype == AccountSubtype.INVENTORY.value,
            JournalEntry.status.in_([JournalStatus.POSTED.value, JournalStatus.REVERSED.value]),
            scope.clause(JournalLine.branch_id),
        )
    )
    stock_value = quantize_money(Decimal(stock or 0))
    ledger_value = quantize_money(Decimal(booked or 0))
    return StockValueCheck(
        stock_value=stock_value,
        ledger_value=ledger_value,
        difference=stock_value - ledger_value,
    )


def _check_batches(db: Session, scope: BranchScope | None) -> list[BatchDiscrepancy]:
    """The batches of a tracked item add up to on hand (of another item: to nothing), every batch
    quantity is the sum of its entries, and the batches of a movement add up to the movement."""
    out: list[BatchDiscrepancy] = []

    def add(check: str, stmt: Any) -> None:
        """``stmt`` gives item, location, expected and actual quantity, batch and movement."""
        found = stmt.subquery()
        rows = (
            select(found, InventoryItem.sku, Location.code, ItemBatch.batch_no)
            .join(InventoryItem, InventoryItem.id == found.c.item_id)
            .join(Location, Location.id == found.c.location_id)
            .outerjoin(ItemBatch, ItemBatch.id == found.c.batch_id)
            .where(found.c.expected != found.c.actual)
            .order_by(InventoryItem.sku, Location.code, ItemBatch.batch_no)
        )
        if scope is not None:
            rows = scope.filter(rows, Location.branch_id)
        out.extend(
            BatchDiscrepancy(
                check=check,
                item_id=r.item_id,
                item_sku=r.sku,
                location_id=r.location_id,
                location_code=r.code,
                batch_no=r.batch_no,
                movement_id=r.movement_id,
                expected=r.expected,
                actual=r.actual,
            )
            for r in db.execute(rows)
        )

    nothing = cast(null(), PG_UUID(as_uuid=True))
    in_batches = (
        select(
            BatchBalance.item_id,
            BatchBalance.location_id,
            func.sum(BatchBalance.quantity).label("quantity"),
        )
        .group_by(BatchBalance.item_id, BatchBalance.location_id)
        .subquery()
    )
    add(
        "balance",
        select(
            InventoryItem.id.label("item_id"),
            func.coalesce(InventoryBalance.location_id, in_batches.c.location_id).label(
                "location_id"
            ),
            case(
                (
                    or_(InventoryItem.track_batch, InventoryItem.track_expiry),
                    func.coalesce(InventoryBalance.quantity_on_hand, 0),
                ),
                else_=0,
            ).label("expected"),
            func.coalesce(in_batches.c.quantity, 0).label("actual"),
            nothing.label("batch_id"),
            nothing.label("movement_id"),
        )
        .select_from(InventoryBalance)
        .join(
            in_batches,
            and_(
                in_batches.c.item_id == InventoryBalance.item_id,
                in_batches.c.location_id == InventoryBalance.location_id,
            ),
            full=True,
        )
        .join(
            InventoryItem,
            InventoryItem.id == func.coalesce(InventoryBalance.item_id, in_batches.c.item_id),
        ),
    )

    entries = (
        select(
            StockBatchEntry.batch_id,
            StockBatchEntry.location_id,
            StockBatchEntry.item_id,
            func.sum(StockBatchEntry.quantity_delta).label("quantity"),
        )
        .group_by(StockBatchEntry.batch_id, StockBatchEntry.location_id, StockBatchEntry.item_id)
        .subquery()
    )
    add(
        "entries",
        select(
            func.coalesce(BatchBalance.item_id, entries.c.item_id).label("item_id"),
            func.coalesce(BatchBalance.location_id, entries.c.location_id).label("location_id"),
            func.coalesce(entries.c.quantity, 0).label("expected"),
            func.coalesce(BatchBalance.quantity, 0).label("actual"),
            func.coalesce(BatchBalance.batch_id, entries.c.batch_id).label("batch_id"),
            nothing.label("movement_id"),
        )
        .select_from(BatchBalance)
        .join(
            entries,
            and_(
                entries.c.batch_id == BatchBalance.batch_id,
                entries.c.location_id == BatchBalance.location_id,
            ),
            full=True,
        ),
    )

    parts = func.sum(StockBatchEntry.quantity_delta)
    add(
        "movement",
        select(
            StockMovement.item_id,
            StockMovement.location_id,
            StockMovement.quantity_delta.label("expected"),
            parts.label("actual"),
            nothing.label("batch_id"),
            StockMovement.id.label("movement_id"),
        )
        .join(StockBatchEntry, StockBatchEntry.stock_movement_id == StockMovement.id)
        .group_by(StockMovement.id)
        .having(parts != StockMovement.quantity_delta),
    )
    return out


def _load_movement_out(db: Session, movement_id: uuid.UUID) -> StockMovementOut:
    row = db.execute(
        select(StockMovement, InventoryItem, Location, User)
        .join(InventoryItem, StockMovement.item_id == InventoryItem.id)
        .join(Location, StockMovement.location_id == Location.id)
        .join(User, StockMovement.performed_by == User.id)
        .where(StockMovement.id == movement_id)
    ).one()
    m, item, loc, user = row
    batches = batch_service.describe_movements(db, [m.id])
    return _row_to_movement_out(m, item, loc, user, batches.get(m.id))


def _row_to_movement_out(
    m: StockMovement,
    item: InventoryItem,
    loc: Location,
    user: User,
    batches: list[BatchQuantityOut] | None,
) -> StockMovementOut:
    return StockMovementOut(
        id=m.id,
        item_id=m.item_id,
        item_sku=item.sku,
        item_name=item.name,
        location_id=m.location_id,
        location_code=loc.code,
        branch_id=m.branch_id,
        quantity_delta=m.quantity_delta,
        unit_of_measure=m.unit_of_measure,
        unit_cost=m.unit_cost,
        total_cost=m.total_cost,
        movement_type=m.movement_type,
        source_location_id=m.source_location_id,
        dest_location_id=m.dest_location_id,
        reference_type=m.reference_type,
        reference_id=m.reference_id,
        reversed_movement_id=m.reversed_movement_id,
        scanned_barcode=m.scanned_barcode,
        reason=m.reason,
        performed_by=m.performed_by,
        performed_by_username=user.username,
        created_at=m.created_at,
        batches=batches or [],
    )
