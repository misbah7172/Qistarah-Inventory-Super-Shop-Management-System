"""Take a whole opening stock import back, for example after a wrong cost or a wrong file.

Only while nothing else happened to its products at its places. The stock movements and the
journal stay and are reversed; the serial numbers of the import are deleted, so that the corrected
file can bring them in again, and are kept in the audit log.
"""

import uuid
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationDomainError
from app.core.sql import in_array
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    OpeningImportType,
    SerialStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.pricing import business_today
from app.models.accounting import JournalEntry, OpeningImportBatch
from app.models.barcode import Barcode
from app.models.batch import ItemBatch, StockBatchEntry
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import SerialUnit
from app.schemas.accounting import (
    JournalLineInput,
    OpeningImportBatchOut,
    OpeningImportUndoRequest,
)
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    find_open_period,
)
from app.services.audit_service import record_audit
from app.services.batch_tracking_service import CORRECT_PERMISSION
from app.services.idempotency_service import acquire_idempotency_guard, hash_request_payload
from app.services.inventory_service import (
    apply_stock_movement,
    average_out,
    lock_balances,
    lock_item_costs,
    serials_have_history,
    sync_blended_unit_costs,
)
from app.services.opening_import_common import ITEM_COSTS, finish
from app.services.opening_stock_service import Pair, lock_opening_stock
from app.services.stock_count_guard import items_being_counted
from app.services.unit_service import hold_items

ZERO = Decimal("0")
STEP = Decimal("0.0001")
NAMED = 5


