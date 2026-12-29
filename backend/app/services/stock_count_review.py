"""What a stock take found: expected quantities, differences, problems and the review.

``evaluate`` reads the stock and the movements since each count in one statement, so both belong
to the same moment. Nothing here writes, except ``store_results`` on the lines of the count.
"""

import uuid
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, exists, func, literal, or_, select, true, tuple_, update
from sqlalchemy.orm import Session, aliased

from app.domain.batches import ZERO, plain
from app.domain.enums import (
    BatchEntryType,
    ItemStatus,
    MovementReferenceType,
    MovementType,
    StockAdjustmentStatus,
    StockCountStatus,
)
from app.domain.stock_counts import BatchDifference, allocate, gives_later_dates
from app.models.auth import User
from app.models.batch import BatchBalance, ItemBatch, StockBatchEntry
from app.models.catalogue import Category, InventoryItem
from app.models.inventory import InventoryBalance, StockMovement
from app.models.stock_adjustment import StockAdjustment, StockAdjustmentLine
from app.models.stock_count import StockCount, StockCountEntry, StockCountLine
from app.schemas.stock_counts import (
    CountBatchOut,
    CountProblemOut,
    ReviewArchivedOut,
    ReviewBatchOut,
    ReviewFilter,
    ReviewLineOut,
    ReviewMovementOut,
    ReviewMoveOut,
    ReviewTotalsOut,
    ReviewVoidedOut,
)
from app.services.inventory_service import quantize_cost

ADJUSTMENT_TYPES = (
    MovementType.MANUAL_ADJUST_INCREASE.value,
    MovementType.MANUAL_ADJUST_DECREASE.value,
    MovementType.DEFECT_SCRAP.value,
)
# Undoing these corrects stock by hand; other documents have an own workflow.
RECEIPT_TYPES = (MovementReferenceType.RECEIPT.value, MovementReferenceType.OPENING.value)
MAX_SHOWN_MOVEMENTS = 20
MAX_SHOWN_ARCHIVED = 100
# How long the write-off of earlier-dated goods makes a gain of later-dated ones suspicious.
SWAP_DAYS = 90


@dataclass(frozen=True)
class Problem:
    """``count``: the counters can solve it, so it stops the submit too. ``approval``: only the
    approver sees it, because it says something about the stock.

    In a hidden count a ``count`` problem must not depend on the expected quantity: counters could
    try quantities until it appears.
    """

    code: str
    message: str
    stage: Literal["count", "approval"] = "count"
    batches: tuple[dict[str, Any], ...] = ()


@dataclass
class Evaluated:
    line_id: uuid.UUID
    item_id: uuid.UUID
    sku: str
    name: str
    counted: Decimal
    started_at: datetime
    counted_at: datetime
    tracks_batches: bool
    on_hand: Decimal
    reserved: Decimal
    held_cost: Decimal
    item_cost: Decimal
    expected: Decimal
    moved_after: Decimal
    moved_after_count: int
    problems: list[Problem] = field(default_factory=list)
    # {"batches": [...], "changes": [...], "moves": [...]}; the last two name a batch by its
    # place in the first.
    batch_result: dict[str, Any] | None = None

    @property
    def difference(self) -> Decimal:
        return self.counted - self.expected

    @property
    def has_correction(self) -> bool:
        return self.difference != ZERO or bool(self.batch_result and self.batch_result["moves"])

    @property
    def unit_cost(self) -> Decimal:
        """The cost a difference is booked at (``get_warehouse_unit_cost``)."""
        if self.on_hand > ZERO or self.held_cost > ZERO:
            return self.held_cost
        return self.item_cost


def _before_the_end(db: Session, count: StockCount) -> list[ColumnElement[bool]]:
    """For a finished count: movements since its end, and its own, are not "after counting"."""
    ended = count.approved_at or count.cancelled_at
    if ended is None:
        return []
    rules: list[ColumnElement[bool]] = [StockMovement.created_at <= ended]
    if count.stock_adjustment_id is not None:
        code = db.scalar(
            select(StockAdjustment.reference_code).where(
                StockAdjustment.id == count.stock_adjustment_id
            )
        )
        rules.append(StockMovement.reference_id.is_distinct_from(code))
    return rules


