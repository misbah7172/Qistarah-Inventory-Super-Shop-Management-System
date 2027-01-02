"""Inter-warehouse stock transfer service: Dispatch -> In-Transit (1210) -> Receive / Shortfall."""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.batches import Part, plain, remaining
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    SerialStatus,
    StockTransferStatus,
)
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.auth import User
from app.models.barcode import Barcode
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import SerialUnit
from app.models.transfer import (
    StockTransfer,
    StockTransferLine,
    StockTransferReceipt,
    StockTransferReceiptLine,
)
from app.schemas.accounting import JournalLineInput
from app.schemas.batches import BatchQuantityOut
from app.schemas.transfer import (
    InTransitQtyDiscrepancy,
    StockTransferCancelRequest,
    StockTransferCreateRequest,
    StockTransferLineOut,
    StockTransferOut,
    StockTransferReceiptLineOut,
    StockTransferReceiptOut,
    StockTransferReceiveRequest,
    StockTransferShortfallCloseRequest,
    TransferDestinationOut,
    TransferReconciliationOut,
)
from app.services import batch_service
from app.services.accounting_service import (
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_destination_location, assert_location_in_scope
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    ensure_stock_tracked_item,
    get_warehouse_unit_cost,
    lock_item_costs,
    lock_or_create_balance,
    normalize_serial_list,
    pick_in_stock_serials_for_location,
    quantize_cost,
    update_weighted_average_cost,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.unit_service import hold_items, quantity_out, resolve_quantity, snapshot_of


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


_TRANSFER_NOT_FOUND = "Stock transfer not found"


def _transfer_scope_clause(scope: BranchScope) -> Any:
    """A transfer is visible when its source OR destination branch is in the scope."""
    return or_(
        scope.clause(StockTransfer.source_branch_id), scope.clause(StockTransfer.dest_branch_id)
    )


def _assert_transfer_in_scope(
    db: Session,
    scope: BranchScope,
    transfer_id: uuid.UUID,
    *,
    acting_side: str | None = None,
) -> None:
    """404 when neither branch of the transfer is in scope.

    ``acting_side`` (``"source"`` or ``"dest"``) marks a mutation: it needs one active branch,
    and that branch must be the transfer's source (create/dispatch/cancel) or destination
    (receive/close shortfall) branch, else 422. Runs before idempotency guards so a replayed
    key cannot return another branch's transfer.
    """
    if acting_side is not None:
        scope.require_write_branch()
    row = db.execute(
        select(StockTransfer.source_branch_id, StockTransfer.dest_branch_id).where(
            StockTransfer.id == transfer_id
        )
    ).one_or_none()
    if row is None or not (scope.is_visible(row[0]) or scope.is_visible(row[1])):
        raise NotFoundError(_TRANSFER_NOT_FOUND)
    if acting_side == "source" and scope.active_branch_id != row[0]:
        raise ValidationDomainError(
            "Only the source branch can perform this action; switch to the source branch"
        )
    if acting_side == "dest" and scope.active_branch_id != row[1]:
        raise ValidationDomainError(
            "Only the destination branch can perform this action; "
            "switch to the destination branch"
        )


def list_destination_locations(db: Session) -> list[TransferDestinationOut]:
    """Active locations of every active branch: valid destinations of an inter-branch transfer.

    Deliberately not scope-filtered (a branch user must be able to send stock to any branch);
    it exposes only location/branch codes and names, no stock figures.
    """
    rows = db.execute(
        select(Location, Branch)
        .join(Branch, Branch.id == Location.branch_id)
        .where(Location.is_active.is_(True), Branch.is_active.is_(True))
        .order_by(Branch.is_head_office.desc(), Branch.code.asc(), Location.code.asc())
    ).all()
    return [
        TransferDestinationOut(
            id=loc.id,
            code=loc.code,
            name=loc.name,
            location_type=loc.location_type,
            branch_id=branch.id,
            branch_code=branch.code,
            branch_name=branch.name,
        )
        for loc, branch in rows
    ]


def _load_transfer(db: Session, transfer_id: uuid.UUID) -> StockTransfer:
    db.flush()
    transfer = db.scalar(
        select(StockTransfer)
        .options(
            selectinload(StockTransfer.lines),
            selectinload(StockTransfer.receipts).selectinload(
                StockTransferReceipt.lines
            ),
        )
        .execution_options(populate_existing=True)
        .where(StockTransfer.id == transfer_id)
    )
    if transfer is None:
        raise NotFoundError("Stock transfer not found")
    return transfer


def _open_batches(
    db: Session, lines: Iterable[StockTransferLine]
) -> dict[uuid.UUID, list[Part]]:
    """Dispatched and not received, per line of goods with batches."""
    by_line = {ln.id: ln.dispatch_movement_id for ln in lines if ln.dispatch_movement_id}
    receipts = db.execute(
        select(
            StockTransferReceiptLine.transfer_line_id, StockTransferReceiptLine.stock_movement_id
        ).where(StockTransferReceiptLine.transfer_line_id.in_(by_line))
    ).all()
    parts = batch_service.parts_of_movements(
        db, [*by_line.values(), *(r.stock_movement_id for r in receipts)]
    )
    received: dict[uuid.UUID, list[Part]] = {}
    for r in receipts:
        received.setdefault(r.transfer_line_id, []).extend(parts.get(r.stock_movement_id, []))
    return {
        line_id: [
            Part(b, q)
            for b, q in remaining(parts[movement_id], received.get(line_id, [])).items()
        ]
        for line_id, movement_id in by_line.items()
        if movement_id in parts
    }


def _transfer_batches(
    db: Session, transfers: Sequence[StockTransfer]
) -> tuple[dict[Any, list[BatchQuantityOut]], dict[Any, list[BatchQuantityOut]]]:
    """Batches of the lines and receipt lines (by their id), and what is still open per line."""
    movements = {
        ln.id: ln.dispatch_movement_id
        for tr in transfers
        for ln in tr.lines
        if ln.dispatch_movement_id
    } | {
        rl.id: rl.stock_movement_id
        for tr in transfers
        for rec in tr.receipts
        for rl in rec.lines
        if rl.stock_movement_id
    }
    moved = batch_service.parts_of_movements(db, movements.values())
    parts = {
        ln.id: batch_service.from_json(ln.batch_choices)
        for tr in transfers
        for ln in tr.lines
        if ln.dispatch_movement_id is None
    } | {key: moved.get(movement_id) for key, movement_id in movements.items()}
    left = _open_batches(
        db,
        [
            ln
            for tr in transfers
            if tr.status != StockTransferStatus.CANCELLED.value
            for ln in tr.lines
        ],
    )
    return batch_service.describe(db, parts), batch_service.describe(db, left)


def _to_transfer_out(db: Session, transfer: StockTransfer) -> StockTransferOut:
    return _to_transfers_out(db, [transfer])[0]


def _to_transfers_out(
    db: Session, transfers: Sequence[StockTransfer]
) -> list[StockTransferOut]:
    """Everything the transfers need is read once for all of them."""
    receipts = [rec for tr in transfers for rec in tr.receipts]
    names = _TransferNames(
        locations={
            loc.id: loc
            for loc in db.scalars(
                select(Location).where(
                    Location.id.in_(
                        {tr.source_location_id for tr in transfers}
                        | {tr.dest_location_id for tr in transfers}
                    )
                )
            )
        },
        branches={
            b.id: b
            for b in db.scalars(
                select(Branch).where(
                    Branch.id.in_(
                        {tr.source_branch_id for tr in transfers}
                        | {tr.dest_branch_id for tr in transfers}
                    )
                )
            )
        },
        items={
            i.id: i
            for i in db.scalars(
                select(InventoryItem).where(
                    InventoryItem.id.in_(
                        {ln.item_id for tr in transfers for ln in tr.lines}
                        | {rl.item_id for rec in receipts for rl in rec.lines}
                    )
                )
            )
        },
        users=dict(
            db.execute(
                select(User.id, User.username).where(
                    User.id.in_(
                        {
                            user_id
                            for tr in transfers
                            for user_id in (
                                tr.created_by,
                                tr.dispatched_by,
                                tr.shortfall_closed_by,
                                tr.cancelled_by,
                            )
                            if user_id is not None
                        }
                        | {rec.received_by for rec in receipts}
                    )
                )
            )
            .tuples()
            .all()
        ),
    )
    batches, batches_open = _transfer_batches(db, transfers)
    return [_transfer_out(tr, names, batches, batches_open) for tr in transfers]


@dataclass(frozen=True)
class _TransferNames:
    locations: dict[uuid.UUID, Location]
    branches: dict[uuid.UUID, Branch]
    items: dict[uuid.UUID, InventoryItem]
    users: dict[uuid.UUID, str]


def _transfer_out(
    transfer: StockTransfer,
    names: _TransferNames,
    batches: dict[Any, list[BatchQuantityOut]],
    batches_open: dict[Any, list[BatchQuantityOut]],
) -> StockTransferOut:
    items, users = names.items, names.users
    src = names.locations.get(transfer.source_location_id)
    dst = names.locations.get(transfer.dest_location_id)
    src_branch = names.branches.get(transfer.source_branch_id)
    dst_branch = names.branches.get(transfer.dest_branch_id)
    lines_out: list[StockTransferLineOut] = []
    for ln in transfer.lines:
        item = items.get(ln.item_id)
        remaining = max(
            Decimal("0"),
            ln.quantity_dispatched - ln.quantity_received - ln.quantity_shortfall,
        )
        lines_out.append(
            StockTransferLineOut(
                id=ln.id,
                item_id=ln.item_id,
                item_sku=item.sku if item else "",
                item_name=item.name if item else "",
                unit_of_measure=item.unit_of_measure if item else "pcs",
                is_serialized=item.is_serialized if item else False,
                quantity_requested=ln.quantity_requested,
                quantity_dispatched=ln.quantity_dispatched,
                quantity_received=ln.quantity_received,
                quantity_shortfall=ln.quantity_shortfall,
                quantity_remaining=remaining,
                entry=quantity_out(ln),
                unit_cost=ln.unit_cost,
                line_dispatched_value=quantize_money(
                    ln.quantity_dispatched * ln.unit_cost
                ),
                requested_serials=list(ln.requested_serials or []),
                dispatched_serials=list(ln.dispatched_serials or []),
                received_serials=list(ln.received_serials or []),
                shortfall_serials=list(ln.shortfall_serials or []),
                tracks_batches=item.tracks_batches if item else False,
                batches=batches.get(ln.id, []),
                batches_remaining=batches_open.get(ln.id, []),
                dispatch_movement_id=ln.dispatch_movement_id,
            )
        )

    receipts_out: list[StockTransferReceiptOut] = []
    for rec in sorted(transfer.receipts, key=lambda r: r.created_at):
        rl_out: list[StockTransferReceiptLineOut] = []
        for rl in rec.lines:
            item = items.get(rl.item_id)
            rl_out.append(
                StockTransferReceiptLineOut(
                    id=rl.id,
                    transfer_line_id=rl.transfer_line_id,
                    item_id=rl.item_id,
                    item_sku=item.sku if item else "",
                    item_name=item.name if item else "",
                    unit_of_measure=item.unit_of_measure if item else "",
                    quantity_received=rl.quantity_received,
                    entry=quantity_out(rl),
                    unit_cost=rl.unit_cost,
                    received_serials=list(rl.received_serials or []),
                    batches=batches.get(rl.id, []),
                    stock_movement_id=rl.stock_movement_id,
                )
            )
        receipts_out.append(
            StockTransferReceiptOut(
                id=rec.id,
                receipt_number=rec.receipt_number,
                received_date=rec.received_date,
                received_by=rec.received_by,
                received_by_username=users.get(rec.received_by, ""),
                notes=rec.notes,
                journal_entry_id=rec.journal_entry_id,
                created_at=rec.created_at,
                lines=rl_out,
            )
        )

    return StockTransferOut(
        id=transfer.id,
        transfer_number=transfer.transfer_number,
        source_location_id=transfer.source_location_id,
        source_location_code=src.code if src else "",
        source_location_name=src.name if src else "",
        dest_location_id=transfer.dest_location_id,
        dest_location_code=dst.code if dst else "",
        dest_location_name=dst.name if dst else "",
        source_branch_id=transfer.source_branch_id,
        source_branch_code=src_branch.code if src_branch else "",
        source_branch_name=src_branch.name if src_branch else "",
        dest_branch_id=transfer.dest_branch_id,
        dest_branch_code=dst_branch.code if dst_branch else "",
        dest_branch_name=dst_branch.name if dst_branch else "",
        status=transfer.status,
        transfer_date=transfer.transfer_date,
        notes=transfer.notes,
        shortfall_reason=transfer.shortfall_reason,
        cancel_reason=transfer.cancel_reason,
        total_dispatched_value=transfer.total_dispatched_value,
        total_received_value=transfer.total_received_value,
        total_shortfall_value=transfer.total_shortfall_value,
        dispatch_journal_entry_id=transfer.dispatch_journal_entry_id,
        shortfall_journal_entry_id=transfer.shortfall_journal_entry_id,
        cancel_journal_entry_id=transfer.cancel_journal_entry_id,
        created_by=transfer.created_by,
        created_by_username=users.get(transfer.created_by, ""),
        dispatched_by=transfer.dispatched_by,
        dispatched_by_username=(
            users.get(transfer.dispatched_by) if transfer.dispatched_by else None
        ),
        dispatched_at=transfer.dispatched_at,
        shortfall_closed_by=transfer.shortfall_closed_by,
        shortfall_closed_by_username=(
            users.get(transfer.shortfall_closed_by)
            if transfer.shortfall_closed_by
            else None
        ),
        shortfall_closed_at=transfer.shortfall_closed_at,
        cancelled_by=transfer.cancelled_by,
        cancelled_by_username=(
            users.get(transfer.cancelled_by) if transfer.cancelled_by else None
        ),
        cancelled_at=transfer.cancelled_at,
        created_at=transfer.created_at,
        updated_at=transfer.updated_at,
        lines=lines_out,
        receipts=receipts_out,
    )


def list_transfers(
    db: Session,
    *,
    status_filter: str | None = None,
    location_id: uuid.UUID | None = None,
    limit: int = 100,
    scope: BranchScope,
) -> list[StockTransferOut]:
    """Transfers whose source or destination branch is in the scope."""
    stmt = (
        select(StockTransfer)
        .options(
            selectinload(StockTransfer.lines),
            selectinload(StockTransfer.receipts).selectinload(
                StockTransferReceipt.lines
            ),
        )
        .order_by(StockTransfer.created_at.desc())
        .limit(limit)
    )
    stmt = stmt.where(_transfer_scope_clause(scope))
    if status_filter:
        stmt = stmt.where(StockTransfer.status == status_filter)
    if location_id is not None:
        stmt = stmt.where(
            (StockTransfer.source_location_id == location_id)
            | (StockTransfer.dest_location_id == location_id)
        )
    rows = list(db.scalars(stmt).all())
    return _to_transfers_out(db, rows)


def get_transfer(
    db: Session, transfer_id: uuid.UUID, *, scope: BranchScope
) -> StockTransferOut:
    _assert_transfer_in_scope(db, scope, transfer_id)
    return _to_transfer_out(db, _load_transfer(db, transfer_id))


def create_transfer(
    db: Session,
    payload: StockTransferCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Create a Draft transfer (optionally dispatching immediately).

    The source location must be in the active write branch; the destination may be any
    active location of any active branch (inter-branch transfer).
    """
    source_branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(source_branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, key=idempotency_key, scope="xfr_create", request_hash=req_hash
    )
    if cached is not None:
        return StockTransferOut.model_validate(cached)

    if payload.source_location_id == payload.dest_location_id:
        raise ValidationDomainError("Source and destination locations must be different")

    source_loc = assert_location_in_scope(
        db,
        scope,
        payload.source_location_id,
        for_write=True,
        message="Active source location not found",
    )
    if not source_loc.is_active:
        raise NotFoundError("Active source location not found")
    dest_loc = assert_destination_location(
        db, payload.dest_location_id, message="Active destination location not found"
    )

    seen_items: set[uuid.UUID] = set()
    lines_to_create: list[StockTransferLine] = []
    hold_items(db, (ln_in.item_id for ln_in in payload.lines))
    for ln_in in payload.lines:
        if ln_in.item_id in seen_items:
            raise ValidationDomainError(
                "Duplicate item in transfer order; combine quantities on one line"
            )
        seen_items.add(ln_in.item_id)

        item = db.get(InventoryItem, ln_in.item_id)
        if item is None:
            raise NotFoundError("Inventory item not found")
        if item.is_archived:
            raise ValidationDomainError(
                f"Archived item '{item.sku}' cannot be transferred"
            )
        ensure_stock_tracked_item(item, "stock transfer")
        entered = resolve_quantity(db, item, quantity=ln_in.quantity, entry=ln_in.entry)
        quantity = entered.quantity

        cleaned_serials: list[str] = []
        if item.is_serialized:
            if ln_in.serial_numbers:
                picked = pick_in_stock_serials_for_location(
                    db,
                    item=item,
                    location=source_loc,
                    quantity=quantity,
                    requested_serials=ln_in.serial_numbers,
                )
                cleaned_serials = [su.serial_number for su in picked]
        elif normalize_serial_list(ln_in.serial_numbers):
            raise ValidationDomainError(
                f"Item '{item.sku}' is not individually serialized and cannot accept serial numbers"
            )

        bal = db.scalar(
            select(InventoryBalance).where(
                InventoryBalance.item_id == item.id,
                InventoryBalance.location_id == source_loc.id,
            )
        )
        available = (bal.quantity_on_hand - bal.quantity_reserved) if bal else Decimal("0")
        if available < quantity:
            raise ConflictError(
                f"Insufficient available stock for '{item.sku}' at '{source_loc.code}': "
                f"available {available}, requested {quantity}"
            )

        lines_to_create.append(
            StockTransferLine(
                item_id=item.id,
                quantity_requested=quantity,
                **entered.columns(),
                unit_cost=get_warehouse_unit_cost(db, item=item, location_id=source_loc.id),
                requested_serials=cleaned_serials,
                batch_choices=batch_service.to_json(
                    batch_service.chosen_parts(db, item, ln_in.batches, entered)
                ),
            )
        )

    sys_settings = get_system_settings(db)
    prefix = sys_settings.transfer_prefix or "QST-XFR"
    xfr_num = next_sequence_codes(db, prefix=prefix, count=1, width=5)[0]
    transfer = StockTransfer(
        transfer_number=xfr_num,
        source_location_id=source_loc.id,
        dest_location_id=dest_loc.id,
        source_branch_id=source_loc.branch_id,
        dest_branch_id=dest_loc.branch_id,
        status=StockTransferStatus.DRAFT.value,
        transfer_date=payload.transfer_date or utcnow().date(),
        notes=payload.notes.strip() if payload.notes else None,
        created_by=actor_id,
        lines=lines_to_create,
    )
    db.add(transfer)
    db.flush()

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_transfer.create",
        entity_type="stock_transfer",
        entity_id=str(transfer.id),
        details={
            "transfer_number": transfer.transfer_number,
            "source_location": source_loc.code,
            "dest_location": dest_loc.code,
            "source_branch_id": str(source_loc.branch_id),
            "dest_branch_id": str(dest_loc.branch_id),
            "line_count": len(lines_to_create),
        },
    )

    if payload.dispatch_immediately:
        _dispatch_transfer_tx(db, transfer=transfer, actor_id=actor_id)

    result = _to_transfer_out(db, _load_transfer(db, transfer.id))
    store_idempotency_result(
        db,
        scope="xfr_create",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def _dispatch_transfer_tx(
    db: Session, *, transfer: StockTransfer, actor_id: uuid.UUID
) -> None:
    """Execute Dispatch -> In-Transit inside an open DB transaction."""
    if transfer.status != StockTransferStatus.DRAFT.value:
        raise ConflictError(
            f"Transfer '{transfer.transfer_number}' is '{transfer.status}', cannot dispatch"
        )

    acc_defaults = get_settings_for_account_resolution(db)
    in_transit_acc_id = acc_defaults["inventory_in_transit"]
    if in_transit_acc_id is None:
        raise ValidationDomainError(
            "Default Inventory In-Transit account (1210) is not configured"
        )

    source_loc = db.get(Location, transfer.source_location_id)
    dest_loc = db.get(Location, transfer.dest_location_id)
    if source_loc is None or not source_loc.is_active:
        raise NotFoundError("Active source location not found")
    if dest_loc is None or not dest_loc.is_active:
        raise NotFoundError("Active destination location not found")

    lines = list(
        db.scalars(
            select(StockTransferLine)
            .where(StockTransferLine.transfer_id == transfer.id)
            .order_by(StockTransferLine.item_id.asc())
        ).all()
    )
    if not lines:
        raise ValidationDomainError("Transfer order has no lines")

    # Lock (item_id, location_id) balances deterministically across both warehouses.
    ordered_locs = sorted([source_loc.id, dest_loc.id], key=str)
    dest_balances: dict[uuid.UUID, InventoryBalance] = {}
    for line in lines:
        for lid in ordered_locs:
            bal = lock_or_create_balance(db, item_id=line.item_id, location_id=lid)
            if lid == dest_loc.id:
                dest_balances[line.item_id] = bal
    lock_item_costs(db, (line.item_id for line in lines))
    demands = []
    for line in lines:
        item = db.get(InventoryItem, line.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")
        demands.append(
            batch_service.Demand(
                key=line.id,
                item=item,
                quantity=line.quantity_requested,
                chosen=batch_service.from_json(line.batch_choices),
                expired=batch_service.Expired.CHOSEN,
            )
        )
    batches = batch_service.plan_out(db, location_id=source_loc.id, demands=demands)

    total_dispatched_val = Decimal("0")
    je_lines: list[JournalLineInput] = []
    created_movements: list[StockMovement] = []

    for line in lines:
        item = db.get(InventoryItem, line.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")
        ensure_stock_tracked_item(item, "stock transfer dispatch")

        picked = pick_in_stock_serials_for_location(
            db,
            item=item,
            location=source_loc,
            quantity=line.quantity_requested,
            requested_serials=list(line.requested_serials or []),
        )
        src_unit_cost = get_warehouse_unit_cost(db, item=item, location_id=source_loc.id)
        qty_disp = line.quantity_requested
        out_mov = apply_stock_movement(
            db,
            item=item,
            location_id=source_loc.id,
            quantity_delta=-qty_disp,
            movement_type=MovementType.TRANSFER_OUT,
            performed_by=actor_id,
            source_location_id=source_loc.id,
            dest_location_id=dest_loc.id,
            reference_type=MovementReferenceType.TRANSFER,
            reference_id=transfer.transfer_number,
            unit_cost=src_unit_cost,
            total_cost=quantize_cost(-qty_disp * src_unit_cost),
            reason=f"Transfer dispatch {transfer.transfer_number} -> {dest_loc.code}",
            lock_already_held=True,
            batches=batches.get(line.id),
        )
        db.flush()
        created_movements.append(out_mov)

        if picked:
            for su in picked:
                su.status = SerialStatus.IN_TRANSIT.value
                su.current_location_id = None
                su.notes = (
                    f"In transit on {transfer.transfer_number} "
                    f"({source_loc.code} -> {dest_loc.code})"
                )
            line.dispatched_serials = [su.serial_number for su in picked]
        else:
            line.dispatched_serials = []

        dest_balances[line.item_id].quantity_in_transit += qty_disp
        line.quantity_dispatched = qty_disp
        line.unit_cost = src_unit_cost
        line.dispatch_movement_id = out_mov.id

        line_val = quantize_money(qty_disp * src_unit_cost)
        if line_val > Decimal("0"):
            src_inv_acc_id = (
                item.inventory_account_id
                or source_loc.inventory_account_id
                or acc_defaults["inventory"]
            )
            if src_inv_acc_id is None:
                raise ValidationDomainError("Default Inventory Asset account is not configured")
            je_lines.append(
                JournalLineInput(
                    account_id=in_transit_acc_id,
                    debit=line_val,
                    credit=Decimal("0"),
                    location_id=dest_loc.id,
                    item_id=item.id,
                    description=(
                        f"{transfer.transfer_number} in-transit "
                        f"({source_loc.code} -> {dest_loc.code}): "
                        f"{qty_disp} {item.sku} @ {src_unit_cost}"
                    ),
                )
            )
            je_lines.append(
                JournalLineInput(
                    account_id=src_inv_acc_id,
                    debit=Decimal("0"),
                    credit=line_val,
                    location_id=source_loc.id,
                    item_id=item.id,
                    description=(
                        f"{transfer.transfer_number} dispatch from {source_loc.code}: {item.sku}"
                    ),
                )
            )
            total_dispatched_val = quantize_money(total_dispatched_val + line_val)

    if je_lines:
        je = create_and_post_journal_entry(
            db,
            entry_date=transfer.transfer_date,
            memo=(
                f"Transfer Dispatch {transfer.transfer_number}: "
                f"{source_loc.code} -> {dest_loc.code}"
            ),
            lines=je_lines,
            source_type=JournalSourceType.STOCK_TRANSFER,
            source_id=str(transfer.id),
            source_reference=transfer.transfer_number,
            actor_id=actor_id,
            # Dispatch is the source branch's event: its inventory moves into in-transit.
            branch_id=transfer.source_branch_id,
            commit=False,
        )
        transfer.dispatch_journal_entry_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je.id

    transfer.status = StockTransferStatus.IN_TRANSIT.value
    transfer.dispatched_by = actor_id
    transfer.dispatched_at = utcnow()
    transfer.total_dispatched_value = total_dispatched_val

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_transfer.dispatch",
        entity_type="stock_transfer",
        entity_id=str(transfer.id),
        details={
            "transfer_number": transfer.transfer_number,
            "source_location": source_loc.code,
            "dest_location": dest_loc.code,
            "total_dispatched_value": str(total_dispatched_val),
            "journal_entry_id": (
                str(transfer.dispatch_journal_entry_id)
                if transfer.dispatch_journal_entry_id
                else None
            ),
        },
    )


def dispatch_transfer(
    db: Session,
    transfer_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Dispatch a draft transfer: move stock out of source warehouse into In-Transit (1210)."""
    _assert_transfer_in_scope(db, scope, transfer_id, acting_side="source")
    req_hash = hash_request_payload({"transfer_id": str(transfer_id), "action": "dispatch"})
    disp_scope = f"xfr_dsp:{transfer_id}"
    cached = acquire_idempotency_guard(
        db,
        key=idempotency_key,
        scope=disp_scope,
        request_hash=req_hash,
    )
    if cached is not None:
        return StockTransferOut.model_validate(cached)

    transfer = db.scalar(
        select(StockTransfer).where(StockTransfer.id == transfer_id).with_for_update()
    )
    if transfer is None:
        raise NotFoundError("Stock transfer not found")

    _dispatch_transfer_tx(db, transfer=transfer, actor_id=actor_id)
    result = _to_transfer_out(db, _load_transfer(db, transfer.id))
    store_idempotency_result(
        db,
        scope=disp_scope,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def receive_transfer(
    db: Session,
    transfer_id: uuid.UUID,
    payload: StockTransferReceiveRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Receive partial or full quantities at destination warehouse, updating WAC & 1200/1210 GL.

    Only the destination branch receives. The receipt journal (header: destination branch)
    clears in-transit on the source branch and, between branches, balances each side through
    the Inter-branch Clearing account.
    """
    _assert_transfer_in_scope(db, scope, transfer_id, acting_side="dest")
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    recv_scope = f"xfr_rcv:{transfer_id}"
    cached = acquire_idempotency_guard(
        db,
        key=idempotency_key,
        scope=recv_scope,
        request_hash=req_hash,
    )
    if cached is not None:
        return StockTransferOut.model_validate(cached)

    acc_defaults = get_settings_for_account_resolution(db)
    in_transit_acc_id = acc_defaults["inventory_in_transit"]
    if in_transit_acc_id is None:
        raise ValidationDomainError(
            "Default Inventory In-Transit account (1210) is not configured"
        )

    transfer = db.scalar(
        select(StockTransfer).where(StockTransfer.id == transfer_id).with_for_update()
    )
    if transfer is None:
        raise NotFoundError("Stock transfer not found")
    if transfer.status not in {
        StockTransferStatus.IN_TRANSIT.value,
        StockTransferStatus.PARTIALLY_RECEIVED.value,
    }:
        raise ConflictError(
            f"Transfer '{transfer.transfer_number}' is '{transfer.status}', "
            "must be in_transit or partially_received to receive"
        )

    source_loc = db.get(Location, transfer.source_location_id)
    dest_loc = db.get(Location, transfer.dest_location_id)
    if source_loc is None or dest_loc is None or not dest_loc.is_active:
        raise ConflictError("Active destination warehouse is required to receive transfer")

    lines_by_id = {
        ln.id: ln
        for ln in db.scalars(
            select(StockTransferLine)
            .where(StockTransferLine.transfer_id == transfer.id)
            .order_by(StockTransferLine.item_id.asc())
        ).all()
    }
    seen_line_ids: set[uuid.UUID] = set()
    sorted_req_lines = sorted(
        payload.lines,
        key=lambda r: str(lines_by_id[r.transfer_line_id].item_id)
        if r.transfer_line_id in lines_by_id
        else str(r.transfer_line_id),
    )

    for rl_in in sorted_req_lines:
        if rl_in.transfer_line_id in seen_line_ids:
            raise ValidationDomainError(
                "Duplicate transfer_line_id in receipt payload; combine quantities per line"
            )
        seen_line_ids.add(rl_in.transfer_line_id)
        if rl_in.transfer_line_id not in lines_by_id:
            raise NotFoundError(
                f"Transfer line '{rl_in.transfer_line_id}' does not belong to "
                f"'{transfer.transfer_number}'"
            )

    hold_items(db, (lines_by_id[rl_in.transfer_line_id].item_id for rl_in in sorted_req_lines))
    dest_balances: dict[uuid.UUID, InventoryBalance] = {}
    for rl_in in sorted_req_lines:
        ln = lines_by_id[rl_in.transfer_line_id]
        dest_balances[ln.item_id] = lock_or_create_balance(
            db, item_id=ln.item_id, location_id=dest_loc.id
        )
    lock_item_costs(db, dest_balances)
    open_batches = _open_batches(db, lines_by_id.values())

    receipt_number = next_sequence_codes(db, prefix="QST-XFR-RCV", count=1, width=5)[0]
    receipt_date = payload.received_date or utcnow().date()
    receipt = StockTransferReceipt(
        transfer_id=transfer.id,
        receipt_number=receipt_number,
        received_date=receipt_date,
        received_by=actor_id,
        notes=payload.notes.strip() if payload.notes else None,
    )
    db.add(receipt)
    db.flush()

    je_lines: list[JournalLineInput] = []
    created_movements: list[StockMovement] = []
    receipt_value = Decimal("0")
    # Cost differences of goods that arrive for stock below zero; posted in the same journal.
    settlement_lines: list[JournalLineInput] = []

    for rl_in in sorted_req_lines:
        ln = lines_by_id[rl_in.transfer_line_id]
        item = db.get(InventoryItem, ln.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")

        entered = resolve_quantity(
            db,
            item,
            quantity=rl_in.quantity_received,
            entry=rl_in.entry,
            sources=(snapshot_of(ln),),
        )
        quantity = entered.quantity
        remaining_qty = (
            ln.quantity_dispatched - ln.quantity_received - ln.quantity_shortfall
        )
        if quantity > remaining_qty:
            raise ConflictError(
                f"Cannot receive {quantity} of '{item.sku}'; "
                f"only {remaining_qty} remaining in transit"
            )

        recv_sns: list[str] = []
        if item.is_serialized:
            already_handled = set(ln.received_serials or []) | set(ln.shortfall_serials or [])
            eligible = [sn for sn in (ln.dispatched_serials or []) if sn not in already_handled]
            req_sns = normalize_serial_list(rl_in.serial_numbers)
            expected = int(quantity)
            if req_sns:
                if len(req_sns) != expected:
                    raise ValidationDomainError(
                        f"Expected {expected} serial number(s) for '{item.sku}', "
                        f"got {len(req_sns)}"
                    )
                missing = [sn for sn in req_sns if sn not in eligible]
                if missing:
                    raise ConflictError(
                        f"Serial number(s) not in transit on line: {', '.join(missing)}"
                    )
                recv_sns = req_sns
            else:
                if len(eligible) < expected:
                    raise ConflictError(
                        f"Fewer eligible in-transit serials ({len(eligible)}) than "
                        f"received qty ({expected})"
                    )
                recv_sns = eligible[:expected]

            su_rows = list(
                db.scalars(
                    select(SerialUnit)
                    .where(
                        SerialUnit.item_id == item.id,
                        SerialUnit.serial_number.in_(recv_sns),
                    )
                    .with_for_update()
                ).all()
            )
            for su in su_rows:
                if su.status != SerialStatus.IN_TRANSIT.value:
                    raise ConflictError(
                        f"Serial '{su.serial_number}' status is '{su.status}', "
                        "expected 'in_transit'"
                    )
                su.status = SerialStatus.IN_STOCK.value
                su.current_location_id = dest_loc.id
                su.notes = (
                    f"Received at {dest_loc.code} via {receipt_number} "
                    f"({transfer.transfer_number})"
                )
            ln.received_serials = [*(ln.received_serials or []), *recv_sns]
        elif normalize_serial_list(rl_in.serial_numbers):
            raise ValidationDomainError(
                f"Item '{item.sku}' is not individually serialized and cannot accept serial numbers"
            )

        chosen = batch_service.chosen_parts(db, item, rl_in.batches, entered)
        batches: list[Part] | None = None
        if ln.id in open_batches and item.tracks_batches:
            batches = batch_service.pick_from_line(
                db,
                item,
                {part.batch_id: part.quantity for part in open_batches[ln.id]},
                quantity,
                chosen,
                what="on the way on this transfer",
            )

        dest_bal = dest_balances[ln.item_id]
        if dest_bal.quantity_in_transit < quantity:
            raise ConflictError(
                f"In-transit balance ({dest_bal.quantity_in_transit}) is lower than "
                f"received quantity ({quantity}) for '{item.sku}'"
            )
        dest_bal.quantity_in_transit -= quantity

        # Ensure full exact depletion of 1210 when finishing a line with no shortfall.
        line_full_val = quantize_money(ln.quantity_dispatched * ln.unit_cost)
        if (
            ln.quantity_received + quantity + ln.quantity_shortfall == ln.quantity_dispatched
            and ln.quantity_shortfall == Decimal("0")
        ):
            line_val = max(
                Decimal("0"),
                line_full_val - quantize_money(ln.quantity_received * ln.unit_cost),
            )
        else:
            line_val = quantize_money(quantity * ln.unit_cost)

        # Recalculate destination warehouse moving WAC BEFORE adding received qty.
        update_weighted_average_cost(
            db,
            item=item,
            added_qty=quantity,
            incoming_unit_cost=ln.unit_cost,
            location_id=dest_loc.id,
        )
        in_mov = apply_stock_movement(
            db,
            item=item,
            location_id=dest_loc.id,
            quantity_delta=quantity,
            movement_type=MovementType.TRANSFER_IN,
            performed_by=actor_id,
            source_location_id=source_loc.id,
            dest_location_id=dest_loc.id,
            reference_type=MovementReferenceType.TRANSFER,
            reference_id=transfer.transfer_number,
            unit_cost=ln.unit_cost,
            total_cost=line_val,
            reason=(
                f"Transfer receipt {receipt_number} "
                f"({transfer.transfer_number}) <- {source_loc.code}"
            ),
            lock_already_held=True,
            settlement_lines=settlement_lines,
            batches=batches,
        )
        db.flush()
        created_movements.append(in_mov)
        ln.quantity_received += quantity

        db.add(
            StockTransferReceiptLine(
                receipt_id=receipt.id,
                transfer_line_id=ln.id,
                item_id=ln.item_id,
                quantity_received=quantity,
                **entered.columns(),
                unit_cost=ln.unit_cost,
                received_serials=recv_sns,
                stock_movement_id=in_mov.id,
            )
        )

        if line_val > Decimal("0"):
            dest_inv_acc_id = (
                item.inventory_account_id
                or dest_loc.inventory_account_id
                or acc_defaults["inventory"]
            )
            if dest_inv_acc_id is None:
                raise ValidationDomainError("Default Inventory Asset account is not configured")
            je_lines.append(
                JournalLineInput(
                    account_id=dest_inv_acc_id,
                    debit=line_val,
                    credit=Decimal("0"),
                    location_id=dest_loc.id,
                    item_id=item.id,
                    description=(
                        f"{receipt_number} ({transfer.transfer_number}) "
                        f"received at {dest_loc.code}: "
                        f"{quantity} {item.sku}"
                    ),
                )
            )
            je_lines.append(
                JournalLineInput(
                    account_id=in_transit_acc_id,
                    debit=Decimal("0"),
                    credit=line_val,
                    location_id=dest_loc.id,
                    item_id=item.id,
                    # The in-transit value was put there by the source branch's dispatch.
                    branch_id=transfer.source_branch_id,
                    description=f"Clear in-transit for {transfer.transfer_number}: {item.sku}",
                )
            )
            transfer.total_received_value = quantize_money(
                transfer.total_received_value + line_val
            )
            receipt_value = quantize_money(receipt_value + line_val)

    if receipt_value > Decimal("0") and transfer.source_branch_id != transfer.dest_branch_id:
        # Inter-branch: each branch's half of the journal balances through the
        # Inter-branch Clearing account (source: due from destination; destination: due to
        # source). Consolidated, the two clearing lines net to zero.
        clearing_acc_id = acc_defaults["interbranch_clearing"]
        if clearing_acc_id is None:
            raise ValidationDomainError(
                "Default Inter-branch Clearing account (1495) is not configured"
            )
        je_lines.append(
            JournalLineInput(
                account_id=clearing_acc_id,
                debit=receipt_value,
                credit=Decimal("0"),
                branch_id=transfer.source_branch_id,
                description=f"{receipt_number} due from destination branch",
            )
        )
        je_lines.append(
            JournalLineInput(
                account_id=clearing_acc_id,
                debit=Decimal("0"),
                credit=receipt_value,
                branch_id=transfer.dest_branch_id,
                description=f"{receipt_number} due to source branch",
            )
        )

    je_lines.extend(settlement_lines)
    if je_lines:
        je = create_and_post_journal_entry(
            db,
            entry_date=receipt_date,
            memo=(
                f"Transfer Receipt {receipt_number} ({transfer.transfer_number}) "
                f"at {dest_loc.code}"
            ),
            lines=je_lines,
            source_type=JournalSourceType.STOCK_TRANSFER,
            source_id=str(receipt.id),
            source_reference=receipt_number,
            actor_id=actor_id,
            branch_id=transfer.dest_branch_id,
            commit=False,
        )
        receipt.journal_entry_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je.id

    all_done = all(
        (ln.quantity_received + ln.quantity_shortfall) >= ln.quantity_dispatched
        for ln in lines_by_id.values()
    )
    any_shortfall = any(
        ln.quantity_shortfall > Decimal("0") for ln in lines_by_id.values()
    )
    if all_done:
        transfer.status = (
            StockTransferStatus.SHORTFALL_CLOSED.value
            if any_shortfall
            else StockTransferStatus.RECEIVED.value
        )
    else:
        transfer.status = StockTransferStatus.PARTIALLY_RECEIVED.value

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_transfer.receive",
        entity_type="stock_transfer",
        entity_id=str(transfer.id),
        details={
            "transfer_number": transfer.transfer_number,
            "receipt_number": receipt_number,
            "dest_location": dest_loc.code,
            "status": transfer.status,
            "journal_entry_id": (
                str(receipt.journal_entry_id) if receipt.journal_entry_id else None
            ),
        },
    )
    result = _to_transfer_out(db, _load_transfer(db, transfer.id))
    store_idempotency_result(
        db,
        scope=recv_scope,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def close_shortfall(
    db: Session,
    transfer_id: uuid.UUID,
    payload: StockTransferShortfallCloseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Write off unreceived in-transit shortfall against 5100 Shrinkage & clear 1210 In-Transit.

    Closed by the destination branch (it confirms nothing more will arrive); the write-off
    (Dr Shrinkage / Cr In-Transit) is charged to the source branch, whose dispatch put the
    value in transit.
    """
    _assert_transfer_in_scope(db, scope, transfer_id, acting_side="dest")
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    sf_scope = f"xfr_sft:{transfer_id}"
    cached = acquire_idempotency_guard(
        db,
        key=idempotency_key,
        scope=sf_scope,
        request_hash=req_hash,
    )
    if cached is not None:
        return StockTransferOut.model_validate(cached)

    acc_defaults = get_settings_for_account_resolution(db)
    in_transit_acc_id = acc_defaults["inventory_in_transit"]
    adj_acc_id = acc_defaults["inventory_adj"]
    if in_transit_acc_id is None or adj_acc_id is None:
        raise ValidationDomainError(
            "Both 1210 Inventory In-Transit and 5100 Inventory Adjustment & Shrinkage "
            "accounts must be configured"
        )

    transfer = db.scalar(
        select(StockTransfer).where(StockTransfer.id == transfer_id).with_for_update()
    )
    if transfer is None:
        raise NotFoundError("Stock transfer not found")
    if transfer.status not in {
        StockTransferStatus.IN_TRANSIT.value,
        StockTransferStatus.PARTIALLY_RECEIVED.value,
    }:
        raise ConflictError(
            f"Transfer '{transfer.transfer_number}' is '{transfer.status}', "
            "no open in-transit shortfall to close"
        )

    dest_loc = db.get(Location, transfer.dest_location_id)
    if dest_loc is None:
        raise NotFoundError("Destination location not found")

    lines = list(
        db.scalars(
            select(StockTransferLine)
            .where(StockTransferLine.transfer_id == transfer.id)
            .order_by(StockTransferLine.item_id.asc())
        ).all()
    )
    open_lines = [
        ln
        for ln in lines
        if (ln.quantity_dispatched - ln.quantity_received - ln.quantity_shortfall) > Decimal("0")
    ]
    if not open_lines:
        raise ConflictError("Transfer has no remaining unreceived quantities to write off")

    dest_balances = {
        ln.item_id: lock_or_create_balance(db, item_id=ln.item_id, location_id=dest_loc.id)
        for ln in open_lines
    }
    lost_batches = batch_service.describe(db, _open_batches(db, open_lines))

    je_lines: list[JournalLineInput] = []
    shortfall_summary: list[dict[str, str]] = []
    total_shortfall_val = Decimal("0")

    for ln in open_lines:
        item = db.get(InventoryItem, ln.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")
        rem_qty = ln.quantity_dispatched - ln.quantity_received - ln.quantity_shortfall
        dest_bal = dest_balances[ln.item_id]
        if dest_bal.quantity_in_transit < rem_qty:
            raise ConflictError(
                f"In-transit balance ({dest_bal.quantity_in_transit}) is lower than "
                f"shortfall ({rem_qty}) for '{item.sku}'"
            )
        dest_bal.quantity_in_transit -= rem_qty

        short_sns: list[str] = []
        if item.is_serialized:
            already_handled = set(ln.received_serials or []) | set(ln.shortfall_serials or [])
            short_sns = [sn for sn in (ln.dispatched_serials or []) if sn not in already_handled]
            if short_sns:
                su_rows = list(
                    db.scalars(
                        select(SerialUnit)
                        .where(
                            SerialUnit.item_id == item.id,
                            SerialUnit.serial_number.in_(short_sns),
                        )
                        .with_for_update()
                    ).all()
                )
                for su in su_rows:
                    if su.status != SerialStatus.IN_TRANSIT.value:
                        raise ConflictError(
                            f"Serial '{su.serial_number}' status is '{su.status}', "
                            "expected 'in_transit'"
                        )
                    su.status = SerialStatus.SCRAPPED.value
                    su.current_location_id = None
                    su.notes = (
                        f"Transfer shortfall write-off ({transfer.transfer_number}): "
                        f"{payload.reason.strip()}"
                    )
                su_ids = [su.id for su in su_rows]
                for bc in db.scalars(
                    select(Barcode).where(Barcode.serial_unit_id.in_(su_ids))
                ).all():
                    bc.is_active = False
                ln.shortfall_serials = [*(ln.shortfall_serials or []), *short_sns]

        ln.quantity_shortfall += rem_qty
        # Exact residual in 1210 for this line so 1210 zeroes out cleanly.
        line_dispatched_val = quantize_money(ln.quantity_dispatched * ln.unit_cost)
        line_received_val = quantize_money(ln.quantity_received * ln.unit_cost)
        short_val = max(Decimal("0"), line_dispatched_val - line_received_val)

        if short_val > Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=adj_acc_id,
                    debit=short_val,
                    credit=Decimal("0"),
                    location_id=dest_loc.id,
                    item_id=item.id,
                    description=(
                        f"Transfer shortfall write-off {transfer.transfer_number} "
                        f"({item.sku} x {rem_qty}): {payload.reason.strip()}"
                    ),
                )
            )
            je_lines.append(
                JournalLineInput(
                    account_id=in_transit_acc_id,
                    debit=Decimal("0"),
                    credit=short_val,
                    location_id=dest_loc.id,
                    item_id=item.id,
                    description=(
                        f"Clear unreceived in-transit {transfer.transfer_number}: {item.sku}"
                    ),
                )
            )
            total_shortfall_val = quantize_money(total_shortfall_val + short_val)

        shortfall_summary.append(
            {
                "item_sku": item.sku,
                "shortfall_qty": str(rem_qty),
                "shortfall_value": str(short_val),
                "shortfall_serials": ",".join(short_sns),
                "shortfall_batches": ", ".join(
                    f"{b.batch_no}: {plain(b.quantity)}" for b in lost_batches.get(ln.id, [])
                ),
            }
        )

    if je_lines:
        je = create_and_post_journal_entry(
            db,
            entry_date=utcnow().date(),
            memo=(
                f"Transfer Shortfall Write-off {transfer.transfer_number}: "
                f"{payload.reason.strip()}"
            ),
            lines=je_lines,
            source_type=JournalSourceType.STOCK_TRANSFER,
            source_id=str(transfer.id),
            source_reference=transfer.transfer_number,
            actor_id=actor_id,
            # Decision: in-transit loss is charged to the source branch (owner of the goods
            # until received); the destination branch performs the close.
            branch_id=transfer.source_branch_id,
            commit=False,
        )
        transfer.shortfall_journal_entry_id = je.id

    transfer.status = StockTransferStatus.SHORTFALL_CLOSED.value
    transfer.shortfall_reason = payload.reason.strip()
    transfer.shortfall_closed_by = actor_id
    transfer.shortfall_closed_at = utcnow()
    transfer.total_shortfall_value = total_shortfall_val

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_transfer.close_shortfall",
        entity_type="stock_transfer",
        entity_id=str(transfer.id),
        details={
            "transfer_number": transfer.transfer_number,
            "reason": payload.reason.strip(),
            "source_branch_id": str(transfer.source_branch_id),
            "dest_branch_id": str(transfer.dest_branch_id),
            "charged_branch_id": str(transfer.source_branch_id),
            "total_shortfall_value": str(total_shortfall_val),
            "journal_entry_id": (
                str(transfer.shortfall_journal_entry_id)
                if transfer.shortfall_journal_entry_id
                else None
            ),
            "lines": shortfall_summary,
        },
    )
    result = _to_transfer_out(db, _load_transfer(db, transfer.id))
    store_idempotency_result(
        db,
        scope=sf_scope,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def cancel_transfer(
    db: Session,
    transfer_id: uuid.UUID,
    payload: StockTransferCancelRequest | None,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Cancel a Draft transfer, or return an unreceived In-Transit transfer back to source.

    A source-branch action; the dispatch reversal posts on the dispatch journal's branch.
    """
    _assert_transfer_in_scope(db, scope, transfer_id, acting_side="source")
    reason = (
        payload.reason.strip()
        if payload and payload.reason and payload.reason.strip()
        else "Cancelled before destination receipt"
    )
    req_hash = hash_request_payload({"transfer_id": str(transfer_id), "reason": reason})
    cancel_scope = f"xfr_cxl:{transfer_id}"
    cached = acquire_idempotency_guard(
        db,
        key=idempotency_key,
        scope=cancel_scope,
        request_hash=req_hash,
    )
    if cached is not None:
        return StockTransferOut.model_validate(cached)

    transfer = db.scalar(
        select(StockTransfer).where(StockTransfer.id == transfer_id).with_for_update()
    )
    if transfer is None:
        raise NotFoundError("Stock transfer not found")

    if transfer.status == StockTransferStatus.DRAFT.value:
        transfer.status = StockTransferStatus.CANCELLED.value
        transfer.cancel_reason = reason
        transfer.cancelled_by = actor_id
        transfer.cancelled_at = utcnow()
        record_audit(
            db,
            actor_id=actor_id,
            action="stock_transfer.cancel",
            entity_type="stock_transfer",
            entity_id=str(transfer.id),
            details={"transfer_number": transfer.transfer_number, "reason": reason},
        )
        result = _to_transfer_out(db, _load_transfer(db, transfer.id))
        store_idempotency_result(
            db,
            scope=cancel_scope,
            key=idempotency_key,
            request_hash=req_hash,
            status_code=200,
            response_body=result.model_dump(mode="json"),
            actor_id=actor_id,
        )
        db.commit()
        return result

    if transfer.status != StockTransferStatus.IN_TRANSIT.value:
        raise ConflictError(
            f"Transfer '{transfer.transfer_number}' is '{transfer.status}', "
            "cannot cancel after receipts or shortfall closure"
        )

    source_loc = db.get(Location, transfer.source_location_id)
    dest_loc = db.get(Location, transfer.dest_location_id)
    if source_loc is None or dest_loc is None:
        raise NotFoundError("Transfer warehouse location not found")

    lines = list(
        db.scalars(
            select(StockTransferLine)
            .where(StockTransferLine.transfer_id == transfer.id)
            .order_by(StockTransferLine.item_id.asc())
        ).all()
    )
    if any(
        ln.quantity_received > Decimal("0") or ln.quantity_shortfall > Decimal("0")
        for ln in lines
    ):
        raise ConflictError(
            "Partially received transfers cannot be cancelled; "
            "receive remaining units or close shortfall"
        )

    ordered_locs = sorted([source_loc.id, dest_loc.id], key=str)
    dest_balances: dict[uuid.UUID, InventoryBalance] = {}
    for ln in lines:
        for lid in ordered_locs:
            bal = lock_or_create_balance(db, item_id=ln.item_id, location_id=lid)
            if lid == dest_loc.id:
                dest_balances[ln.item_id] = bal
    lock_item_costs(db, (ln.item_id for ln in lines))

    # Stock first: a cost difference (source stock below zero) goes into the same journal.
    settlement_lines: list[JournalLineInput] = []
    returned: list[StockMovement] = []
    for ln in lines:
        item = db.get(InventoryItem, ln.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")
        dest_bal = dest_balances[ln.item_id]
        if dest_bal.quantity_in_transit < ln.quantity_dispatched:
            raise ConflictError(
                f"In-transit balance ({dest_bal.quantity_in_transit}) is lower than "
                f"dispatched qty ({ln.quantity_dispatched}) for '{item.sku}'"
            )
        dest_bal.quantity_in_transit -= ln.quantity_dispatched

        update_weighted_average_cost(
            db,
            item=item,
            added_qty=ln.quantity_dispatched,
            incoming_unit_cost=ln.unit_cost,
            location_id=source_loc.id,
        )
        movement = apply_stock_movement(
            db,
            item=item,
            location_id=source_loc.id,
            quantity_delta=ln.quantity_dispatched,
            movement_type=MovementType.REVERSAL,
            performed_by=actor_id,
            source_location_id=dest_loc.id,
            dest_location_id=source_loc.id,
            reference_type=MovementReferenceType.REVERSAL,
            reference_id=(
                str(ln.dispatch_movement_id)
                if ln.dispatch_movement_id
                else transfer.transfer_number
            ),
            reversed_movement_id=ln.dispatch_movement_id,
            unit_cost=ln.unit_cost,
            total_cost=quantize_cost(ln.quantity_dispatched * ln.unit_cost),
            reason=f"Cancelled in-transit transfer {transfer.transfer_number}: {reason}",
            lock_already_held=True,
            settlement_lines=settlement_lines,
        )
        returned.append(movement)

        if item.is_serialized and ln.dispatched_serials:
            su_rows = list(
                db.scalars(
                    select(SerialUnit)
                    .where(
                        SerialUnit.item_id == item.id,
                        SerialUnit.serial_number.in_(list(ln.dispatched_serials)),
                    )
                    .with_for_update()
                ).all()
            )
            for su in su_rows:
                if su.status != SerialStatus.IN_TRANSIT.value:
                    raise ConflictError(
                        f"Serial '{su.serial_number}' status is '{su.status}', "
                        "cannot return to source"
                    )
                su.status = SerialStatus.IN_STOCK.value
                su.current_location_id = source_loc.id
                su.notes = (
                    f"Returned to {source_loc.code} from cancelled "
                    f"{transfer.transfer_number}"
                )

    orig_je: JournalEntry | None = None
    if transfer.dispatch_journal_entry_id is not None:
        orig_je = db.scalar(
            select(JournalEntry)
            .options(joinedload(JournalEntry.lines))
            .where(JournalEntry.id == transfer.dispatch_journal_entry_id)
        )
        if orig_je is not None and orig_je.status != JournalStatus.POSTED.value:
            orig_je = None
    rev_lines = [
        JournalLineInput(
            account_id=jln.account_id,
            debit=jln.credit,
            credit=jln.debit,
            location_id=jln.location_id,
            item_id=jln.item_id,
            branch_id=jln.branch_id,
            description=f"Cancel {transfer.transfer_number}: {jln.description or ''}".strip(),
        )
        for jln in (orig_je.lines if orig_je is not None else [])
    ]
    rev_lines.extend(settlement_lines)
    rev_je_id: uuid.UUID | None = None
    if rev_lines:
        # Without a dispatch journal (goods of no value) only a cost difference is posted.
        rev_je = create_and_post_journal_entry(
            db,
            entry_date=utcnow().date(),
            memo=f"Cancel & Return Transfer {transfer.transfer_number}: {reason}",
            lines=rev_lines,
            source_type=(
                JournalSourceType.REVERSAL
                if orig_je is not None
                else JournalSourceType.STOCK_TRANSFER
            ),
            source_id=str(transfer.id),
            source_reference=transfer.transfer_number,
            reversed_entry_id=orig_je.id if orig_je is not None else None,
            actor_id=actor_id,
            branch_id=orig_je.branch_id if orig_je is not None else transfer.source_branch_id,
            commit=False,
        )
        if orig_je is not None:
            orig_je.status = JournalStatus.REVERSED.value
        rev_je_id = rev_je.id
        transfer.cancel_journal_entry_id = rev_je.id
        for movement in returned:
            movement.journal_entry_id = rev_je.id

    transfer.status = StockTransferStatus.CANCELLED.value
    transfer.cancel_reason = reason
    transfer.cancelled_by = actor_id
    transfer.cancelled_at = utcnow()

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_transfer.cancel",
        entity_type="stock_transfer",
        entity_id=str(transfer.id),
        details={
            "transfer_number": transfer.transfer_number,
            "reason": reason,
            "reversal_journal_entry_id": str(rev_je_id) if rev_je_id else None,
        },
    )
    result = _to_transfer_out(db, _load_transfer(db, transfer.id))
    store_idempotency_result(
        db,
        scope=cancel_scope,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def reconcile_transfers(db: Session) -> TransferReconciliationOut:
    """Verify 1210 In-Transit GL & InventoryBalance.quantity_in_transit match open transfers."""
    in_transit_gl_raw = db.scalar(
        select(func.coalesce(func.sum(Account.current_balance), 0)).where(
            Account.account_subtype == AccountSubtype.INVENTORY_IN_TRANSIT.value
        )
    )
    in_transit_gl = quantize_money(Decimal(in_transit_gl_raw or 0))

    open_transfers = list(
        db.scalars(
            select(StockTransfer)
            .options(selectinload(StockTransfer.lines))
            .where(
                StockTransfer.status.in_(
                    [
                        StockTransferStatus.IN_TRANSIT.value,
                        StockTransferStatus.PARTIALLY_RECEIVED.value,
                    ]
                )
            )
        ).all()
    )

    subledger_val = Decimal("0")
    open_qty_by_pair: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = {}
    for tr in open_transfers:
        for ln in tr.lines:
            rem_qty = max(
                Decimal("0"),
                ln.quantity_dispatched - ln.quantity_received - ln.quantity_shortfall,
            )
            if rem_qty > Decimal("0"):
                key = (ln.item_id, tr.dest_location_id)
                open_qty_by_pair[key] = open_qty_by_pair.get(key, Decimal("0")) + rem_qty
                line_disp = quantize_money(ln.quantity_dispatched * ln.unit_cost)
                line_settled = quantize_money(
                    (ln.quantity_received + ln.quantity_shortfall) * ln.unit_cost
                )
                subledger_val = quantize_money(
                    subledger_val + max(Decimal("0"), line_disp - line_settled)
                )

    bal_rows = db.scalars(
        select(InventoryBalance).where(InventoryBalance.quantity_in_transit > Decimal("0"))
    ).all()
    bal_by_pair: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = {
        (b.item_id, b.location_id): b.quantity_in_transit for b in bal_rows
    }

    all_pairs = set(open_qty_by_pair.keys()) | set(bal_by_pair.keys())
    items = (
        {
            i.id: i
            for i in db.scalars(
                select(InventoryItem).where(
                    InventoryItem.id.in_(list({k[0] for k in all_pairs}))
                )
            ).all()
        }
        if all_pairs
        else {}
    )
    locs = (
        {
            loc.id: loc
            for loc in db.scalars(
                select(Location).where(
                    Location.id.in_(list({k[1] for k in all_pairs}))
                )
            ).all()
        }
        if all_pairs
        else {}
    )

    discrepancies: list[InTransitQtyDiscrepancy] = []
    for key in sorted(all_pairs, key=lambda pair: (str(pair[0]), str(pair[1]))):
        bal_q = bal_by_pair.get(key, Decimal("0"))
        open_q = open_qty_by_pair.get(key, Decimal("0"))
        if bal_q != open_q:
            item = items.get(key[0])
            loc = locs.get(key[1])
            discrepancies.append(
                InTransitQtyDiscrepancy(
                    item_id=key[0],
                    item_sku=item.sku if item else "UNKNOWN",
                    location_id=key[1],
                    location_code=loc.code if loc else "UNKNOWN",
                    balance_in_transit=bal_q,
                    open_transfers_qty=open_q,
                    difference=bal_q - open_q,
                )
            )

    variance = quantize_money(subledger_val - in_transit_gl)

    # Inter-branch Clearing: per-branch balances (debit-normal) must sum to zero
    # company-wide; only the branch-level balances may be non-zero.
    clearing_rows = db.execute(
        select(
            JournalLine.branch_id,
            func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0),
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(
            Account.account_subtype == AccountSubtype.INTERBRANCH_CLEARING.value,
            JournalEntry.status.in_(
                [JournalStatus.POSTED.value, JournalStatus.REVERSED.value]
            ),
        )
        .group_by(JournalLine.branch_id)
    ).all()
    clearing_by_branch = {
        str(row[0]): quantize_money(Decimal(row[1])) for row in clearing_rows
    }
    clearing_total = quantize_money(sum(clearing_by_branch.values(), Decimal("0")))
    return TransferReconciliationOut(
        is_reconciled=(
            variance == Decimal("0")
            and len(discrepancies) == 0
            and clearing_total == Decimal("0")
        ),
        in_transit_gl_balance=in_transit_gl,
        in_transit_subledger_value=subledger_val,
        gl_variance=variance,
        quantity_discrepancies=discrepancies,
        interbranch_clearing_total=clearing_total,
        interbranch_clearing_by_branch=clearing_by_branch,
    )
