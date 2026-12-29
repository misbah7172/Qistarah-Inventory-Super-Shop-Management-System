"""Maker-checker stock adjustment request, GL posting, approval, rejection, and reversal service."""

import uuid
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.batches import Part
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    SerialStatus,
    StockAdjustmentReason,
    StockAdjustmentStatus,
)
from app.domain.stock_rules import DECREASE_ONLY_REASONS
from app.models.accounting import Account, JournalEntry
from app.models.auth import User
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import SerialUnit
from app.models.role import Role, RolePermission
from app.models.stock_adjustment import StockAdjustment, StockAdjustmentLine
from app.models.stock_count import StockCount
from app.schemas.accounting import JournalLineInput
from app.schemas.batches import BatchIn, BatchQuantityOut
from app.schemas.inventory import (
    StockAdjustmentCreateRequest,
    StockAdjustmentLineOut,
    StockAdjustmentOut,
    StockAdjustmentReasonOut,
)
from app.services import batch_service
from app.services.accounting_service import (
    CONTROL_ACCOUNT_SUBTYPES,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
    validate_adjustment_offset_account,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_location_in_scope, default_location_for_branch
from app.services.branch_service import resolve_user_branch_access
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    arrived_below_zero,
    ensure_stock_tracked_item,
    get_warehouse_unit_cost,
    lock_item_costs,
    lock_or_create_balance,
    normalize_serial_list,
    pick_in_stock_serials_for_location,
    post_adjustment_line_with_serials,
    quantize_cost,
    settled_amount,
    validate_quantity_for_item,
    validate_received_serials,
)
from app.services.sequence_service import next_sequence_codes
from app.services.stock_count_guard import assert_not_being_counted

APPROVE_PERMISSION = "stock:adjust"
INTERNAL_USE_ACCOUNT_CODE = "6000"


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def _reason_account_id(
    db: Session, reason: str, acc_defaults: dict[str, Any]
) -> uuid.UUID | None:
    """Offset account of a reason when nobody chose one; Shrinkage unless the reason has its own
    and that account can be used."""
    account: Account | None = None
    if reason == StockAdjustmentReason.SAMPLE.value and acc_defaults["samples"] is not None:
        account = db.get(Account, acc_defaults["samples"])
    elif reason == StockAdjustmentReason.INTERNAL_USE.value:
        account = db.scalar(select(Account).where(Account.code == INTERNAL_USE_ACCOUNT_CODE))
    if (
        account is not None
        and account.is_active
        and account.account_subtype not in CONTROL_ACCOUNT_SUBTYPES
    ):
        return account.id
    default: uuid.UUID | None = acc_defaults["inventory_adj"]
    return default


def list_adjustment_reasons(db: Session) -> list[StockAdjustmentReasonOut]:
    """Every reason with the account it posts to when no other account is chosen."""
    acc_defaults = get_settings_for_account_resolution(db)
    ids = {r: _reason_account_id(db, r.value, acc_defaults) for r in StockAdjustmentReason}
    accounts = {
        a.id: a
        for a in db.scalars(
            select(Account).where(Account.id.in_({i for i in ids.values() if i is not None}))
        )
    }
    out = []
    for reason, account_id in ids.items():
        account = accounts.get(account_id) if account_id is not None else None
        out.append(
            StockAdjustmentReasonOut(
                reason=reason,
                decrease_only=reason.value in DECREASE_ONLY_REASONS,
                account_id=account_id,
                account_code=account.code if account else None,
                account_name=account.name if account else None,
            )
        )
    return out


def _expired_rule(reason_category: str) -> batch_service.Expired:
    """A write-off for expiry takes only expired batches; other reasons take any."""
    if reason_category == StockAdjustmentReason.EXPIRY.value:
        return batch_service.Expired.ONLY
    return batch_service.Expired.ALSO


def _request_batches(
    db: Session,
    item: InventoryItem,
    location: Location,
    *,
    direction: str,
    quantity: Decimal,
    batches: list[BatchIn] | None,
    reason_category: str,
) -> list[dict[str, Any]] | None:
    """The batches the approver will see. Goods out are resolved now, new batches are only
    checked; both are checked again on approval, under the locks."""
    line = batch_service.BaseLine(quantity)
    if direction == "increase":
        return batch_service.planned_arrivals(db, item, batches, line)
    demand = batch_service.Demand(
        key=0,
        item=item,
        quantity=quantity,
        chosen=batch_service.chosen_parts(db, item, batches, line),
        expired=_expired_rule(reason_category),
    )
    plan = batch_service.plan_out(db, location_id=location.id, demands=[demand])
    return batch_service.to_json(plan.get(0))