def evaluate(db: Session, count: StockCount) -> list[Evaluated]:
    """Every counted line that is not left out, by SKU."""
    line, item, moved = StockCountLine, InventoryItem, StockMovement
    undone = aliased(StockMovement)
    after = and_(moved.created_at > line.counted_at, *_before_the_end(db, count))
    saved_at = (
        select(func.max(StockCountEntry.saved_at))
        .where(StockCountEntry.line_id == line.id, StockCountEntry.voided_at.is_(None))
        .correlate(line)
        .scalar_subquery()
    )
    # A correction between the counting and the typing of a paper sheet already put a part of the
    # difference right. After the entry is saved the guard stops them.
    adjusted = or_(
        and_(
            moved.movement_type.in_(ADJUSTMENT_TYPES),
            moved.reference_type.in_(
                (MovementReferenceType.ADJUSTMENT.value, MovementReferenceType.DEFECT.value)
            ),
        ),
        undone.movement_type.in_(ADJUSTMENT_TYPES),
        undone.reference_type.in_(RECEIPT_TYPES),
    )
    since = (
        select(
            func.coalesce(func.sum(moved.quantity_delta).filter(after), 0).label("quantity"),
            func.count().filter(after).label("number"),
            func.count().filter(moved.created_at <= line.counted_at).label("during"),
            func.count().filter(and_(adjusted, moved.created_at <= saved_at)).label("adjusted"),
        )
        .select_from(moved)
        .outerjoin(undone, undone.id == moved.reversed_movement_id)
        .where(
            moved.item_id == line.item_id,
            moved.location_id == count.location_id,
            moved.created_at > line.started_at,
        )
        .correlate(line)
        .lateral("since")
    )
    pending = (
        select(func.min(StockAdjustment.reference_code))
        .join(StockAdjustmentLine, StockAdjustmentLine.adjustment_id == StockAdjustment.id)
        .where(
            StockAdjustmentLine.item_id == line.item_id,
            StockAdjustment.location_id == count.location_id,
            StockAdjustment.status == StockAdjustmentStatus.PENDING.value,
        )
        .correlate(line)
        .scalar_subquery()
    )
    balance = InventoryBalance
    rows = db.execute(
        select(
            line.id,
            line.item_id,
            line.counted_qty,
            line.started_at,
            line.counted_at,
            line.track_batch,
            line.track_expiry,
            item.sku,
            item.name,
            item.status,
            item.track_batch.label("item_batch"),
            item.track_expiry.label("item_expiry"),
            item.unit_cost.label("item_cost"),
            func.coalesce(balance.quantity_on_hand, 0).label("on_hand"),
            func.coalesce(balance.quantity_reserved, 0).label("reserved"),
            func.coalesce(balance.unit_cost, 0).label("held_cost"),
            since.c.quantity,
            since.c.number,
            since.c.during,
            since.c.adjusted,
            pending.label("pending"),
        )
        .join(item, item.id == line.item_id)
        .outerjoin(
            balance,
            and_(balance.item_id == line.item_id, balance.location_id == count.location_id),
        )
        .join(since, true())
        .where(line.count_id == count.id, line.counted_qty.is_not(None), ~line.left_out)
        .order_by(item.sku)
    ).all()
    out = []
    for r in rows:
        found = Evaluated(
            line_id=r.id,
            item_id=r.item_id,
            sku=r.sku,
            name=r.name,
            counted=r.counted_qty,
            started_at=r.started_at,
            counted_at=r.counted_at,
            tracks_batches=r.track_batch or r.track_expiry,
            on_hand=Decimal(r.on_hand),
            reserved=Decimal(r.reserved),
            held_cost=Decimal(r.held_cost),
            item_cost=r.item_cost,
            expected=Decimal(r.on_hand) - Decimal(r.quantity),
            moved_after=Decimal(r.quantity),
            moved_after_count=r.number,
        )
        if (r.track_batch, r.track_expiry) != (r.item_batch, r.item_expiry):
            found.problems.append(
                Problem("tracking_changed", "Batch tracking was switched; count it again")
            )
        if r.during:
            found.problems.append(
                Problem(
                    "moved_while_counted",
                    "Sold, received or moved while it was being counted; count it again",
                )
            )
        elif r.adjusted:
            found.problems.append(_corrected())
        if r.pending is not None:
            found.problems.append(
                Problem("pending_adjustment", f"Decide {r.pending} first, it changes this item too")
            )
        if r.status == ItemStatus.ARCHIVED.value:
            found.problems.append(
                Problem("archived", "Archived since it was counted; restore it first", "approval")
            )
        out.append(found)
    _evaluate_batches(db, count, [e for e in out if e.tracks_batches])
    counting = count.status == StockCountStatus.COUNTING.value
    for found in out:
        _check_result(found, counting=counting)
    return out


