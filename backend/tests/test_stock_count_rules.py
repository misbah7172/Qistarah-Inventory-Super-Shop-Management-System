"""The rules of a stock take without a database: expected quantity, period, batch allocation."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import permutations

import pytest

from app.domain.stock_counts import (
    BatchDifference,
    allocate,
    counting_period,
    expected_quantity,
    gives_later_dates,
    moved_while_counted,
)

D = Decimal
JAN, JUN, DEC = date(2027, 1, 31), date(2027, 6, 30), date(2027, 12, 31)


def at(clock: str) -> datetime:
    hour, minute = clock.split(":")
    return datetime(2026, 12, 29, int(hour), int(minute), tzinfo=UTC)


@pytest.mark.parametrize(
    ("counted", "moves", "clock", "expected", "difference"),
    [
        # 20 in stock; 2 sold before the count and 3 after it.
        ("18", [("10:05", "-2"), ("11:00", "-3")], "10:30", "18", "0"),
        ("17", [("10:05", "-2"), ("11:00", "-3")], "10:30", "18", "-1"),
        # Without the early sale, typed long after the later one.
        ("20", [("11:00", "-3")], "10:30", "20", "0"),
        ("5", [("09:00", "-22")], "10:30", "-2", "7"),
    ],
)
def test_expected_quantity(
    counted: str, moves: list[tuple[str, str]], clock: str, expected: str, difference: str
) -> None:
    movements = [(at(t), D(q)) for t, q in moves]
    on_hand = 20 + sum(q for _t, q in movements)
    result = expected_quantity(on_hand, movements, at(clock))
    assert result == D(expected) and D(counted) - result == D(difference)
    # Applied as a delta: what is left is what was counted and moved since.
    since = sum((q for t, q in movements if t > at(clock)), D(0))
    assert on_hand + D(difference) == D(counted) + since


def test_period_of_two_people_and_its_edges() -> None:
    start, end = counting_period([(at("10:08"), at("10:10")), (at("09:58"), at("10:00"))])
    assert (start, end) == (at("09:58"), at("10:10"))
    assert not moved_while_counted(start, end, [])
    assert moved_while_counted(start, end, [at("10:05")])
    assert not moved_while_counted(start, end, [at("09:58"), at("09:30"), at("10:11")])
    assert moved_while_counted(start, end, [at("10:10")])


def _allocate(
    *rows: tuple[str, str, date | None],
) -> tuple[dict[object, D], list[tuple[object, ...]]]:
    result = allocate(
        [BatchDifference(k, D(q), expiry, is_placeholder=k == "OLD") for k, q, expiry in rows]
    )
    return dict(result.changes), [(m.source, m.target, m.quantity, m.later) for m in result.moves]


def test_allocation_examples_of_the_plan() -> None:
    assert _allocate(("A", "1", JAN), ("B", "-1", JUN)) == ({}, [("B", "A", 1, False)])
    assert _allocate(("A", "2", JAN), ("B", "-3", JUN)) == ({"B": -1}, [("B", "A", 2, False)])
    assert _allocate(("A", "-2", JAN), ("B", "1", JUN)) == ({"A": -1}, [("A", "B", 1, True)])
    assert _allocate() == ({}, [])
    assert _allocate(("A", "0", JAN)) == ({}, [])


def test_allocation_with_older_stock_and_no_date() -> None:
    # Older stock gets its real batch: never a later date, and it is used before dated goods.
    assert _allocate(("OLD", "-3", None), ("A", "-1", JAN), ("B", "3", JUN)) == (
        {"A": -1}, [("OLD", "B", 3, False)]
    )
    # A real batch without a date takes dated goods only with the owner.
    assert _allocate(("A", "-1", JAN), ("X", "1", None)) == ({}, [("A", "X", 1, True)])
    assert _allocate(("X", "-1", None), ("A", "1", JAN)) == ({}, [("X", "A", 1, False)])


def test_surplus_keeps_the_latest_goods() -> None:
    changes, moves = _allocate(("A", "2", JAN), ("B", "-1", JUN), ("C", "4", DEC))
    assert changes == {"A": 1, "C": 4} and moves == [("B", "A", 1, False)]


def _pairings(sources: Sequence[date], targets: Sequence[date]) -> bool:
    """Is there any way to cover the smaller side without a later date?"""
    size = min(len(sources), len(targets))
    return any(
        all(target <= source for source, target in zip(chosen, order, strict=True))
        for chosen in permutations(sources, size)
        for order in permutations(targets, size)
    )


def test_finds_a_pairing_without_a_later_date_whenever_there_is_one() -> None:
    dates = [date(2027, m, 1) for m in range(1, 7)]
    for picked in permutations(dates, 5):
        for cut in range(1, 5):
            sources, targets = picked[:cut], picked[cut:]
            result = allocate(
                [BatchDifference(f"s{d}", D(-1), d) for d in sources]
                + [BatchDifference(f"t{d}", D(1), d) for d in targets]
            )
            assert any(m.later for m in result.moves) != _pairings(sources, targets)
            net = sum((q for _k, q in result.changes), D(0))
            assert net == len(targets) - len(sources)
            assert len({q > 0 for _k, q in result.changes}) <= 1


@pytest.mark.parametrize(
    ("rows", "later"),
    [
        ([(JAN, -2), (JUN, 2)], True),
        ([(JAN, 2), (JUN, -2)], False),
        ([(JAN, -2), (None, 2)], True),
        ([(None, -2), (JUN, 2)], False),  # older stock gets its real date
        ([(JAN, -2), (DEC, -2), (JUN, 2)], True),  # hidden behind the pairing DEC -> JUN
        ([(JAN, -2), (JUN, 0)], False),
        ([(JAN, -2)], False),
        ([(JUN, 2)], False),
        ([(JAN, -1), (JAN, 1)], False),
    ],
)
def test_later_dates(rows: list[tuple[date | None, int]], later: bool) -> None:
    assert gives_later_dates((expiry, D(q)) for expiry, q in rows) is later
