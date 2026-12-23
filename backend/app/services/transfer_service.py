"""Inter-warehouse stock transfer service: Dispatch -> In-Transit (1210) -> Receive / Shortfall."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.enums import (
    AccountSubtype,
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    SerialStatus,
    StockTransferStatus,
)
from app.models.accounting import Account, JournalEntry
from app.models.auth import User
from app.models.barcode import Barcode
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
    TransferReconciliationOut,
)
from app.services.accounting_service import (
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    ensure_stock_tracked_item,
    get_warehouse_unit_cost,
    lock_or_create_balance,
    normalize_serial_list,
    pick_in_stock_serials_for_location,
    quantize_cost,
    update_weighted_average_cost,
    validate_quantity_for_item,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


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


def _to_transfer_out(db: Session, transfer: StockTransfer) -> StockTransferOut:
    loc_ids = {transfer.source_location_id, transfer.dest_location_id}
    locs = {
        loc.id: loc
        for loc in db.scalars(select(Location).where(Location.id.in_(list(loc_ids)))).all()
    }
    src = locs.get(transfer.source_location_id)
    dst = locs.get(transfer.dest_location_id)

    item_ids = {ln.item_id for ln in transfer.lines}
    for rec in transfer.receipts:
        for rl in rec.lines:
            item_ids.add(rl.item_id)
    items = (
        {
            i.id: i
            for i in db.scalars(
                select(InventoryItem).where(InventoryItem.id.in_(list(item_ids)))
            ).all()
        }
        if item_ids
        else {}
    )

    user_ids = {transfer.created_by}
    for uid in (
        transfer.dispatched_by,
        transfer.shortfall_closed_by,
        transfer.cancelled_by,
    ):
        if uid is not None:
            user_ids.add(uid)
    for rec in transfer.receipts:
        user_ids.add(rec.received_by)
    users = {
        u.id: u.username
        for u in db.scalars(select(User).where(User.id.in_(list(user_ids)))).all()
    }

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
                unit_cost=ln.unit_cost,
                line_dispatched_value=quantize_money(
                    ln.quantity_dispatched * ln.unit_cost
                ),
                requested_serials=list(ln.requested_serials or []),
                dispatched_serials=list(ln.dispatched_serials or []),
                received_serials=list(ln.received_serials or []),
                shortfall_serials=list(ln.shortfall_serials or []),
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
                    quantity_received=rl.quantity_received,
                    unit_cost=rl.unit_cost,
                    received_serials=list(rl.received_serials or []),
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
) -> list[StockTransferOut]:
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
    if status_filter:
        stmt = stmt.where(StockTransfer.status == status_filter)
    if location_id is not None:
        stmt = stmt.where(
            (StockTransfer.source_location_id == location_id)
            | (StockTransfer.dest_location_id == location_id)
        )
    rows = list(db.scalars(stmt).all())
    return [_to_transfer_out(db, tr) for tr in rows]


def get_transfer(db: Session, transfer_id: uuid.UUID) -> StockTransferOut:
    return _to_transfer_out(db, _load_transfer(db, transfer_id))


def create_transfer(
    db: Session,
    payload: StockTransferCreateRequest,
    *,
    actor_id: uuid.UUID,
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Create a Draft inter-warehouse transfer (optionally dispatching immediately)."""
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    cached = acquire_idempotency_guard(
        db, key=idempotency_key, scope="xfr_create", request_hash=req_hash
    )
    if cached is not None:
        return StockTransferOut.model_validate(cached)

    if payload.source_location_id == payload.dest_location_id:
        raise ValidationDomainError("Source and destination locations must be different")

    source_loc = db.get(Location, payload.source_location_id)
    dest_loc = db.get(Location, payload.dest_location_id)
    if source_loc is None or not source_loc.is_active:
        raise NotFoundError("Active source location not found")
    if dest_loc is None or not dest_loc.is_active:
        raise NotFoundError("Active destination location not found")

    seen_items: set[uuid.UUID] = set()
    lines_to_create: list[StockTransferLine] = []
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
        validate_quantity_for_item(item, ln_in.quantity)

        cleaned_serials: list[str] = []
        if item.is_serialized:
            if ln_in.serial_numbers:
                picked = pick_in_stock_serials_for_location(
                    db,
                    item=item,
                    location=source_loc,
                    quantity=ln_in.quantity,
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
        if available < ln_in.quantity:
            raise ConflictError(
                f"Insufficient available stock for '{item.sku}' at '{source_loc.code}': "
                f"available {available}, requested {ln_in.quantity}"
            )

        lines_to_create.append(
            StockTransferLine(
                item_id=item.id,
                quantity_requested=ln_in.quantity,
                unit_cost=get_warehouse_unit_cost(db, item=item, location_id=source_loc.id),
                requested_serials=cleaned_serials,
            )
        )

    sys_settings = get_system_settings(db)
    prefix = sys_settings.transfer_prefix or "QST-XFR"
    xfr_num = next_sequence_codes(db, prefix=prefix, count=1, width=5)[0]
    transfer = StockTransfer(
        transfer_number=xfr_num,
        source_location_id=source_loc.id,
        dest_location_id=dest_loc.id,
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
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Dispatch a draft transfer: move stock out of source warehouse into In-Transit (1210)."""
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
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Receive partial or full quantities at destination warehouse, updating WAC & 1200/1210 GL."""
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

    dest_balances: dict[uuid.UUID, InventoryBalance] = {}
    for rl_in in sorted_req_lines:
        ln = lines_by_id[rl_in.transfer_line_id]
        dest_balances[ln.item_id] = lock_or_create_balance(
            db, item_id=ln.item_id, location_id=dest_loc.id
        )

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

    for rl_in in sorted_req_lines:
        ln = lines_by_id[rl_in.transfer_line_id]
        item = db.get(InventoryItem, ln.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")

        validate_quantity_for_item(item, rl_in.quantity_received)
        remaining_qty = (
            ln.quantity_dispatched - ln.quantity_received - ln.quantity_shortfall
        )
        if rl_in.quantity_received > remaining_qty:
            raise ConflictError(
                f"Cannot receive {rl_in.quantity_received} of '{item.sku}'; "
                f"only {remaining_qty} remaining in transit"
            )

        recv_sns: list[str] = []
        if item.is_serialized:
            already_handled = set(ln.received_serials or []) | set(ln.shortfall_serials or [])
            eligible = [sn for sn in (ln.dispatched_serials or []) if sn not in already_handled]
            req_sns = normalize_serial_list(rl_in.serial_numbers)
            expected = int(rl_in.quantity_received)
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

        dest_bal = dest_balances[ln.item_id]
        if dest_bal.quantity_in_transit < rl_in.quantity_received:
            raise ConflictError(
                f"In-transit balance ({dest_bal.quantity_in_transit}) is lower than "
                f"received quantity ({rl_in.quantity_received}) for '{item.sku}'"
            )
        dest_bal.quantity_in_transit -= rl_in.quantity_received

        # Recalculate destination warehouse moving WAC BEFORE adding received qty.
        update_weighted_average_cost(
            db,
            item=item,
            added_qty=rl_in.quantity_received,
            incoming_unit_cost=ln.unit_cost,
            location_id=dest_loc.id,
        )
        in_mov = apply_stock_movement(
            db,
            item=item,
            location_id=dest_loc.id,
            quantity_delta=rl_in.quantity_received,
            movement_type=MovementType.TRANSFER_IN,
            performed_by=actor_id,
            source_location_id=source_loc.id,
            dest_location_id=dest_loc.id,
            reference_type=MovementReferenceType.TRANSFER,
            reference_id=transfer.transfer_number,
            unit_cost=ln.unit_cost,
            total_cost=quantize_cost(rl_in.quantity_received * ln.unit_cost),
            reason=(
                f"Transfer receipt {receipt_number} "
                f"({transfer.transfer_number}) <- {source_loc.code}"
            ),
            lock_already_held=True,
        )
        db.flush()
        created_movements.append(in_mov)
        ln.quantity_received += rl_in.quantity_received

        db.add(
            StockTransferReceiptLine(
                receipt_id=receipt.id,
                transfer_line_id=ln.id,
                item_id=ln.item_id,
                quantity_received=rl_in.quantity_received,
                unit_cost=ln.unit_cost,
                received_serials=recv_sns,
                stock_movement_id=in_mov.id,
            )
        )

        # Ensure full exact depletion of 1210 when finishing a line with no shortfall.
        line_full_val = quantize_money(ln.quantity_dispatched * ln.unit_cost)
        prior_recv_qty = ln.quantity_received - rl_in.quantity_received
        if (
            ln.quantity_received + ln.quantity_shortfall == ln.quantity_dispatched
            and ln.quantity_shortfall == Decimal("0")
        ):
            line_val = max(
                Decimal("0"),
                line_full_val - quantize_money(prior_recv_qty * ln.unit_cost),
            )
        else:
            line_val = quantize_money(rl_in.quantity_received * ln.unit_cost)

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
                        f"{rl_in.quantity_received} {item.sku}"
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
                    description=f"Clear in-transit for {transfer.transfer_number}: {item.sku}",
                )
            )
            transfer.total_received_value = quantize_money(
                transfer.total_received_value + line_val
            )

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
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Write off unreceived in-transit shortfall against 5100 Shrinkage & clear 1210 In-Transit."""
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
    idempotency_key: str | None = None,
) -> StockTransferOut:
    """Cancel a Draft transfer, or return an unreceived In-Transit transfer back to source."""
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

    rev_je_id: uuid.UUID | None = None
    if transfer.dispatch_journal_entry_id is not None:
        orig_je = db.scalar(
            select(JournalEntry)
            .options(joinedload(JournalEntry.lines))
            .where(JournalEntry.id == transfer.dispatch_journal_entry_id)
        )
        if orig_je is not None and orig_je.status == JournalStatus.POSTED.value:
            rev_je = create_and_post_journal_entry(
                db,
                entry_date=utcnow().date(),
                memo=f"Cancel & Return Transfer {transfer.transfer_number}: {reason}",
                lines=[
                    JournalLineInput(
                        account_id=jln.account_id,
                        debit=jln.credit,
                        credit=jln.debit,
                        location_id=jln.location_id,
                        item_id=jln.item_id,
                        description=(
                            f"Cancel {transfer.transfer_number}: {jln.description or ''}"
                        ).strip(),
                    )
                    for jln in orig_je.lines
                ],
                source_type=JournalSourceType.REVERSAL,
                source_id=str(transfer.id),
                source_reference=transfer.transfer_number,
                reversed_entry_id=orig_je.id,
                actor_id=actor_id,
                commit=False,
            )
            orig_je.status = JournalStatus.REVERSED.value
            rev_je_id = rev_je.id
            transfer.cancel_journal_entry_id = rev_je.id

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
        apply_stock_movement(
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
            journal_entry_id=rev_je_id,
            reason=f"Cancelled in-transit transfer {transfer.transfer_number}: {reason}",
            lock_already_held=True,
        )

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
    return TransferReconciliationOut(
        is_reconciled=(variance == Decimal("0") and len(discrepancies) == 0),
        in_transit_gl_balance=in_transit_gl,
        in_transit_subledger_value=subledger_val,
        gl_variance=variance,
        quantity_discrepancies=discrepancies,
    )
