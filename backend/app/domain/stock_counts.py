"""Pure rules of a stock take: what the system should have had, and what to correct.

The expected quantity belongs to the moment an item was counted, not to the start of the count:
sales before that moment are in it, sales after it are not. The difference is later applied as a
delta, so nothing that was sold in between is corrected twice.
"""

from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from app.domain.batches import ZERO

# Far more than a shop holds: every difference then fits its column, also below zero.
MAX_COUNTED = Decimal(100_000_000)


def counting_period(periods: Iterable[tuple[datetime, datetime]]) -> tuple[datetime, datetime]:
    """Earliest start and latest end of the entries of one item."""
    starts, ends = zip(*periods, strict=True)
    return min(starts), max(ends)


def moved_while_counted(
    started_at: datetime, counted_at: datetime, movements: Iterable[datetime]
) -> bool:
    """A movement in the period leaves open which part of the count already knew about it. The
    start itself is before the first piece was counted; the end is after the last one."""
    return any(started_at < moved_at <= counted_at for moved_at in movements)


def expected_quantity(
    on_hand: Decimal, movements: Iterable[tuple[datetime, Decimal]], counted_at: datetime
) -> Decimal:
    """Stock in the system when the item was counted: now, without what moved since."""
    return on_hand - sum((q for moved_at, q in movements if moved_at > counted_at), ZERO)


@dataclass(frozen=True)
class BatchDifference:
    """Counted less expected quantity of one batch. ``key`` names the batch for the caller."""

    key: Hashable
    difference: Decimal
    expiry_date: date | None
    is_placeholder: bool = False


@dataclass(frozen=True)
class BatchMove:
    """Goods that were counted in another batch than the one the system took them for."""

    source: Hashable
    target: Hashable
    quantity: Decimal
    later: bool  # the goods stay on sale for longer: the owner has to agree


@dataclass(frozen=True)
class Allocation:
    # What the stock itself gains (all above zero) or loses (all below zero), per batch.
    changes: list[tuple[Hashable, Decimal]]
    moves: list[BatchMove]


def allocate(differences: Sequence[BatchDifference]) -> Allocation:
    """Cover missing goods of one batch with extra goods of another; only the net is a loss or a
    gain.

    The missing goods with the latest expiry date cover the extra goods with the earliest one, and
    both are paired in date order. So a pairing without a later date is found whenever there is
    one. No date counts as the latest.
    """

    def order(d: BatchDifference) -> tuple[date, bool, str]:
        return d.expiry_date or date.max, d.is_placeholder, str(d.key)

    ordered = sorted((d for d in differences if d.difference != ZERO), key=order)
    missing = [(d, -d.difference) for d in ordered if d.difference < ZERO]
    extra = [(d, d.difference) for d in ordered if d.difference > ZERO]
    total_missing = sum((q for _d, q in missing), ZERO)
    total_extra = sum((q for _d, q in extra), ZERO)
    moved = min(total_missing, total_extra)

    # The first units of the missing goods, and the last ones of the extra goods, stay.
    changes: list[tuple[Hashable, Decimal]] = []
    sources: list[tuple[BatchDifference, Decimal]] = []
    lost = total_missing - moved
    for d, quantity in missing:
        here = min(lost, quantity)
        lost -= here
        if here > ZERO:
            changes.append((d.key, -here))
        if quantity > here:
            sources.append((d, quantity - here))
    targets: list[tuple[BatchDifference, Decimal]] = []
    left = moved
    for d, quantity in extra:
        here = min(left, quantity)
        left -= here
        if here > ZERO:
            targets.append((d, here))
        if quantity > here:
            changes.append((d.key, quantity - here))

    moves: list[BatchMove] = []
    while sources and targets:
        (source, have), (target, need) = sources[0], targets[0]
        quantity = min(have, need)
        moves.append(BatchMove(source.key, target.key, quantity, _is_later(source, target)))
        sources[:1] = [(source, have - quantity)] if have > quantity else []
        targets[:1] = [(target, need - quantity)] if need > quantity else []
    return Allocation(changes, moves)


def gives_later_dates(differences: Iterable[tuple[date | None, Decimal]]) -> bool:
    """Did dated goods go missing while goods with a later date, or without one, were found?

    ``differences``: expiry date and difference per batch. Then goods may have got a later date,
    also when ``allocate`` finds a harmless pairing, because nobody knows which goods they are.
    """
    known = list(differences)
    lost = [expiry for expiry, quantity in known if quantity < ZERO and expiry is not None]
    return bool(lost) and any(
        quantity > ZERO and (expiry is None or expiry > min(lost)) for expiry, quantity in known
    )


def _is_later(source: BatchDifference, target: BatchDifference) -> bool:
    """Older stock without a date is given one by the move, which is what it is for."""
    return source.expiry_date is not None and (
        target.expiry_date is None or target.expiry_date > source.expiry_date
    )