def _approved_batches(
    db: Session,
    adj: StockAdjustment,
    lines: list[StockAdjustmentLine],
    *,
    actor_id: uuid.UUID,
) -> dict[uuid.UUID, list[Part]]:
    """Batches per line, checked under the locks. New ones are created here."""
    out: dict[uuid.UUID, list[Part]] = {}
    demands = []
    for line in lines:
        item = db.get(InventoryItem, line.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")
        if not item.tracks_batches:
            continue
        if line.direction != "increase":
            demands.append(
                batch_service.Demand(
                    key=line.id,
                    item=item,
                    quantity=line.quantity,
                    # None: requested before the item tracked batches.
                    chosen=batch_service.from_json(line.batches),
                    expired=_expired_rule(adj.reason_category),
                )
            )
        elif line.batches is None:
            raise ConflictError(
                f"'{item.sku}' tracks batches or expiry dates since this was requested; reject "
                "the request and enter it again with the batch"
            )
        else:
            out[line.id] = batch_service.approved_arrivals(
                db, item, line.batches, actor_id=actor_id
            )
    plan = batch_service.plan_out(db, location_id=adj.location_id, demands=demands)
    return out | {line.id: plan[line.id] for line in lines if line.id in plan}


def _to_adjustment_out(db: Session, adj: StockAdjustment) -> StockAdjustmentOut:
    return _adjustments_out(db, [adj], {adj.id: adj.lines})[0]


def _counts_of(
    db: Session, adjustment_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID | None, tuple[uuid.UUID, str]]:
    """Stock take (id, number) of the adjustments that come from one."""
    return {
        adjustment_id: (count_id, number)
        for adjustment_id, count_id, number in db.execute(
            select(StockCount.stock_adjustment_id, StockCount.id, StockCount.number).where(
                StockCount.stock_adjustment_id.in_(adjustment_ids)
            )
        )
    }


def _adjustments_out(
    db: Session,
    adjustments: Sequence[StockAdjustment],
    lines: Mapping[uuid.UUID, Sequence[StockAdjustmentLine]],
) -> list[StockAdjustmentOut]:
    batches = batch_service.describe_stored(
        db, {line.id: line.batches for own in lines.values() for line in own}
    )
    counts = _counts_of(db, [adj.id for adj in adjustments])
    return [
        _adjustment_out(adj, lines[adj.id], batches, counts.get(adj.id)) for adj in adjustments
    ]


def _adjustment_out(
    adj: StockAdjustment,
    lines: Sequence[StockAdjustmentLine],
    batches: dict[Any, list[BatchQuantityOut]],
    count: tuple[uuid.UUID, str] | None,
) -> StockAdjustmentOut:
    return StockAdjustmentOut(
        id=adj.id,
        reference_code=adj.reference_code,
        location_id=adj.location_id,
        location_code=adj.location.code,
        location_name=adj.location.name,
        branch_id=adj.branch_id,
        reason_category=adj.reason_category,
        reason_notes=adj.reason_notes,
        status=adj.status,
        total_cost_impact=adj.total_cost_impact,
        requested_by=adj.requested_by,
        requested_by_username=adj.requester.username,
        requested_at=adj.requested_at,
        approved_by=adj.approved_by,
        approved_by_username=adj.approver.username if adj.approver else None,
        approved_at=adj.approved_at,
        rejected_by=adj.rejected_by,
        rejected_by_username=adj.rejector.username if adj.rejector else None,
        rejected_at=adj.rejected_at,
        decision_notes=adj.decision_notes,
        offset_account_id=adj.offset_account_id,
        offset_account_code=adj.offset_account.code if adj.offset_account else None,
        offset_account_name=adj.offset_account.name if adj.offset_account else None,
        journal_entry_id=adj.journal_entry_id,
        reversal_journal_entry_id=adj.reversal_journal_entry_id,
        reversed_by=adj.reversed_by,
        reversed_by_username=adj.reverser.username if adj.reverser else None,
        reversed_at=adj.reversed_at,
        reversal_reason=adj.reversal_reason,
        lines=[
            StockAdjustmentLineOut(
                id=line.id,
                item_id=line.item_id,
                item_sku=line.item.sku,
                item_name=line.item.name,
                unit_of_measure=line.item.unit_of_measure,
                is_serialized=line.item.is_serialized,
                system_qty_snapshot=line.system_qty_snapshot,
                counted_qty=line.counted_qty,
                direction=line.direction,
                quantity=line.quantity,
                unit_cost_snapshot=line.unit_cost_snapshot,
                line_cost_impact=line.line_cost_impact,
                serial_numbers=list(line.serial_numbers or []),
                tracks_batches=line.item.tracks_batches,
                batches=batches.get(line.id, []),
                movement_id=line.movement_id,
            )
            for line in lines
        ],
        line_count=len(lines),
        loss_value=-sum(
            (min(line.line_cost_impact or Decimal(0), Decimal(0)) for line in lines), Decimal(0)
        ),
        stock_count_id=count[0] if count else None,
        stock_count_number=count[1] if count else None,
    )


def _assert_adjustment_in_scope(
    db: Session, scope: BranchScope, adjustment_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for adjustments outside the scope; mutations also need one active branch.

    Runs before the idempotency guard so a replayed key cannot return another branch's data.
    """
    if for_write:
        scope.require_write_branch()
    branch_id = db.scalar(
        select(StockAdjustment.branch_id).where(StockAdjustment.id == adjustment_id)
    )
    if branch_id is None or not scope.is_visible(branch_id):
        raise NotFoundError("Stock adjustment request not found")


def _load_adjustment(db: Session, adjustment_id: uuid.UUID) -> StockAdjustment:
    db.flush()
    adj = db.scalar(
        select(StockAdjustment)
        .options(
            joinedload(StockAdjustment.location),
            joinedload(StockAdjustment.requester),
            joinedload(StockAdjustment.approver),
            joinedload(StockAdjustment.rejector),
            joinedload(StockAdjustment.reverser),
            joinedload(StockAdjustment.offset_account),
            joinedload(StockAdjustment.lines).joinedload(StockAdjustmentLine.item),
        )
        .execution_options(populate_existing=True)
        .where(StockAdjustment.id == adjustment_id)
    )
    if adj is None:
        raise NotFoundError("Stock adjustment request not found")
    return adj


def create_adjustment_request(
    db: Session,
    payload: StockAdjustmentCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockAdjustmentOut:
    """Create a pending maker-checker stock adjustment document (no stock or GL mutated yet).

    The adjustment belongs to the active write branch; its location must be in that branch.
    """
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, key=idempotency_key, scope="adj_create", request_hash=req_hash
    )
    if cached is not None:
        return StockAdjustmentOut.model_validate(cached)

    acc_defaults = get_settings_for_account_resolution(db)
    location = (
        default_location_for_branch(db, branch_id)
        if payload.location_id is None
        else assert_location_in_scope(
            db,
            scope,
            payload.location_id,
            for_write=True,
            message="Active storage location not found",
        )
    )
    if not location.is_active:
        raise NotFoundError("Active storage location not found")

    offset_account_id: uuid.UUID | None
    if payload.offset_account_id is not None:
        offset_account_id = payload.offset_account_id
    else:
        offset_account_id = _reason_account_id(db, payload.reason_category.value, acc_defaults)

    seen_items: set[uuid.UUID] = set()
    prepared_lines: list[StockAdjustmentLine] = []
    total_cost_impact = Decimal("0")

    for line_in in payload.lines:
        if line_in.item_id in seen_items:
            raise ValidationDomainError(
                "Duplicate item in adjustment request; combine lines per item instead"
            )
        seen_items.add(line_in.item_id)

        item = db.get(InventoryItem, line_in.item_id)
        if item is None:
            raise NotFoundError("Inventory item not found")
        if item.is_archived:
            raise ValidationDomainError(
                f"Archived item '{item.sku}' cannot be adjusted"
            )
        ensure_stock_tracked_item(item, "stock adjustment")

        bal = db.scalar(
            select(InventoryBalance).where(
                InventoryBalance.item_id == item.id,
                InventoryBalance.location_id == location.id,
            )
        )
        on_hand = bal.quantity_on_hand if bal else Decimal("0")
        reserved = bal.quantity_reserved if bal else Decimal("0")
        available = on_hand - reserved

        if line_in.counted_qty is not None:
            diff = line_in.counted_qty - on_hand
            if diff == Decimal("0"):
                raise ValidationDomainError(
                    f"Item '{item.sku}' counted qty equals current stock ({on_hand}); "
                    "no adjustment needed"
                )
            if diff > Decimal("0"):
                if line_in.direction in {"decrease", "defect_scrap"}:
                    raise ValidationDomainError(
                        f"Counted qty {line_in.counted_qty} is above current stock {on_hand}, "
                        f"cannot use decrease/scrap direction"
                    )
                direction = "increase"
                quantity = diff
            else:
                if line_in.direction == "increase":
                    raise ValidationDomainError(
                        f"Counted qty {line_in.counted_qty} is below current stock {on_hand}, "
                        "cannot use increase direction"
                    )
                direction = (
                    "defect_scrap" if line_in.direction == "defect_scrap" else "decrease"
                )
                quantity = abs(diff)
            counted_qty = line_in.counted_qty
        else:
            if not line_in.direction or line_in.quantity is None:
                raise ValidationDomainError(
                    f"Specify either New Qty or Adjustment Direction + Quantity for '{item.sku}'"
                )
            direction = line_in.direction
            quantity = line_in.quantity
            delta = quantity if direction == "increase" else -quantity
            # An increase may leave stock below zero: it corrects a part of it.
            if direction != "increase" and on_hand + delta < Decimal("0"):
                raise ConflictError(
                    f"Insufficient stock for {item.sku} at {location.code}: available {available}"
                )
            counted_qty = on_hand + delta

        if direction == "increase" and payload.reason_category.value in DECREASE_ONLY_REASONS:
            raise ValidationDomainError(
                f"Reason '{payload.reason_category.value}' only takes stock out; "
                f"'{item.sku}' would go up. Use a stock count or found stock instead"
            )
        validate_quantity_for_item(item, quantity)

        cleaned_serials: list[str] = []
        if item.is_serialized:
            if direction == "increase":
                cleaned_serials = validate_received_serials(
                    db,
                    item=item,
                    quantity=quantity,
                    serial_numbers=line_in.serial_numbers,
                    actor_id=actor_id,
                )
            else:
                picked = pick_in_stock_serials_for_location(
                    db,
                    item=item,
                    location=location,
                    quantity=quantity,
                    requested_serials=line_in.serial_numbers,
                )
                if line_in.serial_numbers:
                    cleaned_serials = [su.serial_number for su in picked]
        elif normalize_serial_list(line_in.serial_numbers):
            raise ValidationDomainError(
                f"Item '{item.sku}' is not individually serialized and cannot accept serial numbers"
            )

        if direction != "increase" and available < quantity:
            raise ConflictError(
                f"Insufficient available stock for {item.sku} at {location.code}: "
                f"available {available}, requested {quantity}"
            )

        signed_delta = quantity if direction == "increase" else -quantity
        unit_cost = get_warehouse_unit_cost(db, item=item, location_id=location.id)
        line_cost_impact = quantize_cost(signed_delta * unit_cost)
        total_cost_impact = quantize_cost(total_cost_impact + line_cost_impact)

        prepared_lines.append(
            StockAdjustmentLine(
                item_id=item.id,
                system_qty_snapshot=on_hand,
                counted_qty=counted_qty,
                direction=direction,
                quantity=quantity,
                unit_cost_snapshot=unit_cost,
                line_cost_impact=line_cost_impact,
                serial_numbers=cleaned_serials,
                batches=_request_batches(
                    db,
                    item,
                    location,
                    direction=direction,
                    quantity=quantity,
                    batches=line_in.batches,
                    reason_category=payload.reason_category.value,
                ),
            )
        )

    if payload.offset_account_id is not None:
        validate_adjustment_offset_account(
            db,
            payload.offset_account_id,
            only_increases=all(line.direction == "increase" for line in prepared_lines),
        )

    ref_code = next_sequence_codes(db, prefix="QST-ADJ", count=1, width=5)[0]
    adj = StockAdjustment(
        reference_code=ref_code,
        branch_id=branch_id,
        location_id=location.id,
        reason_category=payload.reason_category.value,
        reason_notes=payload.reason_notes.strip(),
        status=StockAdjustmentStatus.PENDING.value,
        total_cost_impact=total_cost_impact,
        offset_account_id=offset_account_id,
        requested_by=actor_id,
        lines=prepared_lines,
    )
    db.add(adj)
    db.flush()

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_adjustment.request",
        entity_type="stock_adjustment",
        entity_id=str(adj.id),
        details={
            "reference_code": adj.reference_code,
            "location": location.code,
            "reason_category": adj.reason_category,
            "offset_account_id": str(offset_account_id) if offset_account_id else None,
            "line_count": len(prepared_lines),
            "estimated_cost_impact": str(total_cost_impact),
        },
    )
    result = _to_adjustment_out(db, _load_adjustment(db, adj.id))
    store_idempotency_result(
        db,
        scope="adj_create",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def list_adjustment_requests(
    db: Session,
    *,
    status_filter: str | None = None,
    limit: int = 100,
    scope: BranchScope,
) -> list[StockAdjustmentOut]:
    """List maker-checker stock adjustment requests ordered newest first.

    The adjustment of a stock take can have thousands of lines, so it only has ``line_count``
    here; the detail has the lines.
    """
    stmt = (
        select(StockAdjustment)
        .options(
            joinedload(StockAdjustment.location),
            joinedload(StockAdjustment.requester),
            joinedload(StockAdjustment.approver),
            joinedload(StockAdjustment.rejector),
            joinedload(StockAdjustment.reverser),
            joinedload(StockAdjustment.offset_account),
        )
        .order_by(StockAdjustment.requested_at.desc())
        .limit(limit)
    )
    stmt = scope.filter(stmt, StockAdjustment.branch_id)
    if status_filter:
        stmt = stmt.where(StockAdjustment.status == status_filter)
    rows = db.scalars(stmt).all()
    ids = [adj.id for adj in rows]
    counts = _counts_of(db, ids)
    lines: dict[uuid.UUID, list[StockAdjustmentLine]] = {i: [] for i in ids}
    for line in db.scalars(
        select(StockAdjustmentLine)
        .options(joinedload(StockAdjustmentLine.item))
        .where(StockAdjustmentLine.adjustment_id.in_([i for i in ids if i not in counts]))
        .order_by(StockAdjustmentLine.created_at)
    ):
        lines[line.adjustment_id].append(line)
    impact = StockAdjustmentLine.line_cost_impact
    numbers = {
        adjustment_id: (number, loss)
        for adjustment_id, number, loss in db.execute(
            select(
                StockAdjustmentLine.adjustment_id,
                func.count(),
                func.coalesce(-func.sum(impact).filter(impact < 0), Decimal(0)),
            )
            .where(StockAdjustmentLine.adjustment_id.in_(ids))
            .group_by(StockAdjustmentLine.adjustment_id)
        )
    }
    out = _adjustments_out(db, rows, lines)
    for adj in out:
        adj.line_count, adj.loss_value = numbers.get(adj.id, (0, Decimal(0)))
    return out


def get_adjustment_request(
    db: Session, adjustment_id: uuid.UUID, *, scope: BranchScope
) -> StockAdjustmentOut:
    """Return a single stock adjustment document with full lines."""
    _assert_adjustment_in_scope(db, scope, adjustment_id, for_write=False)
    return _to_adjustment_out(db, _load_adjustment(db, adjustment_id))


def other_checker_exists(
    db: Session, actor_id: uuid.UUID, permission: str, *, branch_id: uuid.UUID | None = None
) -> bool:
    """Is there another active user whose active role holds ``permission``? Then nobody approves
    their own work (maker-checker). With ``branch_id`` only users who may work in that branch."""
    stmt = select(User).join(Role, Role.id == User.role_id).join(
        RolePermission, RolePermission.role_id == Role.id
    ).where(
        RolePermission.permission == permission,
        Role.is_active.is_(True),
        User.is_active.is_(True),
        User.id != actor_id,
    )
    if branch_id is None:
        return db.scalar(stmt.with_only_columns(User.id).limit(1)) is not None
    others = db.scalars(stmt.execution_options(populate_existing=True)).unique().all()
    return any(branch_id in resolve_user_branch_access(db, u).allowed_ids for u in others)


def post_adjustment_locked(
    db: Session,
    adj: StockAdjustment,
    lines: Sequence[StockAdjustmentLine],
    *,
    location: Location,
    offset_account: Account,
    batches: Mapping[uuid.UUID, list[Part]],
    entry_date: date,
    actor_id: uuid.UUID,
    decision_notes: str | None,
) -> None:
    """Move the stock of ``lines``, post one journal and mark ``adj`` approved; no commit.

    The caller has locked the balances and then the items of all lines, in item order, and has
    checked the account and the batches under those locks.
    """
    acc_defaults = get_settings_for_account_resolution(db)
    combined_reason = f"[{adj.reason_category}] {adj.reason_notes}"
    total_cost_impact = Decimal("0")
    created_movements: list[StockMovement] = []
    je_lines: list[JournalLineInput] = []
    # Cost differences of goods that arrive for stock below zero; posted in the same journal.
    settlement_lines: list[JournalLineInput] = []

    for line in lines:
        item = db.get(InventoryItem, line.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")
        movement, affected_sns = post_adjustment_line_with_serials(
            db,
            item=item,
            location=location,
            direction=line.direction,
            quantity=line.quantity,
            serial_numbers=list(line.serial_numbers or []),
            reason=combined_reason,
            actor_id=actor_id,
            reference_id=adj.reference_code,
            lock_already_held=True,
            settlement_lines=settlement_lines,
            batches=batches.get(line.id),
        )
        created_movements.append(movement)
        line.movement_id = movement.id
        line.batches = batch_service.to_json(batches.get(line.id))
        if item.is_serialized and affected_sns:
            line.serial_numbers = affected_sns
        line.unit_cost_snapshot = movement.unit_cost or Decimal("0")
        line.line_cost_impact = movement.total_cost or Decimal("0")
        total_cost_impact = quantize_cost(total_cost_impact + line.line_cost_impact)

        line_val = quantize_money(abs(line.line_cost_impact))
        if line_val > Decimal("0"):
            inv_acc_id = (
                item.inventory_account_id
                or location.inventory_account_id
                or acc_defaults["inventory"]
            )
            if inv_acc_id is None:
                raise ValidationDomainError("Default Inventory Asset account is not configured")
            if line.direction == "increase":
                je_lines.append(
                    JournalLineInput(
                        account_id=inv_acc_id,
                        debit=line_val,
                        credit=Decimal("0"),
                        location_id=location.id,
                        item_id=item.id,
                        description=f"{adj.reference_code}: +{line.quantity} {item.sku}",
                    )
                )
                je_lines.append(
                    JournalLineInput(
                        account_id=offset_account.id,
                        debit=Decimal("0"),
                        credit=line_val,
                        location_id=location.id,
                        item_id=item.id,
                        description=f"{adj.reference_code} ({adj.reason_category}): {item.sku}",
                    )
                )
            else:
                je_lines.append(
                    JournalLineInput(
                        account_id=offset_account.id,
                        debit=line_val,
                        credit=Decimal("0"),
                        location_id=location.id,
                        item_id=item.id,
                        description=f"{adj.reference_code} ({adj.reason_category}): {item.sku}",
                    )
                )
                je_lines.append(
                    JournalLineInput(
                        account_id=inv_acc_id,
                        debit=Decimal("0"),
                        credit=line_val,
                        location_id=location.id,
                        item_id=item.id,
                        description=f"{adj.reference_code}: -{line.quantity} {item.sku}",
                    )
                )

    je_lines.extend(settlement_lines)
    if je_lines:
        je = create_and_post_journal_entry(
            db,
            entry_date=entry_date,
            memo=(
                f"Stock Adjustment {adj.reference_code} "
                f"({adj.reason_category}): {adj.reason_notes}"
            ),
            lines=je_lines,
            source_type=JournalSourceType.STOCK_ADJUSTMENT,
            source_id=str(adj.id),
            source_reference=adj.reference_code,
            actor_id=actor_id,
            branch_id=adj.branch_id,
            commit=False,
        )
        adj.journal_entry_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je.id

    adj.status = StockAdjustmentStatus.APPROVED.value
    adj.approved_by = actor_id
    adj.approved_at = utcnow()
    adj.decision_notes = decision_notes.strip() if decision_notes else None
    adj.total_cost_impact = total_cost_impact


def approve_adjustment_request(
    db: Session,
    adjustment_id: uuid.UUID,
    *,
    decision_notes: str | None,
    offset_account_id: uuid.UUID | None = None,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockAdjustmentOut:
    """Admin-only approval that atomically posts stock movements and balanced GL entry.

    Approval happens only within scope: the adjustment must belong to the active branch.
    """
    _assert_adjustment_in_scope(db, scope, adjustment_id, for_write=True)
    req_hash = hash_request_payload(
        {
            "adjustment_id": str(adjustment_id),
            "decision_notes": decision_notes,
            "offset_account_id": str(offset_account_id) if offset_account_id else None,
        }
    )
    approve_scope = f"adj_app:{adjustment_id}"
    cached = acquire_idempotency_guard(
        db,
        key=idempotency_key,
        scope=approve_scope,
        request_hash=req_hash,
    )
    if cached is not None:
        return StockAdjustmentOut.model_validate(cached)

    acc_defaults = get_settings_for_account_resolution(db)
    adj = db.scalar(
        select(StockAdjustment)
        .where(StockAdjustment.id == adjustment_id)
        .with_for_update()
    )
    if adj is None:
        raise NotFoundError("Stock adjustment request not found")
    if adj.status != StockAdjustmentStatus.PENDING.value:
        raise ConflictError(
            f"Stock adjustment '{adj.reference_code}' is '{adj.status}', not pending"
        )

    if adj.requested_by == actor_id and other_checker_exists(db, actor_id, APPROVE_PERMISSION):
        raise ForbiddenError(
            "Maker-checker policy: another active administrator must approve your "
            "adjustment request"
        )

    location = db.get(Location, adj.location_id)
    if location is None or not location.is_active:
        raise ConflictError("Target storage location is no longer active")

    effective_offset_id = (
        offset_account_id
        or adj.offset_account_id
        or _reason_account_id(db, adj.reason_category, acc_defaults)
    )
    if effective_offset_id is None:
        raise ValidationDomainError(
            "Default Inventory Adjustment & Shrinkage account (5100) is not configured"
        )
    lines = list(
        db.scalars(
            select(StockAdjustmentLine)
            .where(StockAdjustmentLine.adjustment_id == adj.id)
            .order_by(StockAdjustmentLine.item_id.asc())
        ).all()
    )
    if not lines:
        raise ValidationDomainError("Adjustment request has no lines")
    offset_acc = validate_adjustment_offset_account(
        db,
        effective_offset_id,
        only_increases=all(line.direction == "increase" for line in lines),
    )
    adj.offset_account_id = offset_acc.id

    # Lock location balances deterministically in item_id order to avoid deadlocks.
    for line in lines:
        lock_or_create_balance(db, item_id=line.item_id, location_id=location.id)
    lock_item_costs(db, (line.item_id for line in lines))
    assert_not_being_counted(db, [line.item_id for line in lines], location.id)
    batches = _approved_batches(db, adj, lines, actor_id=actor_id)

    post_adjustment_locked(
        db,
        adj,
        lines,
        location=location,
        offset_account=offset_acc,
        batches=batches,
        entry_date=utcnow().date(),
        actor_id=actor_id,
        decision_notes=decision_notes,
    )

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_adjustment.approve",
        entity_type="stock_adjustment",
        entity_id=str(adj.id),
        details={
            "reference_code": adj.reference_code,
            "location": location.code,
            "offset_account_code": offset_acc.code,
            "total_cost_impact": str(adj.total_cost_impact),
            "journal_entry_id": str(adj.journal_entry_id) if adj.journal_entry_id else None,
            "self_approved_sole_admin": adj.requested_by == actor_id,
        },
    )
    result = _to_adjustment_out(db, _load_adjustment(db, adj.id))
    store_idempotency_result(
        db,
        scope=approve_scope,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def create_count_adjustment(
    db: Session,
    lines: list[StockAdjustmentLine],
    *,
    count_id: uuid.UUID,
    count_number: str,
    location: Location,
    requested_by: uuid.UUID,
    requested_at: datetime,
    entry_date: date,
    actor_id: uuid.UUID,
    decision_notes: str | None,
) -> StockAdjustment:
    """The one adjustment of an approved stock take: made and posted at once, no commit.

    The caller has checked the right to approve and holds the locks of
    ``post_adjustment_locked``. ``lines`` must be in item order.
    """
    reason = StockAdjustmentReason.CYCLE_COUNT.value
    account_id = _reason_account_id(db, reason, get_settings_for_account_resolution(db))
    if account_id is None:
        raise ValidationDomainError(
            "Default Inventory Adjustment & Shrinkage account (5100) is not configured"
        )
    account = validate_adjustment_offset_account(
        db, account_id, only_increases=all(line.direction == "increase" for line in lines)
    )
    adj = StockAdjustment(
        reference_code=next_sequence_codes(db, prefix="QST-ADJ", count=1, width=5)[0],
        branch_id=location.branch_id,
        location_id=location.id,
        reason_category=reason,
        reason_notes=f"Stock take {count_number}",
        status=StockAdjustmentStatus.PENDING.value,
        offset_account_id=account.id,
        requested_by=requested_by,
        requested_at=requested_at,
        lines=lines,
    )
    db.add(adj)
    db.flush()
    post_adjustment_locked(
        db,
        adj,
        lines,
        location=location,
        offset_account=account,
        batches=_approved_batches(db, adj, lines, actor_id=actor_id),
        entry_date=entry_date,
        actor_id=actor_id,
        decision_notes=decision_notes,
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="stock_adjustment.approve",
        entity_type="stock_adjustment",
        entity_id=str(adj.id),
        details={
            "reference_code": adj.reference_code,
            "location": location.code,
            "offset_account_code": account.code,
            "total_cost_impact": str(adj.total_cost_impact),
            "journal_entry_id": str(adj.journal_entry_id) if adj.journal_entry_id else None,
            "stock_count_id": str(count_id),
            "stock_count": count_number,
        },
    )
    return adj


def reverse_adjustment_request(
    db: Session,
    adjustment_id: uuid.UUID,
    *,
    reason: str,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> StockAdjustmentOut:
    """Admin-only compensating reversal of an approved stock adjustment (stock, serials, GL)."""
    _assert_adjustment_in_scope(db, scope, adjustment_id, for_write=True)
    req_hash = hash_request_payload({"adjustment_id": str(adjustment_id), "reason": reason})
    rev_scope = f"adj_rev:{adjustment_id}"
    cached = acquire_idempotency_guard(
        db,
        key=idempotency_key,
        scope=rev_scope,
        request_hash=req_hash,
    )
    if cached is not None:
        return StockAdjustmentOut.model_validate(cached)

    adj = db.scalar(
        select(StockAdjustment)
        .where(StockAdjustment.id == adjustment_id)
        .with_for_update()
    )
    if adj is None:
        raise NotFoundError("Stock adjustment request not found")
    if adj.status != StockAdjustmentStatus.APPROVED.value:
        raise ConflictError(
            f"Only approved adjustments can be reversed (current status: '{adj.status}')"
        )

    location = db.get(Location, adj.location_id)
    if location is None:
        raise NotFoundError("Adjustment location not found")

    lines = list(
        db.scalars(
            select(StockAdjustmentLine)
            .where(StockAdjustmentLine.adjustment_id == adj.id)
            .order_by(StockAdjustmentLine.item_id.asc())
        ).all()
    )
    for line in lines:
        lock_or_create_balance(db, item_id=line.item_id, location_id=location.id)
    lock_item_costs(db, (line.item_id for line in lines))
    assert_not_being_counted(db, [line.item_id for line in lines], location.id)

    orig_je = (
        db.scalar(
            select(JournalEntry)
            .options(joinedload(JournalEntry.lines))
            .where(JournalEntry.id == adj.journal_entry_id)
        )
        if adj.journal_entry_id is not None
        else None
    )
    reverse_journal = orig_je is not None and orig_je.status == JournalStatus.POSTED.value
    # Undoing goods that came in while stock was below zero may leave a cost difference.
    settlement_lines: list[JournalLineInput] = []
    reversals: list[StockMovement] = []

    for line in lines:
        if line.movement_id is None:
            continue
        orig_mov = db.scalar(
            select(StockMovement)
            .where(StockMovement.id == line.movement_id)
            .with_for_update()
        )
        if orig_mov is None:
            continue
        existing_rev = db.scalar(
            select(StockMovement.id).where(StockMovement.reversed_movement_id == orig_mov.id)
        )
        if existing_rev is not None:
            raise ConflictError(
                f"Adjustment line movement '{orig_mov.id}' was already reversed"
            )

        item = db.get(InventoryItem, line.item_id)
        if item is None:
            raise NotFoundError("Referenced item no longer exists")

        settles = reverse_journal and arrived_below_zero(db, orig_mov)
        rev_mov = apply_stock_movement(
            db,
            item=item,
            location_id=location.id,
            quantity_delta=-orig_mov.quantity_delta,
            movement_type=MovementType.REVERSAL,
            performed_by=actor_id,
            reference_type=MovementReferenceType.REVERSAL,
            reference_id=str(orig_mov.id),
            reversed_movement_id=orig_mov.id,
            unit_cost=orig_mov.unit_cost,
            total_cost=quantize_cost(
                -orig_mov.quantity_delta * (orig_mov.unit_cost or Decimal("0"))
            ),
            reason=f"Reversal of {adj.reference_code}: {reason.strip()}",
            lock_already_held=True,
            settlement_lines=settlement_lines if settles else None,
            settlement_in_journal=(
                -settled_amount(db, orig_mov) if settles else Decimal("0")
            ),
        )
        reversals.append(rev_mov)

        if item.is_serialized and line.serial_numbers:
            sns = list(line.serial_numbers)
            serial_rows = list(
                db.scalars(
                    select(SerialUnit)
                    .where(
                        SerialUnit.item_id == item.id,
                        SerialUnit.serial_number.in_(sns),
                    )
                    .with_for_update()
                ).all()
            )
            if line.direction == "increase":
                for su in serial_rows:
                    if (
                        su.status != SerialStatus.IN_STOCK.value
                        or su.current_location_id != location.id
                    ):
                        raise ConflictError(
                            f"Cannot reverse adjustment because serial '{su.serial_number}' "
                            f"is '{su.status}' or moved from '{location.code}'"
                        )
                    su.status = SerialStatus.SCRAPPED.value
                    su.current_location_id = None
                    su.notes = f"Reversed {adj.reference_code}: {reason.strip()}"
                su_ids = [su.id for su in serial_rows]
                for bc in db.scalars(
                    select(Barcode).where(Barcode.serial_unit_id.in_(su_ids))
                ).all():
                    bc.is_active = False
            else:
                expected_prev = (
                    SerialStatus.DAMAGED.value
                    if line.direction == "defect_scrap"
                    else SerialStatus.SCRAPPED.value
                )
                for su in serial_rows:
                    if su.status != expected_prev:
                        raise ConflictError(
                            f"Cannot reverse adjustment because serial '{su.serial_number}' "
                            f"status changed to '{su.status}'"
                        )
                    su.status = SerialStatus.IN_STOCK.value
                    su.current_location_id = location.id
                    su.notes = f"Restored from reversed {adj.reference_code}: {reason.strip()}"

    rev_je_id: uuid.UUID | None = None
    if orig_je is not None and reverse_journal:
        rev_je = create_and_post_journal_entry(
            db,
            # A stock take is booked on the day in Dhaka, which can be ahead of UTC.
            entry_date=max(utcnow().date(), orig_je.entry_date),
            memo=f"Reversal of Stock Adjustment {adj.reference_code}: {reason.strip()}",
            lines=[
                *(
                    JournalLineInput(
                        account_id=ln.account_id,
                        debit=ln.credit,
                        credit=ln.debit,
                        recipient_id=ln.recipient_id,
                        location_id=ln.location_id,
                        item_id=ln.item_id,
                        branch_id=ln.branch_id,
                        description=(
                            f"Reversal of {adj.reference_code}: {ln.description or ''}".strip()
                        ),
                    )
                    for ln in orig_je.lines
                ),
                *settlement_lines,
            ],
            source_type=JournalSourceType.REVERSAL,
            source_id=str(adj.id),
            source_reference=adj.reference_code,
            reversed_entry_id=orig_je.id,
            actor_id=actor_id,
            branch_id=orig_je.branch_id,
            commit=False,
        )
        orig_je.status = JournalStatus.REVERSED.value
        rev_je_id = rev_je.id
        adj.reversal_journal_entry_id = rev_je.id
        for rev_mov in reversals:
            rev_mov.journal_entry_id = rev_je.id

    adj.status = StockAdjustmentStatus.REVERSED.value
    adj.reversed_by = actor_id
    adj.reversed_at = utcnow()
    adj.reversal_reason = reason.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_adjustment.reverse",
        entity_type="stock_adjustment",
        entity_id=str(adj.id),
        details={
            "reference_code": adj.reference_code,
            "reason": reason.strip(),
            "reversal_journal_entry_id": str(rev_je_id) if rev_je_id else None,
        },
    )
    result = _to_adjustment_out(db, _load_adjustment(db, adj.id))
    store_idempotency_result(
        db,
        scope=rev_scope,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def reject_adjustment_request(
    db: Session,
    adjustment_id: uuid.UUID,
    *,
    decision_notes: str,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> StockAdjustmentOut:
    """Admin-only rejection of a pending stock adjustment request (no stock impact)."""
    _assert_adjustment_in_scope(db, scope, adjustment_id, for_write=True)
    adj = db.scalar(
        select(StockAdjustment)
        .where(StockAdjustment.id == adjustment_id)
        .with_for_update()
    )
    if adj is None:
        raise NotFoundError("Stock adjustment request not found")
    if adj.status != StockAdjustmentStatus.PENDING.value:
        raise ConflictError(
            f"Stock adjustment '{adj.reference_code}' is '{adj.status}', not pending"
        )

    adj.status = StockAdjustmentStatus.REJECTED.value
    adj.rejected_by = actor_id
    adj.rejected_at = utcnow()
    adj.decision_notes = decision_notes.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="stock_adjustment.reject",
        entity_type="stock_adjustment",
        entity_id=str(adj.id),
        details={
            "reference_code": adj.reference_code,
            "decision_notes": adj.decision_notes,
        },
    )
    db.commit()
    return _to_adjustment_out(db, _load_adjustment(db, adj.id))


def cancel_adjustment_request(
    db: Session,
    adjustment_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    is_admin: bool,
    scope: BranchScope,
) -> StockAdjustmentOut:
    """Allow requester or Admin to withdraw a still-pending adjustment request."""
    _assert_adjustment_in_scope(db, scope, adjustment_id, for_write=True)
    adj = db.scalar(
        select(StockAdjustment)
        .where(StockAdjustment.id == adjustment_id)
        .with_for_update()
    )
    if adj is None:
        raise NotFoundError("Stock adjustment request not found")
    if adj.status != StockAdjustmentStatus.PENDING.value:
        raise ConflictError(
            f"Stock adjustment '{adj.reference_code}' is '{adj.status}', cannot cancel"
        )
    if not is_admin and adj.requested_by != actor_id:
        raise ForbiddenError("Only the requester or an administrator can cancel this request")

    adj.status = StockAdjustmentStatus.CANCELLED.value
    record_audit(
        db,
        actor_id=actor_id,
        action="stock_adjustment.cancel",
        entity_type="stock_adjustment",
        entity_id=str(adj.id),
        details={"reference_code": adj.reference_code},
    )
    db.commit()
    return _to_adjustment_out(db, _load_adjustment(db, adj.id))