def _corrected() -> Problem:
    return Problem(
        "corrected_after_count",
        "Its stock was corrected after this sheet was counted; count it again",
    )


def _check_result(e: Evaluated, *, counting: bool) -> None:
    after = e.on_hand + e.difference  # = counted, with what moved since
    # While people count, a loss makes no difference here: it would tell the expected quantity.
    if after < ZERO and (counting or e.difference < ZERO):
        e.problems.append(
            Problem("sold_more", "More was sold after the count than was counted; count it again")
        )
    elif e.difference < ZERO and after < e.reserved:
        e.problems.append(
            Problem(
                "reserved",
                f"{plain(e.reserved)} are reserved, but only {plain(after)} would be left; "
                "release them first",
                "approval",
            )
        )
    if e.difference > ZERO and e.on_hand == ZERO and e.unit_cost <= ZERO:
        e.problems.append(
            Problem("no_cost", "It has no cost price; set its cost first", "approval")
        )


def _evaluate_batches(db: Session, count: StockCount, lines: list[Evaluated]) -> None:
    if not lines:
        return
    by_line = {e.line_id: e for e in lines}
    entry = StockCountEntry
    counted = db.execute(
        select(
            entry.line_id,
            entry.item_id,
            entry.batch_id,
            entry.batch_key,
            func.min(entry.batch_no).label("batch_no"),
            func.max(entry.mfg_date).label("mfg_date"),
            entry.expiry_date,
            func.sum(entry.quantity).label("quantity"),
        )
        .join(StockCountLine, StockCountLine.id == entry.line_id)
        .where(
            StockCountLine.count_id == count.id,
            entry.voided_at.is_(None),
            or_(entry.batch_id.is_not(None), entry.batch_key.is_not(None)),
        )
        .group_by(
            entry.line_id, entry.item_id, entry.batch_id, entry.batch_key, entry.expiry_date
        )
    ).all()
    # Batches that were new when they were typed may exist by now.
    new_keys = {(r.item_id, r.batch_key) for r in counted if r.batch_id is None}
    known_by_key = _load_batches(db, new_keys)

    ledger, line = StockBatchEntry, StockCountLine
    since = (
        select(
            func.coalesce(
                func.sum(ledger.quantity_delta).filter(ledger.created_at > line.counted_at), 0
            ).label("quantity"),
            func.count()
            .filter(ledger.entry_type != BatchEntryType.MOVEMENT.value)
            .label("corrected"),
        )
        .where(
            ledger.batch_id == ItemBatch.id,
            ledger.location_id == count.location_id,
            ledger.created_at > line.started_at,
        )
        .correlate(line, ItemBatch)
        .lateral("since")
    )
    # Per line and batch: what is here now and what the system expected at the count.
    here: dict[uuid.UUID, dict[str, dict[str, Any]]] = {e.line_id: {} for e in lines}
    now: dict[tuple[uuid.UUID, str], Decimal] = {}
    corrected: set[uuid.UUID] = set()
    for row in db.execute(
        select(line.id, ItemBatch, BatchBalance.quantity, since.c.quantity, since.c.corrected)
        .join(ItemBatch, ItemBatch.item_id == line.item_id)
        .join(
            BatchBalance,
            and_(
                BatchBalance.batch_id == ItemBatch.id,
                BatchBalance.location_id == count.location_id,
            ),
        )
        .join(since, true())
        .where(line.count_id == count.id, line.counted_qty.is_not(None), ~line.left_out)
        .execution_options(populate_existing=True)
    ):
        line_id: uuid.UUID = row[0]
        batch: ItemBatch = row[1]
        quantity: Decimal = row[2]
        if line_id not in by_line:
            continue
        if row[4]:
            corrected.add(line_id)
        now[line_id, batch.batch_key] = quantity
        here[line_id][batch.batch_key] = _batch_row(
            batch.id, batch.batch_no, batch.batch_key, batch.mfg_date, batch.expiry_date,
            batch.is_placeholder, expected=quantity - row[3],
        )
    chosen = {
        b.id: b
        for b in db.scalars(
            select(ItemBatch).where(
                ItemBatch.id.in_({r.batch_id for r in counted if r.batch_id is not None})
            )
        )
    }
    for r in counted:
        e = by_line.get(r.line_id)
        if e is None:
            continue
        known = (
            chosen[r.batch_id]
            if r.batch_id is not None
            else known_by_key.get((r.item_id, r.batch_key))
        )
        if known is None:
            key, fresh = r.batch_key, _batch_row(
                None, r.batch_no, r.batch_key, r.mfg_date, r.expiry_date, False, expected=ZERO
            )
        else:
            key, fresh = known.batch_key, _batch_row(
                known.id, known.batch_no, known.batch_key, known.mfg_date, known.expiry_date,
                known.is_placeholder, expected=ZERO,
            )
            if r.batch_id is None and r.expiry_date != known.expiry_date:
                e.problems.append(
                    Problem(
                        "batch_differs",
                        f"Batch {known.batch_no} is known with another expiry date by now; count "
                        "it again",
                    )
                )
        target = here[r.line_id].setdefault(key, fresh)
        target["counted"] = (target["counted"] or ZERO) + r.quantity
    for e in lines:
        _finish_batches(e, here[e.line_id], now, e.line_id in corrected, blind=count.is_blind)


