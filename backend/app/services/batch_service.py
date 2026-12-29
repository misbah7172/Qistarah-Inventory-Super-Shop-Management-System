"""Which batches a stock quantity is made of: planning, mirroring and the only writes.

``inventory_service.apply_stock_movement`` calls ``parts_for_movement`` and ``write_entries``
for every movement of a tracked item. Documents may plan first (``plan_out``, ``arrivals``) and
hand the parts to the movement. All of it runs after the balance rows and then the item rows are
locked: the lock on a balance row protects the batch rows below it, and the lock on the item row
protects its tracking flags, its batch numbers and their dates.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, NoReturn, Protocol, cast

from sqlalchemy import ColumnElement, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, aliased

from app.core.exceptions import ConflictError, ValidationDomainError
from app.domain.batches import (
    PLACEHOLDER_NO,
    ZERO,
    BatchStock,
    Part,
    batch_key,
    expiry_batch_no,
    in_order,
    is_expired,
    plain,
    split_to_base,
    take,
    total,
)
from app.domain.enums import BatchEntryType, MovementReferenceType, MovementType
from app.domain.pricing import business_today
from app.models.batch import BatchBalance, ItemBatch, StockBatchEntry
from app.models.catalogue import InventoryItem
from app.models.inventory import StockMovement
from app.schemas.batches import BatchFields, BatchIn, BatchQuantityOut
from app.services.audit_service import record_audit

# The hidden modules do not know batches.
UNSUPPORTED_TYPES = frozenset(
    {
        MovementType.SHIPMENT_OUT,
        MovementType.ASSEMBLY_CONSUMPTION,
        MovementType.ASSEMBLY_OUTPUT,
        MovementType.DISASSEMBLY_OUT,
        MovementType.DISASSEMBLY_RECOVERY,
    }
)


class Expired(StrEnum):
    """May expired batches be taken?"""

    NEVER = "never"  # a sale
    CHOSEN = "chosen"  # only when the user picked the batch: a transfer
    ALSO = "also"  # an adjustment or a return to the vendor
    ONLY = "only"  # a write-off for expiry


class EnteredLine(Protocol):
    """``unit_service.LineEntry``, or ``BaseLine`` for a quantity in the base unit."""

    @property
    def quantity(self) -> Decimal: ...
    @property
    def unit_factor(self) -> Decimal | None: ...
    @property
    def entered_quantity(self) -> Decimal | None: ...


@dataclass(frozen=True)
class BaseLine:
    quantity: Decimal
    unit_factor: Decimal | None = None
    entered_quantity: Decimal | None = None


@dataclass(frozen=True)
class Demand:
    """One line that takes stock out. ``limits``: only these batches, at most this much."""

    key: uuid.UUID | int
    item: InventoryItem
    quantity: Decimal
    chosen: Sequence[Part] | None = None
    expired: Expired = Expired.NEVER
    limits: Mapping[uuid.UUID, Decimal] | None = None


# ---------------------------------------------------------------------- stored parts


def to_json(parts: Iterable[Part] | None) -> list[dict[str, Any]] | None:
    if parts is None:
        return None
    return [{"batch_id": str(p.batch_id), "quantity": plain(p.quantity)} for p in parts]


def from_json(raw: Iterable[Mapping[str, Any]] | None) -> list[Part] | None:
    if raw is None:
        return None
    return [Part(uuid.UUID(r["batch_id"]), Decimal(r["quantity"])) for r in raw]


# ---------------------------------------------------------------------- typed batches


def _refuse_untracked(item: InventoryItem) -> NoReturn:
    raise ValidationDomainError(f"'{item.sku}' does not track batches; leave the batches out")


def _base_quantities(
    item: InventoryItem, batches: Sequence[BatchIn], line: EnteredLine
) -> list[Decimal]:
    try:
        return split_to_base(
            [b.quantity for b in batches],
            typed_total=(
                line.entered_quantity if line.entered_quantity is not None else line.quantity
            ),
            base_total=line.quantity,
            factor=line.unit_factor or Decimal("1"),
            whole=item.whole_units_only,
        )
    except ValueError as exc:
        raise ValidationDomainError(f"Batches of '{item.sku}': {exc}") from exc


def _batches_of_item(
    db: Session, item: InventoryItem, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, ItemBatch]:
    wanted = set(ids)
    found = {
        b.id: b
        for b in db.scalars(
            select(ItemBatch)
            .where(ItemBatch.item_id == item.id, ItemBatch.id.in_(wanted))
            .execution_options(populate_existing=True)
        )
    }
    if len(found) != len(wanted):
        raise ValidationDomainError(f"A chosen batch is not a batch of '{item.sku}'")
    return found


def chosen_parts(
    db: Session, item: InventoryItem, batches: Sequence[BatchIn] | None, line: EnteredLine
) -> list[Part] | None:
    """Existing batches the user picked for a line, in base units; None when none were sent."""
    if not batches:
        return None
    if not item.tracks_batches:
        _refuse_untracked(item)
    ids = [b.batch_id for b in batches if b.batch_id is not None]
    if len(ids) != len(batches):
        raise ValidationDomainError(f"Choose existing batches of '{item.sku}' from the list")
    _batches_of_item(db, item, ids)
    quantities = _base_quantities(item, batches, line)
    return [Part(batch_id, q) for batch_id, q in zip(ids, quantities, strict=True)]


@dataclass(frozen=True)
class KnownBatch:
    """What a batch says on its label: stored, or typed earlier in the same file."""

    batch_no: str
    mfg_date: date | None
    expiry_date: date | None

    @classmethod
    def of(cls, batch: ItemBatch) -> "KnownBatch":
        return cls(batch.batch_no, batch.mfg_date, batch.expiry_date)


def typed_batch_no(item: InventoryItem, typed: BatchFields) -> str:
    """Number of the batch that a typed number and dates mean, after the rules of the item."""
    if item.track_expiry and typed.expiry_date is None:
        raise ValidationDomainError(f"Enter the expiry date of '{item.sku}'")
    if item.track_batch:
        if typed.batch_no is None:
            raise ValidationDomainError(f"Enter the batch number of '{item.sku}'")
        number = typed.batch_no
    else:
        assert typed.expiry_date is not None  # track_expiry, checked above
        number = expiry_batch_no(typed.expiry_date)
        if typed.batch_no is not None and batch_key(typed.batch_no) != number:
            raise ValidationDomainError(
                f"'{item.sku}' only tracks expiry dates; leave the batch number out"
            )
    if typed.mfg_date is not None and typed.mfg_date > business_today():
        raise ValidationDomainError(
            f"The manufacturing date of '{item.sku}' ({typed.mfg_date}) is in the future"
        )
    return number


def check_same_dates(item: InventoryItem, typed: BatchFields, batch: KnownBatch) -> None:
    """409 when the typed dates are not the dates the batch is known with."""
    for label, new, known in (
        ("expiry", typed.expiry_date, batch.expiry_date),
        ("manufacturing", typed.mfg_date, batch.mfg_date),
    ):
        # A missing manufacturing date does not matter; a missing expiry date does.
        if new is not None and new != known and (known is not None or label == "expiry"):
            raise ConflictError(
                f"Batch {batch.batch_no} of '{item.sku}' is known with the {label} date "
                f"{known or '(none)'}, not {new}. Check the label, or have the batch corrected",
                code="batch_date_differs",
            )


def check_mfg_fits(typed: BatchFields, batch: KnownBatch) -> None:
    """A typed manufacturing date fills an empty one, if it fits the expiry date."""
    if (
        typed.mfg_date is not None
        and batch.mfg_date is None
        and batch.expiry_date is not None
        and typed.mfg_date > batch.expiry_date
    ):
        raise ValidationDomainError(
            f"The manufacturing date of batch {batch.batch_no} is after its expiry date"
        )


def find_or_check_batch(
    db: Session, item: InventoryItem, typed: BatchFields
) -> tuple[ItemBatch | None, str]:
    """The batch these fields mean, or None and the number of the new batch. The item row must
    be locked before a new batch is made from the answer."""
    if typed.batch_id is not None:
        known_batch = _batches_of_item(db, item, [typed.batch_id])[typed.batch_id]
        return known_batch, known_batch.batch_no
    number = typed_batch_no(item, typed)
    batch = db.scalar(
        select(ItemBatch)
        .where(ItemBatch.item_id == item.id, ItemBatch.batch_key == batch_key(number))
        .execution_options(populate_existing=True)
    )
    if batch is None:
        return None, number
    check_same_dates(item, typed, KnownBatch.of(batch))
    return batch, batch.batch_no


def get_or_create_batch(
    db: Session,
    item: InventoryItem,
    typed: BatchFields,
    *,
    actor_id: uuid.UUID,
    allow_expired: bool,
    allow_placeholder: bool = False,
) -> ItemBatch:
    batch, number = find_or_check_batch(db, item, typed)
    if batch is not None and not allow_placeholder:
        refuse_placeholder(item, batch)
    expiry = batch.expiry_date if batch is not None else typed.expiry_date
    if not allow_expired and is_expired(expiry, business_today()):
        raise ValidationDomainError(
            f"Batch {number} of '{item.sku}' expired on {expiry} and cannot be received"
        )
    if batch is None:
        batch = ItemBatch(
            item_id=item.id,
            batch_no=number,
            batch_key=batch_key(number),
            mfg_date=typed.mfg_date,
            expiry_date=typed.expiry_date,
            created_by=actor_id,
        )
        db.add(batch)
    elif typed.mfg_date is not None and batch.mfg_date is None:
        check_mfg_fits(typed, KnownBatch.of(batch))
        batch.mfg_date = typed.mfg_date
        record_audit(
            db,
            actor_id=actor_id,
            action="batch.fill_mfg_date",
            entity_type="item_batch",
            entity_id=str(batch.id),
            details={
                "sku": item.sku,
                "batch_no": batch.batch_no,
                "from": {"mfg_date": None},
                "to": {"mfg_date": typed.mfg_date.isoformat()},
            },
        )
    db.flush()
    return batch


def arriving_quantities(
    item: InventoryItem, batches: Sequence[BatchIn] | None, line: EnteredLine
) -> list[Decimal] | None:
    """Base quantity of every typed batch of goods that come in; None when the item has no
    batches. Refuses missing and unwanted batches."""
    if not item.tracks_batches:
        if batches:
            _refuse_untracked(item)
        return None
    if not batches:
        raise _batches_needed(item)
    return _base_quantities(item, batches, line)


def arrivals(
    db: Session,
    item: InventoryItem,
    batches: Sequence[BatchIn] | None,
    line: EnteredLine,
    *,
    actor_id: uuid.UUID,
    allow_expired: bool = False,
    allow_placeholder: bool = False,
) -> list[Part] | None:
    """Batches typed for goods that come in; new ones are created. Call it after the item row is
    locked, so that two receipts of the same new number find one batch."""
    quantities = arriving_quantities(item, batches, line)
    if quantities is None or batches is None:
        return None
    parts: list[Part] = []
    for typed, quantity in zip(batches, quantities, strict=True):
        batch = get_or_create_batch(
            db,
            item,
            typed,
            actor_id=actor_id,
            allow_expired=allow_expired,
            allow_placeholder=allow_placeholder,
        )
        if any(p.batch_id == batch.id for p in parts):
            raise ValidationDomainError(
                f"Batch {batch.batch_no} of '{item.sku}' is entered twice; put the quantities "
                "together"
            )
        parts.append(Part(batch.id, quantity))
    return parts


def _batches_needed(item: InventoryItem) -> ValidationDomainError:
    what = (
        "batch number and expiry date"
        if item.track_batch and item.track_expiry
        else "batch number"
        if item.track_batch
        else "expiry date"
    )
    return ValidationDomainError(f"Enter the {what} of '{item.sku}'", code="batch_required")


# --------------------------------------------------------------------------- planning


def batch_stock(
    db: Session, location_id: uuid.UUID, item_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[uuid.UUID, BatchStock]]:
    """Batches with stock at a location: item -> batch -> stock."""
    stock: dict[uuid.UUID, dict[uuid.UUID, BatchStock]] = {}
    rows = db.execute(
        select(
            BatchBalance.item_id,
            BatchBalance.batch_id,
            BatchBalance.quantity,
            ItemBatch.batch_no,
            ItemBatch.expiry_date,
            ItemBatch.created_at,
            ItemBatch.is_placeholder,
        )
        .join(ItemBatch, ItemBatch.id == BatchBalance.batch_id)
        .where(
            BatchBalance.item_id.in_(set(item_ids)),
            BatchBalance.location_id == location_id,
            BatchBalance.quantity > 0,
        )
    )
    for r in rows:
        stock.setdefault(r.item_id, {})[r.batch_id] = BatchStock(
            batch_id=r.batch_id,
            batch_no=r.batch_no,
            expiry_date=r.expiry_date,
            created_at=r.created_at,
            quantity=r.quantity,
            is_placeholder=r.is_placeholder,
        )
    return stock


def plan_out(
    db: Session, *, location_id: uuid.UUID, demands: Sequence[Demand]
) -> dict[uuid.UUID | int, list[Part]]:
    """Batches for the lines of one document that leave ``location_id``, by the key of the line.

    One query for all lines. Lines with a choice of the user are planned first, so an automatic
    line cannot take their batch. Items without tracking are not in the answer.
    """
    tracked = [d for d in demands if d.item.tracks_batches]
    if not tracked:
        return {}
    today = business_today()
    stock = batch_stock(db, location_id, (d.item.id for d in tracked))
    plan: dict[uuid.UUID | int, list[Part]] = {}
    for demand in sorted(tracked, key=lambda d: d.chosen is None):  # stable: keeps the order
        pool = stock.setdefault(demand.item.id, {})
        parts = (
            _check_choice(db, demand, demand.chosen, pool, today)
            if demand.chosen is not None
            else _pick(demand, pool, today)
        )
        for part in parts:
            batch = pool[part.batch_id]
            pool[part.batch_id] = replace(batch, quantity=batch.quantity - part.quantity)
        plan[demand.key] = parts
    return plan


def _check_choice(
    db: Session,
    demand: Demand,
    chosen: Sequence[Part],
    pool: Mapping[uuid.UUID, BatchStock],
    today: date,
) -> list[Part]:
    item = demand.item
    batches = _batches_of_item(db, item, (p.batch_id for p in chosen))
    if total(chosen) != demand.quantity:
        raise ValidationDomainError(
            f"The chosen batches of '{item.sku}' add up to {plain(total(chosen))}, the line is "
            f"{plain(demand.quantity)}; choose them again"
        )
    if item.whole_units_only and any(p.quantity % 1 != 0 for p in chosen):
        raise ValidationDomainError(
            f"'{item.sku}' only takes whole {item.unit_of_measure}; choose the batches again"
        )
    for part in chosen:
        batch = batches[part.batch_id]
        expired = is_expired(batch.expiry_date, today)
        if expired and demand.expired is Expired.NEVER:
            raise ConflictError(
                f"Batch {batch.batch_no} of '{item.sku}' expired on {batch.expiry_date} and "
                "cannot be sold",
                code="expired_stock",
            )
        if not expired and demand.expired is Expired.ONLY:
            raise ConflictError(
                f"Batch {batch.batch_no} of '{item.sku}' is not expired; use another reason"
            )
        if demand.limits is not None and part.quantity > demand.limits.get(batch.id, ZERO):
            raise ConflictError(
                f"Only {plain(demand.limits.get(batch.id, ZERO))} of batch {batch.batch_no} of "
                f"'{item.sku}' can still be returned to that receipt"
            )
        left = pool[batch.id].quantity if batch.id in pool else ZERO
        if part.quantity > left:
            raise ConflictError(
                f"Only {plain(left)} of batch {batch.batch_no} of '{item.sku}' left here",
                code="insufficient_batch",
            )
    return list(chosen)


def _pick(demand: Demand, pool: Mapping[uuid.UUID, BatchStock], today: date) -> list[Part]:
    usable = []
    for batch in pool.values():
        expired = is_expired(batch.expiry_date, today)
        if expired and demand.expired in (Expired.NEVER, Expired.CHOSEN):
            continue
        if not expired and demand.expired is Expired.ONLY:
            continue
        if demand.limits is not None:
            allowed = demand.limits.get(batch.batch_id, ZERO)
            batch = replace(batch, quantity=min(batch.quantity, allowed))
        usable.append(batch)
    parts, missing = take(usable, demand.quantity)
    if missing <= ZERO:
        return parts
    sku, found = demand.item.sku, demand.quantity - missing
    here = sum((b.quantity for b in pool.values()), ZERO)
    if here < demand.quantity:
        raise ConflictError(
            f"Insufficient available stock for {sku}: available {here}, "
            f"requested deduction {demand.quantity}",
            code="insufficient_stock",
        )
    if demand.expired is Expired.ONLY:
        raise ConflictError(f"Only {plain(found)} of {sku} are expired here")
    if demand.limits is not None:
        raise ConflictError(f"Only {plain(found)} of {sku} from that receipt are left here")
    verb = "sold" if demand.expired is Expired.NEVER else "sent"
    raise ConflictError(
        f"Only {plain(found)} of {sku} can be {verb}; {plain(here - found)} are expired",
        code="expired_stock",
    )


def pick_from_line(
    db: Session,
    item: InventoryItem,
    left: Mapping[uuid.UUID, Decimal],
    quantity: Decimal,
    chosen: Sequence[Part] | None,
    *,
    what: str,
) -> list[Part]:
    """Part of a line that went out before: goods a customer returns, or a transfer that
    arrives. ``left``: what is still open of each batch of that line."""
    batches = _batches_of_item(db, item, left)
    if chosen is None:
        parts, missing = take(
            (
                BatchStock(b.id, b.batch_no, b.expiry_date, b.created_at, left[b.id],
                           b.is_placeholder)
                for b in batches.values()
            ),
            quantity,
        )
        if missing > ZERO:
            raise ConflictError(
                f"Only {plain(quantity - missing)} of '{item.sku}' {what} by batch"
            )
        return parts
    numbers = {b.id: b.batch_no for b in _batches_of_item(
        db, item, (p.batch_id for p in chosen)).values()}
    for part in chosen:
        open_quantity = left.get(part.batch_id, ZERO)
        if part.quantity > open_quantity:
            raise ConflictError(
                f"Only {plain(open_quantity)} of batch {numbers[part.batch_id]} of "
                f"'{item.sku}' {what}"
            )
    return list(chosen)


# ------------------------------------------------------------------ batches of movements


def parts_of_movements(
    db: Session, movement_ids: Iterable[uuid.UUID | None]
) -> dict[uuid.UUID, list[Part]]:
    """Batches of these movements, without the sign. Movements without batches are left out."""
    ids = {i for i in movement_ids if i is not None}
    out: dict[uuid.UUID, list[Part]] = {}
    if not ids:
        return out
    for movement_id, batch_id, delta in db.execute(
        select(
            StockBatchEntry.stock_movement_id,
            StockBatchEntry.batch_id,
            StockBatchEntry.quantity_delta,
        ).where(StockBatchEntry.stock_movement_id.in_(ids))
    ):
        assert movement_id is not None
        out.setdefault(movement_id, []).append(Part(batch_id, abs(delta)))
    return out


def describe(
    db: Session, parts: Mapping[Any, Sequence[Part] | None]
) -> dict[Any, list[BatchQuantityOut]]:
    """The parts with number and dates, in the order in which batches leave."""
    ids = {p.batch_id for ps in parts.values() for p in ps or ()}
    if not ids:
        return {}
    batches = {b.id: b for b in db.scalars(select(ItemBatch).where(ItemBatch.id.in_(ids)))}
    out: dict[Any, list[BatchQuantityOut]] = {}
    for key, ps in parts.items():
        known = [
            BatchStock(
                b.id, b.batch_no, b.expiry_date, b.created_at, p.quantity, b.is_placeholder
            )
            for p in ps or ()
            if (b := batches.get(p.batch_id)) is not None
        ]
        if known:
            out[key] = [
                BatchQuantityOut(
                    batch_id=s.batch_id,
                    batch_no=s.batch_no,
                    mfg_date=batches[s.batch_id].mfg_date,
                    expiry_date=s.expiry_date,
                    is_placeholder=s.is_placeholder,
                    quantity=s.quantity,
                )
                for s in in_order(known)
            ]
    return out


def describe_stored(
    db: Session, stored: Mapping[Any, Sequence[Mapping[str, Any]] | None]
) -> dict[Any, list[BatchQuantityOut]]:
    """Batches of adjustment lines: existing ones, or numbers that are made on approval."""
    known = describe(
        db,
        {k: from_json(r for r in raw or () if r.get("batch_id")) for k, raw in stored.items()},
    )
    for key, raw in stored.items():
        new = [
            BatchQuantityOut.model_validate(r) for r in raw or () if not r.get("batch_id")
        ]
        if new:
            known[key] = [*known.get(key, []), *new]
    return known


def planned_arrivals(
    db: Session, item: InventoryItem, batches: Sequence[BatchIn] | None, line: EnteredLine
) -> list[dict[str, Any]] | None:
    """Checked batches of goods that come in when somebody approves; nothing is created yet."""
    if not item.tracks_batches:
        if batches:
            _refuse_untracked(item)
        return None
    if not batches:
        raise _batches_needed(item)
    out: list[dict[str, Any]] = []
    for typed, quantity in zip(batches, _base_quantities(item, batches, line), strict=True):
        batch, number = find_or_check_batch(db, item, typed)
        if batch is not None:
            refuse_placeholder(item, batch)
            entry = {"batch_id": str(batch.id)}
        else:
            entry = {
                "batch_no": number,
                **{
                    name: value.isoformat()
                    for name, value in (
                        ("mfg_date", typed.mfg_date), ("expiry_date", typed.expiry_date)
                    )
                    if value is not None
                },
            }
        if any(entry.items() <= known.items() for known in out):
            raise ValidationDomainError(
                f"Batch {number} of '{item.sku}' is entered twice; put the quantities together"
            )
        out.append({**entry, "quantity": plain(quantity)})
    return out


def approved_arrivals(
    db: Session, item: InventoryItem, stored: Sequence[Mapping[str, Any]], *, actor_id: uuid.UUID
) -> list[Part]:
    """The batches of ``planned_arrivals``, created now where they are new."""
    quantities: dict[uuid.UUID, Decimal] = {}
    for raw in stored:
        fields = BatchFields.model_validate({k: v for k, v in raw.items() if k != "quantity"})
        batch = get_or_create_batch(db, item, fields, actor_id=actor_id, allow_expired=True)
        quantities[batch.id] = quantities.get(batch.id, ZERO) + Decimal(raw["quantity"])
    return [Part(batch_id, quantity) for batch_id, quantity in quantities.items()]


def refuse_placeholder(item: InventoryItem, batch: ItemBatch) -> None:
    if batch.is_placeholder:
        raise ValidationDomainError(
            f"Enter the real batch of '{item.sku}'; '{PLACEHOLDER_NO}' is only for stock from "
            "before batches were tracked"
        )


def describe_movements(
    db: Session, movement_ids: Iterable[uuid.UUID | None]
) -> dict[uuid.UUID, list[BatchQuantityOut]]:
    return describe(db, parts_of_movements(db, movement_ids))


def restarted_since(
    db: Session, movement: StockMovement, location_id: uuid.UUID | None = None
) -> bool:
    """Was the stock at the location (None: anywhere) put into the placeholder after
    ``movement``? Then tracking was off in between, and the batches of the movement no longer say
    where its goods are."""
    stmt = select(StockBatchEntry.id).where(
        StockBatchEntry.item_id == movement.item_id,
        StockBatchEntry.entry_type == BatchEntryType.TRACKING_ON.value,
        StockBatchEntry.created_at > movement.created_at,
    )
    if location_id is not None:
        stmt = stmt.where(StockBatchEntry.location_id == location_id)
    return db.scalar(stmt.limit(1)) is not None


def follow_moves(
    db: Session,
    item: InventoryItem,
    goods: Mapping[uuid.UUID, Decimal],
    *,
    since: datetime,
    branch_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
) -> tuple[dict[uuid.UUID, Decimal], set[uuid.UUID]]:
    """How much of ``goods`` (quantity per batch at ``since``) each batch can hold after the later
    uses of "Move between batches" there, and which batches got some of it that way.

    A move takes along at most what the source can hold of these goods. The source keeps its
    limit as far as the move can have been other goods of that batch: when two deliveries share a
    batch, nobody knows whose goods moved, and lowering both would block goods that are still
    there. What cannot have been other goods has left the source.
    """
    source, target, before = (aliased(StockBatchEntry) for _ in range(3))
    where = StockBatchEntry.location_id if location_id is not None else StockBatchEntry.branch_id
    place = location_id if location_id is not None else branch_id

    def here(entry: Any) -> ColumnElement[bool]:
        return cast(ColumnElement[bool], getattr(entry, where.key) == place)

    in_source = (
        select(func.coalesce(func.sum(before.quantity_delta), 0))
        .where(
            before.batch_id == source.batch_id,
            here(before),
            before.created_at < source.created_at,
        )
        .correlate(source)
        .scalar_subquery()
    )
    moves = db.execute(
        select(source.batch_id, target.batch_id, target.quantity_delta, in_source)
        .join(target, target.group_id == source.group_id)
        .where(
            source.item_id == item.id,
            here(source),
            source.entry_type == BatchEntryType.MOVE.value,
            source.created_at > since,
            source.quantity_delta < 0,
            target.quantity_delta > 0,
        )
        .order_by(source.created_at, source.id)
    ).tuples()
    held = dict(goods)
    most = sum(held.values(), ZERO)
    gained: set[uuid.UUID] = set()
    for from_id, to_id, quantity, stock in moves:
        share = min(quantity, held.get(from_id, ZERO))
        if share <= ZERO:
            continue
        others = max(ZERO, stock - held[from_id])
        held[from_id] -= min(held[from_id], max(ZERO, quantity - others))
        held[to_id] = min(most, held.get(to_id, ZERO) + share)
        gained.add(to_id)
    return held, gained


# ------------------------------------------------------------- inside apply_stock_movement


def placeholder(db: Session, item: InventoryItem, *, actor_id: uuid.UUID) -> ItemBatch:
    batch = db.scalar(
        select(ItemBatch).where(ItemBatch.item_id == item.id, ItemBatch.is_placeholder)
    )
    if batch is None:
        batch = ItemBatch(
            item_id=item.id,
            batch_no=PLACEHOLDER_NO,
            batch_key="",
            is_placeholder=True,
            created_by=actor_id,
        )
        db.add(batch)
        db.flush()
    return batch


def parts_for_movement(
    db: Session,
    *,
    item: InventoryItem,
    location_id: uuid.UUID,
    quantity_delta: Decimal,
    movement_type: MovementType,
    reference_type: MovementReferenceType | None,
    reversed_movement_id: uuid.UUID | None,
    batches: Sequence[Part] | None,
    actor_id: uuid.UUID,
) -> list[Part]:
    """Batches of a movement. The balance and the item must be locked, and on hand checked.

    - ``batches``: what the document planned.
    - A reversal takes exactly the batches of the original. When the original has none (it is
      older than the tracking), goods come into the placeholder, or leave it. Goods of the
      placeholder may have got their real batch since: see ``_out_of_placeholder``.
    - Goods out without a plan: the automatic order.
    - Goods in without batches are refused, so that no path can forget them.
    """
    if not item.tracks_batches:
        if batches:
            _refuse_untracked(item)
        return []
    quantity = abs(quantity_delta)
    goes_out = quantity_delta < ZERO
    if batches is not None:
        if total(batches) != quantity or any(p.quantity <= ZERO for p in batches):
            raise ValidationDomainError(f"The batches of '{item.sku}' do not add up to the line")
        return list(batches)
    if movement_type in UNSUPPORTED_TYPES:
        raise ValidationDomainError(
            f"'{item.sku}' tracks batches or expiry dates and cannot be used in this document"
        )
    if reversed_movement_id is not None:
        original = db.get(StockMovement, reversed_movement_id)
        parts = parts_of_movements(db, [reversed_movement_id]).get(reversed_movement_id)
        if original is not None and parts and not (
            goes_out and restarted_since(db, original, location_id)
        ):
            if total(parts) != quantity:
                raise ConflictError(
                    f"The batches of the original movement of '{item.sku}' do not match"
                )
            if not goes_out:
                return parts
            return _out_of_placeholder(db, item, location_id, parts, original=original)
        return _older_stock(db, item, location_id, quantity, goes_out, actor_id, original)
    if movement_type is MovementType.REVERSAL or (
        reference_type is MovementReferenceType.SHIPMENT_RETURN
    ):
        return _older_stock(db, item, location_id, quantity, goes_out, actor_id)
    if not goes_out:
        raise _batches_needed(item)
    rule = {
        MovementType.SALES_OUT: Expired.NEVER,
        MovementType.TRANSFER_OUT: Expired.CHOSEN,
    }.get(movement_type, Expired.ALSO)
    demand = Demand(key=0, item=item, quantity=quantity, expired=rule)
    return plan_out(db, location_id=location_id, demands=[demand])[0]


def _out_of_placeholder(
    db: Session,
    item: InventoryItem,
    location_id: uuid.UUID,
    parts: list[Part],
    *,
    original: StockMovement | None,
) -> list[Part]:
    """Take goods back out that came into the placeholder. It says that nobody knew the batch, and
    its stock is meant to be moved to the real one: what it no longer holds is taken from the
    batches it was moved to. Never from others: expired goods would leave, and the same quantity
    would stay for sale with the later date of the move."""
    old = db.scalar(
        select(ItemBatch.id).where(ItemBatch.item_id == item.id, ItemBatch.is_placeholder)
    )
    wanted = {p.batch_id: p.quantity for p in parts}
    if old is None or old not in wanted:
        return parts
    pool = batch_stock(db, location_id, [item.id]).get(item.id, {})
    here = min(wanted[old], pool.pop(old).quantity if old in pool else ZERO)
    asked = wanted[old]
    if here == asked:
        return parts
    # Moves from before tracking was switched last say nothing about the goods of today.
    switched = db.scalar(
        select(func.max(StockBatchEntry.created_at)).where(
            StockBatchEntry.item_id == item.id,
            StockBatchEntry.entry_type.in_(
                (BatchEntryType.TRACKING_ON.value, BatchEntryType.TRACKING_OFF.value)
            ),
        )
    )
    starts = [t for t in (switched, original.created_at if original else None) if t is not None]
    moved, _gained = follow_moves(
        db,
        item,
        {old: asked},
        since=max(starts, default=datetime.min.replace(tzinfo=UTC)),
        location_id=location_id,
    )
    wanted[old] = here
    more, missing = take(
        (
            replace(b, quantity=min(moved[b.batch_id], b.quantity - wanted.get(b.batch_id, ZERO)))
            for b in pool.values()
            if b.batch_id in moved
        ),
        asked - here,
    )
    if missing > ZERO:
        raise ConflictError(
            f"Only {plain(asked - missing)} of the {plain(asked)} {item.sku} are still in "
            f"'{PLACEHOLDER_NO}' or in the batches they were moved to; the rest was sold or sent "
            "away",
            code="insufficient_batch",
        )
    for part in more:
        wanted[part.batch_id] = wanted.get(part.batch_id, ZERO) + part.quantity
    return [Part(batch_id, q) for batch_id, q in wanted.items() if q > ZERO]


def _older_stock(
    db: Session,
    item: InventoryItem,
    location_id: uuid.UUID,
    quantity: Decimal,
    goes_out: bool,
    actor_id: uuid.UUID,
    original: StockMovement | None = None,
) -> list[Part]:
    parts = [Part(placeholder(db, item, actor_id=actor_id).id, quantity)]
    if not goes_out:
        return parts
    return _out_of_placeholder(db, item, location_id, parts, original=original)


# ----------------------------------------------------------------------------- writes


def write_entries(
    db: Session,
    *,
    item: InventoryItem,
    location_id: uuid.UUID,
    branch_id: uuid.UUID,
    parts: Sequence[Part],
    sign: int,
    entry_type: BatchEntryType,
    actor_id: uuid.UUID,
    stock_movement_id: uuid.UUID | None = None,
    group_id: uuid.UUID | None = None,
    reason: str | None = None,
) -> None:
    """Change batch quantities and write their ledger rows; the only place that does."""
    if not parts:
        return
    for part in parts:
        if sign < 0:
            _lower(db, item, location_id, part)
        else:
            stmt = pg_insert(BatchBalance).values(
                batch_id=part.batch_id,
                location_id=location_id,
                item_id=item.id,
                quantity=part.quantity,
            )
            db.execute(
                stmt.on_conflict_do_update(
                    index_elements=[BatchBalance.batch_id, BatchBalance.location_id],
                    set_={
                        "quantity": BatchBalance.quantity + stmt.excluded.quantity,
                        "updated_at": func.now(),
                    },
                )
            )
    db.execute(
        insert(StockBatchEntry),
        [
            {
                "batch_id": part.batch_id,
                "item_id": item.id,
                "location_id": location_id,
                "branch_id": branch_id,
                "quantity_delta": sign * part.quantity,
                "entry_type": entry_type.value,
                "stock_movement_id": stock_movement_id,
                "group_id": group_id,
                "reason": reason,
                "performed_by": actor_id,
            }
            for part in parts
        ],
    )


def write_move(
    db: Session,
    *,
    item: InventoryItem,
    location_id: uuid.UUID,
    branch_id: uuid.UUID,
    from_batch_id: uuid.UUID,
    to_batch_id: uuid.UUID,
    quantity: Decimal,
    actor_id: uuid.UUID,
    reason: str,
) -> uuid.UUID:
    """Put goods of one batch into another; stock and value stay as they are. The caller has
    checked the right to do so. Returns the group of the two ledger rows."""
    group_id = uuid.uuid4()
    for batch_id, sign in ((from_batch_id, -1), (to_batch_id, 1)):
        write_entries(
            db,
            item=item,
            location_id=location_id,
            branch_id=branch_id,
            parts=[Part(batch_id, quantity)],
            sign=sign,
            entry_type=BatchEntryType.MOVE,
            actor_id=actor_id,
            group_id=group_id,
            reason=reason,
        )
    return group_id


def _lower(db: Session, item: InventoryItem, location_id: uuid.UUID, part: Part) -> None:
    left = db.scalar(
        update(BatchBalance)
        .where(
            BatchBalance.batch_id == part.batch_id,
            BatchBalance.location_id == location_id,
            BatchBalance.quantity >= part.quantity,
        )
        .values(quantity=BatchBalance.quantity - part.quantity, updated_at=func.now())
        .returning(BatchBalance.quantity)
        .execution_options(synchronize_session=False)
    )
    if left is None:
        here = db.scalar(
            select(BatchBalance.quantity).where(
                BatchBalance.batch_id == part.batch_id, BatchBalance.location_id == location_id
            )
        )
        number = db.scalar(select(ItemBatch.batch_no).where(ItemBatch.id == part.batch_id))
        raise ConflictError(
            f"Only {plain(here or ZERO)} of batch {number} of '{item.sku}' left here, "
            f"{plain(part.quantity)} needed; the rest was sold or moved",
            code="insufficient_batch",
        )


def undo_deleted_movement(db: Session, item: InventoryItem, movement: StockMovement) -> None:
    """Take a movement that will be deleted out of the batches, or refuse."""
    parts = parts_of_movements(db, [movement.id]).get(movement.id)
    if parts is None and not item.tracks_batches:
        return
    if (
        parts is None
        or not item.tracks_batches
        or restarted_since(db, movement, movement.location_id)
    ):
        raise ConflictError(
            f"This movement is older than the batch tracking of '{item.sku}'; correct the stock "
            "with an adjustment."
        )
    for part in parts:
        if movement.quantity_delta > ZERO:
            _lower(db, item, movement.location_id, part)
        else:
            db.execute(
                update(BatchBalance)
                .where(
                    BatchBalance.batch_id == part.batch_id,
                    BatchBalance.location_id == movement.location_id,
                )
                .values(quantity=BatchBalance.quantity + part.quantity, updated_at=func.now())
                .execution_options(synchronize_session=False)
            )
    db.execute(
        delete(StockBatchEntry)
        .where(StockBatchEntry.stock_movement_id == movement.id)
        .execution_options(synchronize_session=False)
    )
