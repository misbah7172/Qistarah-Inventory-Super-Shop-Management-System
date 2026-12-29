"""Pure rules for batches: numbers, expiry, the order in which they leave, and splitting."""

import unicodedata
import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from app.domain.enums import BatchStatus
from app.domain.text import clean_name

ZERO = Decimal("0")
STEP = Decimal("0.0001")
MAX_BATCH_NO = 64
PLACEHOLDER_NO = "No batch (older stock)"


@dataclass(frozen=True)
class Part:
    """Quantity of one batch in base units (always positive)."""

    batch_id: uuid.UUID
    quantity: Decimal


@dataclass(frozen=True)
class BatchStock:
    """A batch with the quantity that may still be taken from it."""

    batch_id: uuid.UUID
    batch_no: str
    expiry_date: date | None
    created_at: datetime
    quantity: Decimal
    is_placeholder: bool = False


def clean_batch_no(value: str) -> str:
    """Display form of a typed number; ``ValueError`` when blank, too long or unprintable."""
    number = clean_name(value, max_length=MAX_BATCH_NO)
    if any(unicodedata.category(ch) == "Cs" for ch in number):  # half of a character
        raise ValueError("Not a valid text")
    if len(batch_key(number)) > MAX_BATCH_NO:  # upper case can be longer: "ß" becomes "SS"
        raise ValueError(f"Cannot be longer than {MAX_BATCH_NO} characters")
    return number


def batch_key(number: str) -> str:
    return number.strip().upper()


def expiry_batch_no(expiry_date: date) -> str:
    """Number of a batch that is only known by its expiry date."""
    return f"EXP-{expiry_date.isoformat()}"


def is_expired(expiry_date: date | None, today: date) -> bool:
    """The printed date is the last selling day."""
    return expiry_date is not None and expiry_date < today


def batch_status(expiry_date: date | None, today: date, warn_days: int) -> BatchStatus:
    if expiry_date is None:
        return BatchStatus.NO_DATE
    days = (expiry_date - today).days
    if days < 0:
        return BatchStatus.EXPIRED
    return BatchStatus.SOON if days <= warn_days else BatchStatus.OK


def in_order(batches: Iterable[BatchStock]) -> list[BatchStock]:
    """Older stock without a date first, then the earliest expiry, then the first created."""
    return sorted(
        batches,
        key=lambda b: (
            not b.is_placeholder, b.expiry_date or date.min, b.created_at, str(b.batch_id)
        ),
    )


def take(batches: Iterable[BatchStock], quantity: Decimal) -> tuple[list[Part], Decimal]:
    """Parts that make up ``quantity`` in order, and what is missing."""
    parts: list[Part] = []
    for batch in in_order(batches):
        if quantity <= ZERO:
            break
        part = min(batch.quantity, quantity)
        if part > ZERO:
            parts.append(Part(batch.batch_id, part))
            quantity -= part
    return parts, quantity


def split_to_base(
    typed: Sequence[Decimal],
    *,
    typed_total: Decimal,
    base_total: Decimal,
    factor: Decimal,
    whole: bool,
) -> list[Decimal]:
    """Quantities typed per batch in the unit of the line, in base units.

    The last batch takes the rest of the rounding, so the parts are exactly the line.
    ``ValueError`` when they do not add up or a part is not possible.
    """
    if sum(typed, ZERO) != typed_total:
        raise ValueError(
            f"the batches add up to {plain(sum(typed, ZERO))}, the line is {plain(typed_total)}"
        )
    parts = [(q * factor).quantize(STEP, rounding=ROUND_HALF_UP) for q in typed[:-1]]
    parts.append(base_total - sum(parts, ZERO))
    if any(p <= ZERO for p in parts):
        raise ValueError("the quantity of a batch is too small")
    if whole and any(p != p.to_integral_value() for p in parts):
        raise ValueError("every batch needs a whole number")
    return parts


def remaining(given: Iterable[Part], used: Iterable[Part]) -> dict[uuid.UUID, Decimal]:
    """What is left of ``given`` per batch (never below zero)."""
    left: dict[uuid.UUID, Decimal] = {}
    for part in given:
        left[part.batch_id] = left.get(part.batch_id, ZERO) + part.quantity
    for part in used:
        if part.batch_id in left:
            left[part.batch_id] = max(ZERO, left[part.batch_id] - part.quantity)
    return {batch_id: quantity for batch_id, quantity in left.items() if quantity > ZERO}


def total(parts: Collection[Part]) -> Decimal:
    return sum((p.quantity for p in parts), ZERO)


def plain(value: Decimal) -> str:
    return format(value.normalize(), "f")