def _load_batches(
    db: Session, keys: Collection[tuple[uuid.UUID, str]]
) -> dict[tuple[uuid.UUID, str], ItemBatch]:
    if not keys:
        return {}
    return {
        (b.item_id, b.batch_key): b
        for b in db.scalars(
            select(ItemBatch)
            .where(tuple_(ItemBatch.item_id, ItemBatch.batch_key).in_(keys))
            .execution_options(populate_existing=True)
        )
    }


def _batch_row(
    batch_id: uuid.UUID | None,
    batch_no: str,
    batch_key: str,
    mfg_date: date | None,
    expiry_date: date | None,
    is_placeholder: bool,
    *,
    expected: Decimal,
) -> dict[str, Any]:
    return {
        "batch_id": batch_id,
        "batch_no": batch_no,
        "batch_key": batch_key,
        "mfg_date": mfg_date,
        "expiry_date": expiry_date,
        "is_placeholder": is_placeholder,
        "expected": expected,
        "counted": None,
    }


def _finish_batches(
    e: Evaluated,
    batches: dict[str, dict[str, Any]],
    now: dict[tuple[uuid.UUID, str], Decimal],
    corrected: bool,
    *,
    blind: bool,
) -> None:
    """Differences per batch, what is still open, and how the differences are booked."""
    rows = sorted(
        (b for b in batches.values() if b["expected"] != ZERO or b["counted"] is not None),
        key=lambda b: (not b["is_placeholder"], b["expiry_date"] or date.max, b["batch_key"]),
    )
    known_problems = {p.code for p in e.problems}
    if (
        (corrected or sum((b["expected"] for b in rows), ZERO) != e.expected)
        and not known_problems & {"moved_while_counted", "corrected_after_count"}
    ):
        e.problems.append(_corrected())
    missing = [b for b in rows if b["counted"] is None]
    if missing:
        names = ", ".join(b["batch_no"] for b in missing[:5]) + (", ..." if missing[5:] else "")
        e.problems.append(
            Problem(
                "batches_open",
                f"Count these batches too, or enter 0: {names}",
                batches=tuple(missing),
            )
        )
    differences = []
    for index, b in enumerate(rows):
        difference = (b["counted"] or ZERO) - b["expected"]
        b["difference"] = difference
        if b["counted"] is None:
            continue
        if b["is_placeholder"] and difference > ZERO:
            e.problems.append(
                Problem(
                    "older_stock",
                    f"Too many are entered as '{b['batch_no']}'; enter the batch or date on the "
                    "label",
                    "approval" if blind else "count",
                )
            )
        if now.get((e.line_id, b["batch_key"]), ZERO) + difference < ZERO:
            e.problems.append(
                Problem(
                    "sold_more",
                    f"More of batch {b['batch_no']} was sold after the count than was counted; "
                    "count it again",
                )
            )
        differences.append(
            BatchDifference(index, difference, b["expiry_date"], b["is_placeholder"])
        )
    result = allocate(differences)
    e.batch_result = {
        "batches": [
            {
                **b,
                "batch_id": str(b["batch_id"]) if b["batch_id"] else None,
                "mfg_date": b["mfg_date"].isoformat() if b["mfg_date"] else None,
                "expiry_date": b["expiry_date"].isoformat() if b["expiry_date"] else None,
                "expected": plain(b["expected"]),
                "counted": plain(b["counted"] or ZERO),
                "difference": plain(b["difference"]),
            }
            for b in rows
        ],
        "changes": [{"batch": k, "quantity": plain(q)} for k, q in result.changes],
        "moves": [
            {"from": m.source, "to": m.target, "quantity": plain(m.quantity), "later": m.later}
            for m in result.moves
        ],
    }


