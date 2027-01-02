"""Tracking of batches and expiry dates per item, corrections, and the batch lists.

Quantities per batch only change through ``batch_service.write_entries``. The tracking switch and
the move between batches change neither stock nor value, so they write no movement and no journal.
"""

import uuid
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.batches import (
    ZERO,
    Part,
    batch_key,
    batch_status,
    expiry_batch_no,
    is_expired,
    plain,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import BatchEntryType, BatchStatus, ItemType, NegativeStockPolicy
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.pricing import business_today
from app.models.batch import BatchBalance, ItemBatch
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance
from app.schemas.batches import (
    BatchCorrectRequest,
    BatchMoveOut,
    BatchMoveRequest,
    BatchOut,
    BatchStockOut,
    BatchSummaryOut,
    BatchTrackingRequest,
)
from app.services import batch_service
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_location_in_scope
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import lock_item_costs, lock_or_create_balance, quantize_cost
from app.services.settings_service import get_system_settings
from app.services.sorting import order_by_sort
from app.services.stock_count_guard import assert_not_being_counted

# Correct a batch number or date, switch tracking, move goods to a later expiry date.
CORRECT_PERMISSION = "stock:batch_correct"

# ------------------------------------------------------------------------ the switch


def set_batch_tracking(
    db: Session, item_id: uuid.UUID, payload: BatchTrackingRequest, *, actor_id: uuid.UUID
) -> None:
    """Switch tracking on (stock goes into one placeholder batch) or off (batches are emptied).

    Lock order as in every document: balances, then the item. A receipt at a location that had no
    stock before cannot be waited for (it may wait for this item): then the user tries again.
    """
    if db.get(InventoryItem, item_id) is None:
        raise NotFoundError("Inventory item not found")
    balances_stmt = (
        select(InventoryBalance)
        .where(InventoryBalance.item_id == item_id)
        .order_by(InventoryBalance.location_id)
        .execution_options(populate_existing=True)
    )
    locked = {b.id for b in db.scalars(balances_stmt.with_for_update())}
    lock_item_costs(db, [item_id])
    item = db.get(InventoryItem, item_id)
    assert item is not None
    balances = db.scalars(balances_stmt).all()
    if any(
        b.id not in locked and (b.quantity_on_hand != ZERO or b.quantity_in_transit != ZERO)
        for b in balances
    ):
        raise ConflictError(f"The stock of '{item.sku}' just changed, try again")

    before = {"track_batch": item.track_batch, "track_expiry": item.track_expiry}
    after = {"track_batch": payload.track_batch, "track_expiry": payload.track_expiry}
    if before == after:
        db.rollback()
        return
    was_tracked, will_track = item.tracks_batches, any(after.values())
    if will_track and (item.item_type != ItemType.GOODS.value or item.is_serialized):
        raise ValidationDomainError(
            f"'{item.sku}' cannot track batches or expiry dates: only goods without serial "
            "numbers can"
        )
    assert_not_being_counted(db, [item.id])
    if was_tracked != will_track:
        _assert_stock_at_rest(item, balances)
    if was_tracked and not will_track:
        _assert_nothing_expired(db, item)
    item.track_batch, item.track_expiry = payload.track_batch, payload.track_expiry
    details: dict[str, Any] = {
        "sku": item.sku, "from": before, "to": after, "reason": payload.reason
    }
    if will_track and not was_tracked:
        moved = _open_batches(db, item, balances, reason=payload.reason, actor_id=actor_id)
        details["stock_without_batch"] = plain(moved)
        if item.negative_stock_policy == NegativeStockPolicy.ALLOW.value:
            item.negative_stock_policy = NegativeStockPolicy.INHERIT.value
            details["negative_stock_policy"] = "allow -> inherit"
    elif was_tracked and not will_track:
        _close_batches(db, item, reason=payload.reason, actor_id=actor_id)
    record_audit(
        db,
        actor_id=actor_id,
        action="item.batch_tracking",
        entity_type="inventory_item",
        entity_id=str(item.id),
        details=details,
    )
    db.commit()


def _assert_stock_at_rest(item: InventoryItem, balances: Sequence[InventoryBalance]) -> None:
    for wrong, what in (
        (any(b.quantity_on_hand < ZERO for b in balances),
         "its stock is below zero at a location; correct the stock first"),
        (any(b.quantity_in_transit != ZERO for b in balances),
         "some of it is on the way on a transfer; receive or cancel the transfer first"),
        (any(b.quantity_reserved != ZERO for b in balances),
         "some of it is reserved; release it first"),
    ):
        if wrong:
            raise ConflictError(f"The tracking of '{item.sku}' cannot change: {what}")


def _assert_nothing_expired(db: Session, item: InventoryItem) -> None:
    """Without batches nobody knows which goods are expired: they would be sold again. (Without
    only the expiry date in the switch, the batches keep their dates and stay blocked.)"""
    if db.scalar(
        select(BatchBalance.batch_id)
        .join(ItemBatch, ItemBatch.id == BatchBalance.batch_id)
        .where(
            BatchBalance.item_id == item.id,
            BatchBalance.quantity > 0,
            ItemBatch.expiry_date < business_today(),
        )
        .limit(1)
    ):
        raise ConflictError(
            f"The tracking of '{item.sku}' cannot stop: some of its stock is expired. Write off or "
            "return the expired stock of all branches first"
        )


def _open_batches(
    db: Session,
    item: InventoryItem,
    balances: Sequence[InventoryBalance],
    *,
    reason: str,
    actor_id: uuid.UUID,
) -> Decimal:
    stocked = [b for b in balances if b.quantity_on_hand > ZERO]
    if not stocked:
        return ZERO
    batch = batch_service.placeholder(db, item, actor_id=actor_id)
    branches = _branches(db, [b.location_id for b in stocked])
    for balance in stocked:
        batch_service.write_entries(
            db,
            item=item,
            location_id=balance.location_id,
            branch_id=branches[balance.location_id],
            parts=[Part(batch.id, balance.quantity_on_hand)],
            sign=1,
            entry_type=BatchEntryType.TRACKING_ON,
            actor_id=actor_id,
            reason=reason,
        )
    return sum((b.quantity_on_hand for b in stocked), ZERO)


def _close_batches(
    db: Session, item: InventoryItem, *, reason: str, actor_id: uuid.UUID
) -> None:
    by_location: dict[uuid.UUID, list[Part]] = {}
    for location_id, batch_id, quantity in db.execute(
        select(BatchBalance.location_id, BatchBalance.batch_id, BatchBalance.quantity).where(
            BatchBalance.item_id == item.id, BatchBalance.quantity > 0
        )
    ):
        by_location.setdefault(location_id, []).append(Part(batch_id, quantity))
    branches = _branches(db, by_location)
    for location_id, parts in by_location.items():
        batch_service.write_entries(
            db,
            item=item,
            location_id=location_id,
            branch_id=branches[location_id],
            parts=parts,
            sign=-1,
            entry_type=BatchEntryType.TRACKING_OFF,
            actor_id=actor_id,
            reason=reason,
        )


def _branches(db: Session, location_ids: Any) -> dict[uuid.UUID, uuid.UUID]:
    rows = db.execute(
        select(Location.id, Location.branch_id).where(Location.id.in_(list(location_ids)))
    )
    return {location_id: branch_id for location_id, branch_id in rows}


# ----------------------------------------------------------------------- corrections


def move_between_batches(
    db: Session,
    payload: BatchMoveRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder,
    scope: BranchScope,
    idempotency_key: str | None,
) -> BatchMoveOut:
    """Put goods into the batch they really belong to. The target may be a new batch, and an
    expired one too: that is how a wrong entry is put right. A later expiry date, or none, keeps
    goods on sale for longer, so it needs the right to correct dates."""
    branch_id = scope.require_write_branch()
    if not (idempotency_key or "").strip():
        raise ValidationDomainError("The Idempotency-Key header is required")
    location = assert_location_in_scope(
        db, scope, payload.location_id, for_write=True, message="Storage location not found"
    )
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    guard = f"batch_move:{actor_id.hex[:32]}"
    cached = acquire_idempotency_guard(
        db, scope=guard, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return BatchMoveOut.model_validate(cached)

    source = db.get(ItemBatch, payload.from_batch_id)
    if source is None:
        raise NotFoundError("Batch not found")
    lock_or_create_balance(db, item_id=source.item_id, location_id=location.id)
    lock_item_costs(db, [source.item_id])
    assert_not_being_counted(db, [source.item_id], location.id)
    # Somebody may have corrected its date while this call waited for the lock.
    db.refresh(source)
    item = db.get(InventoryItem, source.item_id)
    assert item is not None
    if not item.tracks_batches:
        raise ConflictError(f"'{item.sku}' does not track batches or expiry dates")
    if item.whole_units_only and payload.quantity % 1 != 0:
        raise ValidationDomainError(f"'{item.sku}' only takes whole {item.unit_of_measure}")
    target = batch_service.get_or_create_batch(
        db, item, payload.to, actor_id=actor_id, allow_expired=True
    )
    if target.id == source.id:
        raise ValidationDomainError("Choose another batch: the goods are already in this one")
    # Older stock has no date yet: giving it one is what the move is for.
    later = source.expiry_date is not None and (
        target.expiry_date is None or target.expiry_date > source.expiry_date
    )
    if later and not has_permission(actor_role, CORRECT_PERMISSION):
        raise ForbiddenError(
            f"Batch {target.batch_no} has {'a later' if target.expiry_date else 'no'} expiry date. "
            "Only the owner can move goods to a later expiry date"
        )
    group_id = batch_service.write_move(
        db,
        item=item,
        location_id=location.id,
        branch_id=location.branch_id,
        from_batch_id=source.id,
        to_batch_id=target.id,
        quantity=payload.quantity,
        actor_id=actor_id,
        reason=payload.reason,
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="batch.move",
        entity_type="item_batch",
        entity_id=str(source.id),
        details={
            "sku": item.sku,
            "location": location.code,
            "from": _batch_details(source),
            "to": _batch_details(target),
            "quantity": plain(payload.quantity),
            "reason": payload.reason,
            **({"later_expiry": True} if later else {}),
        },
    )
    out = batch_service.describe(
        db,
        {key: [Part(b.id, payload.quantity)] for key, b in (("from", source), ("to", target))},
    )
    result = BatchMoveOut(group_id=group_id, from_batch=out["from"][0], to_batch=out["to"][0])
    store_idempotency_result(
        db,
        scope=guard,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def _batch_details(batch: ItemBatch) -> dict[str, str | None]:
    return {
        "batch_no": batch.batch_no,
        "mfg_date": batch.mfg_date.isoformat() if batch.mfg_date else None,
        "expiry_date": batch.expiry_date.isoformat() if batch.expiry_date else None,
    }


def correct_batch(
    db: Session, batch_id: uuid.UUID, payload: BatchCorrectRequest, *, actor_id: uuid.UUID
) -> BatchOut:
    """Correct the number or dates of a batch, in all branches at once. The lock on the item makes
    sales wait, so the next one already sees the new date."""
    item_id = db.scalar(select(ItemBatch.item_id).where(ItemBatch.id == batch_id))
    if item_id is None:
        raise NotFoundError("Batch not found")
    lock_item_costs(db, [item_id])
    item = db.get(InventoryItem, item_id)
    batch = db.scalar(
        select(ItemBatch)
        .where(ItemBatch.id == batch_id)
        .execution_options(populate_existing=True)
    )
    if item is None or batch is None:
        raise NotFoundError("Batch not found")
    if batch.is_placeholder:
        raise ValidationDomainError(
            f"'{batch.batch_no}' has no number or dates. Move the goods to their real batch"
        )
    before = _batch_details(batch)
    sent = payload.model_fields_set
    mfg = payload.mfg_date if "mfg_date" in sent else batch.mfg_date
    expiry = payload.expiry_date if "expiry_date" in sent else batch.expiry_date
    if item.track_expiry and expiry is None:
        raise ValidationDomainError(f"'{item.sku}' tracks expiry dates; the date cannot be empty")
    if mfg is not None and expiry is not None and expiry < mfg:
        raise ValidationDomainError("The expiry date is before the manufacturing date")
    if "mfg_date" in sent and mfg is not None and mfg > business_today():
        raise ValidationDomainError(f"The manufacturing date ({mfg}) is in the future")

    number = batch.batch_no
    named_by_date = batch.expiry_date is not None and batch.batch_key == expiry_batch_no(
        batch.expiry_date
    )
    if "batch_no" in sent:
        if payload.batch_no is None:
            raise ValidationDomainError("The batch number cannot be empty")
        if not item.track_batch and batch_key(payload.batch_no) != batch.batch_key:
            raise ValidationDomainError(
                f"'{item.sku}' only tracks expiry dates; its batches are named by their date"
            )
        number = payload.batch_no
    if named_by_date and expiry is not None and batch_key(number) == batch.batch_key:
        number = expiry_batch_no(expiry)
    key = batch_key(number)
    if key != batch.batch_key and db.scalar(
        select(ItemBatch.id).where(ItemBatch.item_id == item.id, ItemBatch.batch_key == key)
    ):
        raise ConflictError(
            f"'{item.sku}' already has a batch {number}. Move the goods to that batch instead"
        )
    batch.batch_no, batch.batch_key = number, key
    batch.mfg_date, batch.expiry_date = mfg, expiry
    after = _batch_details(batch)
    if after != before:
        record_audit(
            db,
            actor_id=actor_id,
            action="batch.correct",
            entity_type="item_batch",
            entity_id=str(batch.id),
            details={"sku": item.sku, "from": before, "to": after, "reason": payload.reason},
        )
    db.commit()
    return BatchOut(
        id=batch.id,
        item_id=batch.item_id,
        batch_no=batch.batch_no,
        mfg_date=batch.mfg_date,
        expiry_date=batch.expiry_date,
        is_placeholder=batch.is_placeholder,
    )


# ----------------------------------------------------------------------------- lists


def _status_filter(statuses: Sequence[BatchStatus], warn_days: int) -> ColumnElement[bool]:
    today, expiry = business_today(), ItemBatch.expiry_date
    last_warned = today + timedelta(days=warn_days)
    rules: dict[BatchStatus, ColumnElement[bool]] = {
        BatchStatus.NO_DATE: expiry.is_(None),
        BatchStatus.EXPIRED: expiry < today,
        BatchStatus.SOON: and_(expiry >= today, expiry <= last_warned),
        BatchStatus.OK: expiry > last_warned,
    }
    return or_(*(rules[s] for s in statuses))


def list_batches(
    db: Session,
    *,
    scope: BranchScope,
    item_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    statuses: Sequence[BatchStatus] = (),
    search: str | None = None,
    in_stock: bool = True,
    sort: str | None = None,
    can_see_costs: bool = True,
    page: int = 1,
    page_size: int | None = 25,
) -> tuple[list[BatchStockOut], int]:
    """Batches per location, in the order in which they are sold. ``page_size=None``: all."""
    warn_days = get_system_settings(db).near_expiry_days
    filters: list[ColumnElement[bool]] = []
    if in_stock:
        filters.append(BatchBalance.quantity > 0)
    if item_id is not None:
        filters.append(BatchBalance.item_id == item_id)
    if location_id is not None:
        filters.append(BatchBalance.location_id == location_id)
    if statuses:
        filters.append(_status_filter(statuses, warn_days))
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
                        ItemBatch.batch_no,
                    )
                )
            )
        )
    columns: list[Any] = [
        BatchBalance.quantity,
        BatchBalance.updated_at,
        ItemBatch,
        InventoryItem.sku,
        InventoryItem.name,
        InventoryItem.unit_of_measure,
        Location.id.label("location_id"),
        Location.code,
        Location.name.label("location_name"),
        Branch.id.label("branch_id"),
        Branch.code.label("branch_code"),
        InventoryBalance.unit_cost,
    ]
    source = (
        select(*columns)
        .join(ItemBatch, ItemBatch.id == BatchBalance.batch_id)
        .join(InventoryItem, InventoryItem.id == BatchBalance.item_id)
        .join(Location, Location.id == BatchBalance.location_id)
        .join(Branch, Branch.id == Location.branch_id)
        .join(
            InventoryBalance,
            and_(
                InventoryBalance.item_id == BatchBalance.item_id,
                InventoryBalance.location_id == BatchBalance.location_id,
            ),
        )
        .where(*filters)
    )
    source = scope.filter(source, Location.branch_id)
    total = int(
        db.scalar(
            select(func.count()).select_from(
                source.with_only_columns(BatchBalance.batch_id).subquery()
            )
        )
        or 0
    )
    stmt = source.order_by(
        *order_by_sort(
            sort,
            {
                "item": InventoryItem.name,
                "batch": ItemBatch.batch_no,
                "branch": Branch.code,
                "location": Location.code,
                "expiry_date": ItemBatch.expiry_date,
                "quantity": BatchBalance.quantity,
                "stock_value": BatchBalance.quantity * InventoryBalance.unit_cost,
            },
            cost_keys=frozenset({"stock_value"}),
            can_see_costs=can_see_costs,
        ),
        ItemBatch.is_placeholder.desc(),
        ItemBatch.expiry_date.asc().nulls_first(),
        ItemBatch.created_at,
        ItemBatch.id,
        Location.code,
        Location.id,
    )
    if page_size is not None:
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    today = business_today()
    return [
        BatchStockOut(
            batch_id=r.ItemBatch.id,
            batch_no=r.ItemBatch.batch_no,
            is_placeholder=r.ItemBatch.is_placeholder,
            mfg_date=r.ItemBatch.mfg_date,
            expiry_date=r.ItemBatch.expiry_date,
            days_left=(
                (r.ItemBatch.expiry_date - today).days if r.ItemBatch.expiry_date else None
            ),
            status=batch_status(r.ItemBatch.expiry_date, today, warn_days),
            item_id=r.ItemBatch.item_id,
            item_sku=r.sku,
            item_name=r.name,
            unit_of_measure=r.unit_of_measure,
            location_id=r.location_id,
            location_code=r.code,
            location_name=r.location_name,
            branch_id=r.branch_id,
            branch_code=r.branch_code,
            quantity=r.quantity,
            stock_value=quantize_cost(r.quantity * r.unit_cost),
            updated_at=r.updated_at,
        )
        for r in db.execute(stmt)
    ], total


def batch_summary(db: Session, *, scope: BranchScope) -> BatchSummaryOut:
    """Expired batches and batches that expire soon, with stock in the branches of the scope. A
    batch at two locations counts once."""
    warn_days = get_system_settings(db).near_expiry_days
    today = business_today()
    rows = db.scalars(
        scope.filter(
            select(ItemBatch.expiry_date)
            .join(BatchBalance, BatchBalance.batch_id == ItemBatch.id)
            .join(Location, Location.id == BatchBalance.location_id)
            .where(
                BatchBalance.quantity > 0,
                ItemBatch.expiry_date <= today + timedelta(days=warn_days),
            )
            .group_by(ItemBatch.id),
            Location.branch_id,
        )
    ).all()
    expired = sum(1 for expiry in rows if is_expired(expiry, today))
    return BatchSummaryOut(
        expired=expired, soon=len(rows) - expired, near_expiry_days=warn_days
    )
