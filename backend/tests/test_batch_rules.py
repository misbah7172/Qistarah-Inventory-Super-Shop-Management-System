"""Pure rules of batches: order, expiry on the Dhaka date, and splitting of packs."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

import app.domain.pricing as pricing
from app.domain.batches import (
    BatchStock,
    Part,
    batch_key,
    batch_status,
    clean_batch_no,
    expiry_batch_no,
    is_expired,
    remaining,
    split_to_base,
    take,
)

D = Decimal
TODAY = date(2026, 12, 27)
START = datetime(2026, 1, 1, tzinfo=UTC)


def batch(name: str, quantity: str, expiry: date | None = None, day: int = 0,
          placeholder: bool = False) -> BatchStock:
    return BatchStock(
        uuid.uuid5(uuid.NAMESPACE_OID, name), name, expiry, START + timedelta(days=day),
        D(quantity), placeholder,
    )


# The table of the plan (section 4).
OLD = batch("OLD", "2", day=9, placeholder=True)
A = batch("A", "4", date(2026, 12, 26))
B = batch("B", "5", date(2027, 1, 10), 3)
C = batch("C", "10", date(2027, 3, 31), 1)
DD = batch("D", "6", date(2027, 3, 31), 2)


def names(parts: list[Part]) -> list[tuple[str, Decimal]]:
    by_id = {b.batch_id: b.batch_no for b in (OLD, A, B, C, DD)}
    return [(by_id[p.batch_id], p.quantity) for p in parts]


def test_order_and_what_is_missing() -> None:
    usable = [DD, C, B, OLD]
    parts, missing = take(usable, D(12))
    assert names(parts) == [("OLD", D(2)), ("B", D(5)), ("C", D(5))] and missing == 0
    parts, missing = take(usable, D(24))
    assert names(parts)[-1] == ("D", D(6)) and missing == 1
    # Older stock first, also before another batch without a date that was made earlier.
    undated = batch("X", "1", day=0)
    assert take([undated, OLD], D(1))[0] == [Part(OLD.batch_id, D(1))]


def test_the_printed_date_is_the_last_selling_day(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not is_expired(TODAY, TODAY) and is_expired(date(2026, 12, 26), TODAY)
    assert not is_expired(None, TODAY)
    assert [
        batch_status(d, TODAY, 30).value
        for d in (None, A.expiry_date, TODAY, date(2027, 1, 26), date(2027, 1, 27))
    ] == ["no_date", "expired", "soon", "soon", "ok"]
    assert batch_status(date(2026, 12, 28), TODAY, 0).value == "ok"

    class Clock(datetime):
        now_utc = datetime(2026, 12, 26, 17, 59, tzinfo=UTC)

        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return cls.now_utc.astimezone(tz)

    monkeypatch.setattr(pricing, "datetime", Clock)
    assert pricing.business_today() == date(2026, 12, 26)  # 23:59 in Dhaka
    Clock.now_utc = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
    assert pricing.business_today() == date(2026, 12, 27)  # midnight in Dhaka


def split(typed: list[str], total: str, base: str, factor: str, whole: bool = True) -> list[Any]:
    return split_to_base(
        [D(t) for t in typed], typed_total=D(total), base_total=D(base), factor=D(factor),
        whole=whole,
    )


def test_split_of_packs() -> None:
    assert split(["3", "2"], "5", "60", "12") == [36, 24]
    # The last batch takes the rest of the rounding.
    assert split(["0.3333", "0.6667"], "1", "0.4536", "0.4536", False) == [
        D("0.1512"), D("0.3024")
    ]
    for typed, total, base, factor, whole, message in (
        (["3", "1"], "5", "60", "12", True, "add up to 4, the line is 5"),
        (["0.5", "0.5"], "1", "1", "1", True, "whole number"),
        (["0.0001", "0.9999"], "1", "0.001", "0.001", False, "too small"),
    ):
        with pytest.raises(ValueError, match=message):
            split(typed, total, base, factor, whole)


def test_numbers() -> None:
    assert clean_batch_no("  lot  7a ") == "lot 7a" and batch_key("lot 7a") == "LOT 7A"
    assert expiry_batch_no(date(2027, 3, 31)) == "EXP-2027-03-31"
    for bad in ("", "  ", "a\x00b", "\ud800", "x" * 65, "ß" * 33):
        with pytest.raises(ValueError):
            clean_batch_no(bad)


def test_remaining_of_a_line() -> None:
    sold = [Part(OLD.batch_id, D(2)), Part(B.batch_id, D(5)), Part(C.batch_id, D(5))]
    back = [Part(OLD.batch_id, D(2)), Part(B.batch_id, D(1)), Part(A.batch_id, D(1))]
    assert remaining(sold, back) == {B.batch_id: D(4), C.batch_id: D(5)}