def same_result(e: Evaluated, line: Any) -> bool:
    """Is it still what was submitted? A batch that was new then may exist by now."""

    def by_batch(result: dict[str, Any] | None) -> dict[str, str] | None:
        if result is None:
            return None
        return {b["batch_key"]: b["difference"] for b in result["batches"]}

    return bool(
        e.expected == line.expected_qty
        and e.counted - e.expected == line.difference_qty
        and by_batch(e.batch_result) == by_batch(line.batch_result)
    )


def store_results(db: Session, results: Iterable[Evaluated]) -> None:
    rows = [
        {
            "id": e.line_id,
            "expected_qty": e.expected,
            "difference_qty": e.difference,
            "batch_result": e.batch_result,
        }
        for e in results
    ]
    if rows:
        db.execute(update(StockCountLine), rows)


def problems_out(results: Iterable[Evaluated], *, stage: str | None) -> list[CountProblemOut]:
    return [
        CountProblemOut(
            item_id=e.item_id,
            sku=e.sku,
            name=e.name,
            code=p.code,
            message=p.message,
            batches=[CountBatchOut.model_validate(_plain_batch(b)) for b in p.batches],
        )
        for e in results
        for p in e.problems
        if stage is None or p.stage == stage
    ]


def _plain_batch(b: dict[str, Any]) -> dict[str, Any]:
    return {
        k: b[k] for k in ("batch_id", "batch_no", "mfg_date", "expiry_date", "is_placeholder")
    }


# ------------------------------------------------------------------------------ review


def review_lines(db: Session, count: StockCount) -> list[ReviewLineOut]:
    """All lines of a submitted or posted count, differences first; movements are added for the
    page only (``add_movements``)."""
    ended = count.status != StockCountStatus.SUBMITTED.value
    results = {e.line_id: e for e in evaluate(db, count)}
    booked = (
        {
            item_id: (unit_cost, value)
            for item_id, unit_cost, value in db.execute(
                select(
                    StockAdjustmentLine.item_id,
                    StockAdjustmentLine.unit_cost_snapshot,
                    StockAdjustmentLine.line_cost_impact,
                ).where(StockAdjustmentLine.adjustment_id == count.stock_adjustment_id)
            )
        }
        if count.stock_adjustment_id is not None
        else {}
    )
    counters: dict[uuid.UUID, list[str]] = {}
    for line_id, name in db.execute(
        select(StockCountEntry.line_id, User.username)
        .join(User, User.id == StockCountEntry.counted_by)
        .join(StockCountLine, StockCountLine.id == StockCountEntry.line_id)
        .where(StockCountLine.count_id == count.id, StockCountEntry.voided_at.is_(None))
        .distinct()
        .order_by(User.username)
    ):
        counters.setdefault(line_id, []).append(name)

    voided = {
        line_id: number
        for line_id, number in db.execute(
            select(StockCountEntry.line_id, func.count())
            .join(StockCountLine, StockCountLine.id == StockCountEntry.line_id)
            .where(StockCountLine.count_id == count.id, StockCountEntry.voided_at.is_not(None))
            .group_by(StockCountEntry.line_id)
        )
    }
    swapped = _possible_swaps(db, count)

    line, item, balance = StockCountLine, InventoryItem, InventoryBalance
    out = []
    for r in db.execute(
        select(
            line,
            item.sku,
            item.name,
            item.name_bn,
            item.unit_of_measure,
            item.unit_cost.label("item_cost"),
            Category.name.label("category_name"),
            func.coalesce(balance.quantity_on_hand, 0).label("on_hand"),
            func.coalesce(balance.quantity_in_transit, 0).label("in_transit"),
            func.coalesce(balance.unit_cost, 0).label("held_cost"),
        )
        .join(item, item.id == line.item_id)
        .outerjoin(Category, Category.id == item.category_id)
        .outerjoin(
            balance,
            and_(balance.item_id == line.item_id, balance.location_id == count.location_id),
        )
        .where(line.count_id == count.id)
        .order_by(item.sku)
        .execution_options(populate_existing=True)
    ):
        ln: StockCountLine = r.StockCountLine
        e = results.get(ln.id)
        cost = r.held_cost if r.on_hand > ZERO or r.held_cost > ZERO else r.item_cost
        value: Decimal | None = None
        warnings = []
        if ln.counted_qty is None:
            value = quantize_cost(r.on_hand * cost)  # what stays as it is
        elif ln.difference_qty is not None and not ln.left_out:
            if ln.item_id in booked:
                cost, value = booked[ln.item_id]
            else:
                value = quantize_cost(ln.difference_qty * cost)
            if ln.difference_qty != ZERO and cost == ZERO:
                warnings.append("Its cost price is 0, so no value is booked")
            if ln.item_id in swapped:
                warnings.append(swapped[ln.item_id])
        result = ln.batch_result or {"batches": [], "moves": []}
        out.append(
            ReviewLineOut(
                item_id=ln.item_id,
                sku=r.sku,
                name=r.name,
                name_bn=r.name_bn,
                category_name=r.category_name,
                unit_of_measure=r.unit_of_measure,
                is_found=ln.is_found,
                left_out=ln.left_out,
                left_out_reason=ln.left_out_reason,
                counted=ln.counted_qty,
                expected=ln.expected_qty,
                difference=ln.difference_qty,
                moved_after=e.moved_after if e else ZERO,
                moved_after_count=e.moved_after_count if e else 0,
                movements=[],
                in_transit=Decimal(r.in_transit),
                unit_cost=cost,
                cost_value=value,
                batches=[ReviewBatchOut.model_validate(b) for b in result["batches"]],
                moves=[
                    ReviewMoveOut(
                        from_batch_no=result["batches"][m["from"]]["batch_no"],
                        to_batch_no=result["batches"][m["to"]]["batch_no"],
                        quantity=Decimal(m["quantity"]),
                        later=m["later"],
                    )
                    for m in result["moves"]
                ],
                counted_by=counters.get(ln.id, []),
                counted_at=ln.counted_at,
                voided_count=voided.get(ln.id, 0),
                voided=[],
                problems=[p.message for p in e.problems] if e and not ended else [],
                warnings=warnings,
            )
        )
    out.sort(key=_review_order)
    return out