def undo_opening_stock(
    db: Session,
    batch_id: uuid.UUID,
    payload: OpeningImportUndoRequest,
    *,
    actor_id: uuid.UUID,
    actor: PermissionHolder,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> OpeningImportBatchOut:
    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    batch = db.get(OpeningImportBatch, batch_id)
    _assert_may_undo(batch, scope)
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    idempotency_scope = f"undo_import:{batch_id}"
    cached = acquire_idempotency_guard(
        db, scope=idempotency_scope, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return OpeningImportBatchOut.model_validate(cached)

    lock_opening_stock(db)
    batch = db.scalar(
        select(OpeningImportBatch)
        .where(OpeningImportBatch.id == batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert batch is not None
    if batch.undone_at is not None:
        raise ConflictError(f"Import {batch.batch_code} was already undone")
    movements = _movements(db, batch)
    item_ids = {m.item_id for m in movements}
    hold_items(db, item_ids)
    # Kept in a variable: the session forgets rows nobody holds, and every movement reads its place.
    places = db.scalars(
        select(Location)
        .where(in_array(Location.id, {m.location_id for m in movements}))
        .order_by(Location.id)
        .with_for_update(read=True, of=Location)
    ).all()
    balances = lock_balances(db, {(m.item_id, m.location_id) for m in movements})
    lock_item_costs(db, item_ids)
    products = select(InventoryItem).where(in_array(InventoryItem.id, item_ids))
    items = {i.id: i for i in db.scalars(products)}
    if batch.as_of_date is not None:
        find_open_period(db, batch.as_of_date)
    _assert_untouched(db, batch, movements, balances, items)
    _assert_may_undo_expired(db, movements, items, actor)
    serials = _serials(db, movements)

    # Imports from before phase 40 have no costs to go back to.
    item_costs: dict[str, list[str]] | None = batch.summary.get(ITEM_COSTS)
    _take_costs_out(movements, balances, items, is_exact=item_costs is not None)
    for movement in movements:
        apply_stock_movement(
            db,
            item=items[movement.item_id],
            location_id=movement.location_id,
            quantity_delta=-movement.quantity_delta,
            movement_type=MovementType.REVERSAL,
            performed_by=actor_id,
            source_location_id=movement.location_id,
            reference_type=MovementReferenceType.REVERSAL,
            reference_id=str(movement.id),
            reversed_movement_id=movement.id,
            unit_cost=movement.unit_cost,
            total_cost=-(movement.total_cost or ZERO),
            reason=f"Import {batch.batch_code} undone: {payload.reason}",
            locked=balances[movement.item_id, movement.location_id],
        )
    sync_blended_unit_costs(db, items.values())
    restored = _restore_item_costs(db, batch, movements, items, item_costs or {})
    if serials:
        ids = {s.id for s in serials}
        db.execute(delete(Barcode).where(in_array(Barcode.serial_unit_id, ids)))
        db.execute(delete(SerialUnit).where(in_array(SerialUnit.id, ids)))
    journal = _reverse_journal(db, batch, movements, payload.reason, actor_id=actor_id)

    batch.undone_at = datetime.now(UTC)
    batch.undone_by = actor_id
    batch.undo_reason = payload.reason
    batch.undo_journal_entry_id = journal.id if journal is not None else None
    numbers: dict[str, list[str]] = defaultdict(list)
    for serial in serials:
        numbers[items[serial.item_id].sku].append(serial.serial_number)
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.undo_opening_stock",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={
            "batch_code": batch.batch_code,
            "reason": payload.reason,
            "movements": len(movements),
            "warehouses": sorted(p.code for p in places),
            "total_value": str(batch.total_value),
            "journal_entry_number": journal.entry_number if journal is not None else None,
            "deleted_serial_numbers": numbers,
            "restored_costs_of": restored,
        },
    )
    db.flush()
    return finish(
        db, batch, scope=idempotency_scope, key=idempotency_key, request_hash=req_hash,
        actor_id=actor_id, status_code=200,
    )


def _assert_may_undo(batch: OpeningImportBatch | None, scope: BranchScope) -> None:
    """The same imports as in the list; writing needs the right active branch."""
    if batch is None:
        raise NotFoundError("Import not found")
    if batch.import_type != OpeningImportType.OPENING_STOCK.value:
        if batch.import_type == OpeningImportType.OPENING_ACCOUNTS.value:
            scope.assert_visible(batch.branch_id, "Import not found")
        raise ValidationDomainError(
            "Only opening stock can be undone here. Reverse the journal of account balances; "
            "correct products and barcodes on the item page"
        )
    if batch.branch_id is None:
        if not scope.is_group:
            raise NotFoundError("Import not found")
        if not scope.is_all:
            raise ValidationDomainError(
                "This import has stock of several branches; choose 'All branches' to undo it"
            )
        return
    scope.assert_visible(batch.branch_id, "Import not found")


def _movements(db: Session, batch: OpeningImportBatch) -> list[StockMovement]:
    movements = list(
        db.scalars(
            select(StockMovement)
            .where(
                StockMovement.reference_type == MovementReferenceType.OPENING.value,
                StockMovement.reference_id == batch.batch_code,
                StockMovement.movement_type == MovementType.OPENING_BALANCE.value,
            )
            .order_by(StockMovement.item_id, StockMovement.location_id, StockMovement.created_at)
        )
    )
    if (
        len(movements) != batch.row_count
        or sum((m.total_cost or ZERO for m in movements), ZERO) != batch.total_value
    ):
        # Before phase 40, "Receive Stock" could use the number of an import as its reference.
        raise ConflictError(
            f"Import {batch.batch_code} cannot be undone: its stock movements do not match the "
            "import. Correct the stock with a stock adjustment"
        )
    return movements


def _assert_may_undo_expired(
    db: Session,
    movements: list[StockMovement],
    items: dict[uuid.UUID, InventoryItem],
    actor: PermissionHolder,
) -> None:
    """Undoing expired goods and importing them again with a later date is a correction of the
    date, which only the owner may do."""
    if has_permission(actor, CORRECT_PERMISSION):
        return
    expired = db.scalars(
        select(ItemBatch.item_id)
        .join(StockBatchEntry, StockBatchEntry.batch_id == ItemBatch.id)
        .where(
            in_array(StockBatchEntry.stock_movement_id, {m.id for m in movements}),
            ItemBatch.expiry_date < business_today(),
        )
        .distinct()
    )
    if skus := {items[i].sku for i in expired}:
        raise ForbiddenError(
            f"This import has expired goods: {_names(skus)}. Only the owner can undo it"
        )


def _refuse(skus: set[str], why: str) -> None:
    if not skus:
        return
    raise ConflictError(f"This import cannot be undone: {why}: {_names(skus)}")


def _names(skus: set[str]) -> str:
    names = ", ".join(f"'{sku}'" for sku in sorted(skus)[:NAMED])
    return names + (f" and {len(skus) - NAMED} more" if len(skus) > NAMED else "")


def _assert_untouched(
    db: Session,
    batch: OpeningImportBatch,
    movements: list[StockMovement],
    balances: dict[Pair, InventoryBalance],
    items: dict[uuid.UUID, InventoryItem],
) -> None:
    """The balances are locked, so nothing can happen to these goods in the meantime."""
    since: dict[Pair, StockMovement] = {}
    for movement in movements:
        first = since.setdefault((movement.item_id, movement.location_id), movement)
        if movement.created_at < first.created_at:
            since[movement.item_id, movement.location_id] = movement
    places = {p[1] for p in since}
    own = {m.id for m in movements}

    moved: set[str] = set()
    for model, own_rows in (
        (StockMovement, StockMovement.id),
        (StockBatchEntry, StockBatchEntry.stock_movement_id),
    ):
        latest = db.execute(
            select(model.item_id, model.location_id, func.max(model.created_at))
            .where(
                in_array(model.item_id, set(items)),
                in_array(model.location_id, places),
                own_rows.is_(None) | ~in_array(own_rows, own),
            )
            .group_by(model.item_id, model.location_id)
        ).tuples()
        moved |= {
            items[item_id].sku
            for item_id, location_id, last in latest
            if (item_id, location_id) in since
            and last >= since[item_id, location_id].created_at
        }
    _refuse(moved, "these products were sold, moved or corrected since")
    _refuse(
        {items[p[0]].sku for p, b in balances.items() if b.quantity_reserved != ZERO},
        "these products are reserved",
    )
    for place in places:
        for refusal in items_being_counted(
            db, {i for i, location_id in since if location_id == place}, place
        ).values():
            raise refusal


def _serials(db: Session, movements: list[StockMovement]) -> list[SerialUnit]:
    """Serial numbers that the import made, locked; only without any history of their own."""
    places = {m.id: m.location_id for m in movements}
    serials = list(
        db.scalars(
            select(SerialUnit)
            .where(in_array(SerialUnit.source_movement_id, set(places)))
            .order_by(SerialUnit.id)
            .with_for_update(of=SerialUnit)
            .execution_options(populate_existing=True)
        )
    )
    if not serials:
        return []
    for serial in serials:
        if (
            serial.status != SerialStatus.IN_STOCK.value
            or serial.source_movement_id is None
            or serial.current_location_id != places[serial.source_movement_id]
        ):
            raise ConflictError(
                f"This import cannot be undone: serial number '{serial.serial_number}' is "
                f"'{serial.status}' or was moved"
            )
    ids = {s.id for s in serials}
    if serials_have_history(db, ids):
        raise ConflictError(
            "This import cannot be undone: its serial numbers are used in an assembly, "
            "disassembly or shipment"
        )
    extra = db.scalar(
        select(Barcode.barcode_value)
        .join(SerialUnit, SerialUnit.id == Barcode.serial_unit_id)
        .where(in_array(SerialUnit.id, ids), Barcode.barcode_value != SerialUnit.serial_number)
        .limit(1)
    )
    if extra is not None:
        raise ConflictError(
            f"This import cannot be undone: barcode '{extra}' was added to one of its serial "
            "numbers"
        )
    return serials


def _take_costs_out(
    movements: list[StockMovement],
    balances: dict[Pair, InventoryBalance],
    items: dict[uuid.UUID, InventoryItem],
    *,
    is_exact: bool,
) -> None:
    """Average cost as it was before the import; refused when the stock is not worth any more what
    the import booked, because a bill changed its cost.

    ``is_exact``: the import booked the average cost. Before phase 40 it booked quantity x cost of
    each row, which differs from the stock value by the rounding of the average."""
    quantities: dict[Pair, Decimal] = defaultdict(Decimal)
    values: dict[Pair, Decimal] = defaultdict(Decimal)
    costs: dict[Pair, Decimal | None] = {}
    for movement in movements:
        pair = movement.item_id, movement.location_id
        quantities[pair] += movement.quantity_delta
        values[pair] += movement.total_cost or ZERO
        costs[pair] = movement.unit_cost
    changed: set[str] = set()
    for pair, quantity in quantities.items():
        balance = balances[pair]
        cost = balance.unit_cost
        before = balance.quantity_on_hand * cost
        rest = balance.quantity_on_hand - quantity
        average_out(balance, quantity=quantity, value=values[pair])
        # The stored values are rounded, by less than one step in total.
        allowed = STEP
        if rest == ZERO and not is_exact:
            allowed += quantity * STEP / 2
        fall = before - rest * balance.unit_cost
        if abs(fall - values[pair]) >= allowed or (
            rest == ZERO and is_exact and cost != costs[pair]
        ):
            changed.add(items[pair[0]].sku)
    why = "the cost of these products changed since"
    if not is_exact:
        why += ", or cannot be taken out exactly because the import is from an older version"
    _refuse(changed, why)


def _restore_item_costs(
    db: Session,
    batch: OpeningImportBatch,
    movements: list[StockMovement],
    items: dict[uuid.UUID, InventoryItem],
    item_costs: dict[str, list[str]],
) -> list[str]:
    """Give products without any stock the cost they had before the import, unless it was changed
    or the product was bought, sold or moved anywhere since. The cost of the others follows from
    their stock. Returns the SKUs."""
    db.flush()
    stocked = set(
        db.scalars(
            select(InventoryBalance.item_id).where(
                in_array(InventoryBalance.item_id, set(items)),
                or_(
                    InventoryBalance.quantity_on_hand != 0,
                    InventoryBalance.quantity_in_transit != 0,
                ),
            )
        )
    )
    used = set(
        db.scalars(
            select(StockMovement.item_id)
            .where(
                in_array(StockMovement.item_id, set(items)),
                StockMovement.created_at >= min(m.created_at for m in movements),
                StockMovement.movement_type.not_in(
                    [MovementType.OPENING_BALANCE.value, MovementType.REVERSAL.value]
                ),
            )
            .distinct()
        )
    )
    restored = []
    for item_id, item in items.items():
        if item_id in stocked or item_id in used or str(item_id) not in item_costs:
            continue
        before, after = (Decimal(cost) for cost in item_costs[str(item_id)])
        if item.unit_cost == after != before:
            item.unit_cost = before
            restored.append(item.sku)
    _pass_costs_on(db, batch, {str(i): items[i].unit_cost for i in stocked}, item_costs)
    return sorted(restored)


def _pass_costs_on(
    db: Session,
    batch: OpeningImportBatch,
    costs_now: dict[str, Decimal],
    item_costs: dict[str, list[str]],
) -> None:
    """The other imports of these products can be undone in any order: the last one gives back the
    cost from before the first one."""
    others = db.scalars(
        select(OpeningImportBatch).where(
            OpeningImportBatch.import_type == OpeningImportType.OPENING_STOCK.value,
            OpeningImportBatch.undone_at.is_(None),
            OpeningImportBatch.id != batch.id,
        )
    )
    for other in others:
        costs: dict[str, list[str]] = other.summary.get(ITEM_COSTS) or {}
        changed = {}
        for item_id in costs.keys() & costs_now.keys():
            before = costs[item_id][0]
            if other.created_at > batch.created_at and item_id in item_costs:
                before = item_costs[item_id][0]
            changed[item_id] = [before, str(costs_now[item_id])]
        if changed:
            other.summary = {**other.summary, ITEM_COSTS: {**costs, **changed}}


def _reverse_journal(
    db: Session,
    batch: OpeningImportBatch,
    movements: list[StockMovement],
    reason: str,
    *,
    actor_id: uuid.UUID,
) -> JournalEntry | None:
    """The journal the other way round on its own date; None for goods without value."""
    if batch.journal_entry_id is None:
        return None
    original = db.scalar(
        select(JournalEntry)
        .options(selectinload(JournalEntry.lines))
        .where(JournalEntry.id == batch.journal_entry_id)
    )
    assert original is not None
    journal = create_and_post_journal_entry(
        db,
        entry_date=original.entry_date,
        memo=f"Opening stock import {batch.batch_code} undone: {reason}",
        lines=[
            JournalLineInput(
                account_id=ln.account_id,
                debit=ln.credit,
                credit=ln.debit,
                recipient_id=ln.recipient_id,
                location_id=ln.location_id,
                item_id=ln.item_id,
                branch_id=ln.branch_id,
                description=f"Reversal of {original.entry_number}: {ln.description or ''}".strip(),
            )
            for ln in original.lines
        ],
        source_type=JournalSourceType.REVERSAL,
        source_id=str(batch.id),
        source_reference=batch.batch_code,
        reversed_entry_id=original.id,
        is_opening=True,
        actor_id=actor_id,
        branch_id=original.branch_id,
        commit=False,
    )
    original.status = JournalStatus.REVERSED.value
    db.execute(
        update(StockMovement)
        .where(in_array(StockMovement.reversed_movement_id, {m.id for m in movements}))
        .values(journal_entry_id=journal.id)
        .execution_options(synchronize_session=False)
    )
    return journal