def later_dates(result: dict[str, Any] | None) -> bool:
    """``gives_later_dates`` for a batch result."""
    return result is not None and gives_later_dates(
        (
            date.fromisoformat(b["expiry_date"]) if b["expiry_date"] else None,
            Decimal(b["difference"]),
        )
        for b in result["batches"]
    )


def needs_batch_correct(rows: Iterable[ReviewLineOut]) -> bool:
    return any(
        gives_later_dates((b.expiry_date, b.difference) for b in r.batches)
        for r in rows
        if not r.left_out
    )


def _possible_swaps(db: Session, count: StockCount) -> dict[uuid.UUID, str]:
    """Items that gain goods of a dated batch here after earlier-dated goods were written off in
    the branch, or lose dated goods after later-dated ones were found: perhaps the same goods
    with another label. Only a hint for the approver."""
    gained: dict[uuid.UUID, tuple[date, str]] = {}  # the latest date
    lost: dict[uuid.UUID, tuple[date, str]] = {}  # the earliest date
    for ln in db.scalars(
        select(StockCountLine).where(
            StockCountLine.count_id == count.id,
            StockCountLine.batch_result.is_not(None),
            ~StockCountLine.left_out,
        )
    ):
        dated = [
            (date.fromisoformat(b["expiry_date"]), str(b["batch_no"]), Decimal(b["difference"]))
            for b in (ln.batch_result or {"batches": []})["batches"]
            if b["expiry_date"]
        ]
        if more := [(d, n) for d, n, q in dated if q > ZERO]:
            gained[ln.item_id] = max(more)
        if less := [(d, n) for d, n, q in dated if q < ZERO]:
            lost[ln.item_id] = min(less)
    if not gained and not lost:
        return {}
    ended = count.approved_at or count.cancelled_at or datetime.now(UTC)
    ledger, moved, undoing = StockBatchEntry, StockMovement, aliased(StockMovement)
    own = f"Stock take {count.number}"
    by_count = select(literal("Stock take ") + StockCount.number).where(
        StockCount.branch_id == count.branch_id,
        StockCount.status == StockCountStatus.POSTED.value,
        StockCount.id != count.id,
    )
    by_hand = [
        moved.movement_type.in_(ADJUSTMENT_TYPES),
        ~exists().where(undoing.reversed_movement_id == moved.id),
    ]
    if count.stock_adjustment_id is not None:
        by_hand.append(
            moved.reference_id.is_distinct_from(
                select(StockAdjustment.reference_code)
                .where(StockAdjustment.id == count.stock_adjustment_id)
                .scalar_subquery()
            )
        )
    rows = db.execute(
        select(
            ledger.item_id,
            ItemBatch.expiry_date,
            ItemBatch.batch_no,
            (ledger.quantity_delta < 0).label("is_loss"),
        )
        .join(ItemBatch, ItemBatch.id == ledger.batch_id)
        .outerjoin(moved, moved.id == ledger.stock_movement_id)
        .where(
            or_(
                and_(ledger.item_id.in_(gained), ledger.quantity_delta < 0),
                and_(ledger.item_id.in_(lost), ledger.quantity_delta > 0),
            ),
            ledger.branch_id == count.branch_id,
            ledger.created_at > ended - timedelta(days=SWAP_DAYS),
            ledger.created_at <= ended,
            ItemBatch.expiry_date.is_not(None),
            or_(
                and_(*by_hand),
                and_(
                    ledger.entry_type == BatchEntryType.MOVE.value,
                    ledger.reason != own,
                    ledger.reason.in_(by_count),
                ),
            ),
        )
        .order_by(ItemBatch.expiry_date, ItemBatch.batch_no)
    )
    out: dict[uuid.UUID, str] = {}
    for item_id, expiry, batch_no, is_loss in rows:
        if expiry is None or item_id in out:
            continue
        if is_loss and expiry < gained[item_id][0]:
            out[item_id] = (
                f"Batch {gained[item_id][1]} has more than expected, and goods of batch "
                f"{batch_no} with an earlier date were written off or moved in the last "
                f"{SWAP_DAYS} days. Check the dates on the goods"
            )
        elif not is_loss and expiry > lost[item_id][0]:
            out[item_id] = (
                f"Batch {lost[item_id][1]} has less than expected, and goods of batch "
                f"{batch_no} with a later date were added in the last {SWAP_DAYS} days. "
                "Check the dates on the goods"
            )
    return out


def _is_different(row: ReviewLineOut) -> bool:
    return not row.left_out and (bool(row.difference) or bool(row.moves))


def _review_order(row: ReviewLineOut) -> tuple[int, str]:
    """A difference together with later movements may be a document that was typed late: first."""
    if row.problems:
        return 0, row.sku
    if _is_different(row):
        return (1 if row.moved_after_count else 2), row.sku
    return (3 if row.counted is not None else 4), row.sku


def filter_review(rows: list[ReviewLineOut], wanted: ReviewFilter) -> list[ReviewLineOut]:
    rules: dict[str, Callable[[ReviewLineOut], bool]] = {
        "all": lambda _r: True,
        "differences": _is_different,
        "loss": lambda r: not r.left_out and (r.difference or ZERO) < ZERO,
        "gain": lambda r: not r.left_out and (r.difference or ZERO) > ZERO,
        "moved_after": lambda r: r.moved_after_count > 0,
        "not_counted": lambda r: r.counted is None,
        "left_out": lambda r: r.left_out,
        "problems": lambda r: bool(r.problems),
        "voided": lambda r: r.voided_count > 0,
    }
    return [r for r in rows if rules[wanted](r)]


def review_totals(rows: list[ReviewLineOut]) -> ReviewTotalsOut:
    def number(wanted: ReviewFilter) -> int:
        return len(filter_review(rows, wanted))

    losses, gains = filter_review(rows, "loss"), filter_review(rows, "gain")
    loss = -sum((r.cost_value or ZERO for r in losses), ZERO)
    gain = sum((r.cost_value or ZERO for r in gains), ZERO)
    return ReviewTotalsOut(
        differences=number("differences"),
        losses=len(losses),
        gains=len(gains),
        batch_changes=sum(1 for r in rows if r.moves and not r.left_out),
        moved_after=number("moved_after"),
        not_counted=number("not_counted"),
        left_out=number("left_out"),
        problems=number("problems"),
        loss_value=loss,
        gain_value=gain,
        net_value=gain - loss,
        uncounted_value=sum(
            (r.cost_value or ZERO for r in rows if r.counted is None), ZERO
        ),
    )


def add_movements(db: Session, count: StockCount, rows: list[ReviewLineOut]) -> None:
    """The newest movements after the count of each row of a page."""
    wanted = {r.item_id: r for r in rows if r.moved_after_count}
    if not wanted:
        return
    line, moved = StockCountLine, StockMovement
    stmt = (
        select(
            moved.item_id,
            moved.created_at,
            moved.movement_type,
            moved.reference_id,
            moved.quantity_delta,
            func.row_number()
            .over(partition_by=moved.item_id, order_by=moved.created_at.desc())
            .label("place"),
        )
        .join(line, and_(line.count_id == count.id, line.item_id == moved.item_id))
        .where(
            moved.item_id.in_(wanted),
            moved.location_id == count.location_id,
            moved.created_at > line.counted_at,
            *_before_the_end(db, count),
        )
    )
    newest = stmt.subquery()
    for r in db.execute(
        select(newest)
        .where(newest.c.place <= MAX_SHOWN_MOVEMENTS)
        .order_by(newest.c.item_id, newest.c.created_at)
    ):
        wanted[r.item_id].movements.append(
            ReviewMovementOut(
                created_at=r.created_at,
                movement_type=r.movement_type,
                reference_id=r.reference_id,
                quantity_delta=r.quantity_delta,
            )
        )


def add_voided(db: Session, count: StockCount, rows: list[ReviewLineOut]) -> None:
    """Entries of each row of a page that no longer count."""
    wanted = {r.item_id: r for r in rows if r.voided_count}
    if not wanted:
        return
    entry, line, voider = StockCountEntry, StockCountLine, aliased(User)
    for item_id, e, batch_no, counted_by, voided_by in db.execute(
        select(line.item_id, entry, ItemBatch.batch_no, User.username, voider.username)
        .join(line, line.id == entry.line_id)
        .join(User, User.id == entry.counted_by)
        .join(voider, voider.id == entry.voided_by)
        .outerjoin(ItemBatch, ItemBatch.id == entry.batch_id)
        .where(
            line.count_id == count.id, line.item_id.in_(wanted), entry.voided_at.is_not(None)
        )
        .order_by(entry.voided_at, entry.id)
    ):
        assert e.voided_at is not None and e.void_reason is not None
        wanted[item_id].voided.append(
            ReviewVoidedOut(
                quantity=e.quantity,
                batch_no=batch_no or e.batch_no,
                counted_by=counted_by,
                counted_at=e.counted_at,
                voided_by=voided_by,
                voided_at=e.voided_at,
                reason=e.void_reason,
            )
        )


def archived_with_stock(db: Session, count: StockCount) -> list[ReviewArchivedOut]:
    return [
        ReviewArchivedOut(item_id=item_id, sku=sku, name=name)
        for item_id, sku, name in db.execute(
            select(InventoryItem.id, InventoryItem.sku, InventoryItem.name)
            .join(InventoryBalance, InventoryBalance.item_id == InventoryItem.id)
            .where(
                InventoryBalance.location_id == count.location_id,
                InventoryBalance.quantity_on_hand != 0,
                InventoryItem.is_archived,
                ~InventoryItem.is_serialized,
            )
            .order_by(InventoryItem.sku)
            .limit(MAX_SHOWN_ARCHIVED)
        )
    ]


CSV_COLUMNS = [
    "sku", "name", "unit", "batch", "expiry_date", "expected", "counted", "difference",
    "moved_after", "unit_cost", "cost_value", "counted_by", "counted_at", "status", "cost_basis",
]


def csv_rows(rows: list[ReviewLineOut], *, booked: bool) -> list[dict[str, Any]]:
    """One row per item; an item with batches is followed by a row for each of them. Quantities
    and values are only added up over the item rows, so batch rows have no value.
    Only the differences of a posted count (``booked``) have a cost that stays."""
    out: list[dict[str, Any]] = []
    for r in rows:
        status = "left out" if r.left_out else "not counted" if r.counted is None else "counted"
        base = {"sku": r.sku, "name": r.name, "unit": r.unit_of_measure}
        out.append(
            {
                **base,
                "expected": _shown(r.expected),
                "counted": _shown(r.counted),
                "difference": _shown(r.difference),
                "moved_after": _shown(r.moved_after),
                "unit_cost": _shown(r.unit_cost),
                "cost_value": _shown(r.cost_value if r.counted is not None else None),
                "cost_basis": (
                    "booked cost" if booked and r.difference and not r.left_out else "today's cost"
                ),
                "counted_by": ", ".join(r.counted_by),
                "counted_at": r.counted_at.isoformat() if r.counted_at else "",
                "status": status,
            }
        )
        out.extend(
            {
                **base,
                "batch": b.batch_no,
                "expiry_date": b.expiry_date.isoformat() if b.expiry_date else "",
                "expected": _shown(b.expected),
                "counted": _shown(b.counted),
                "difference": _shown(b.difference),
                "status": "batch",
            }
            for b in r.batches
        )
    return out


def _shown(value: Decimal | None) -> str:
    return "" if value is None else plain(value)
