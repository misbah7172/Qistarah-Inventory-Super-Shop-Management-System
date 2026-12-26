"""Atomic monotonic sequence number generator for serials, batches, and shipments."""

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.manufacturing import SerialSequence


def next_sequence_numbers(db: Session, *, prefix: str, count: int = 1) -> range:
    """Reserve `count` numbers of the counter `prefix` inside the active DB transaction.

    One statement that locks the row until commit, so no older value of it can be used.
    """
    last = db.scalar(
        pg_insert(SerialSequence)
        .values(prefix=prefix, last_number=count)
        .on_conflict_do_update(
            index_elements=["prefix"],
            set_={"last_number": SerialSequence.last_number + count},
        )
        .returning(SerialSequence.last_number)
    )
    if last is None:
        raise RuntimeError(f"Unable to lock sequence for prefix {prefix}")
    return range(last - count + 1, last + 1)


def next_sequence_codes(
    db: Session, *, prefix: str, count: int = 1, width: int = 6
) -> list[str]:
    """Reserve `count` monotonic codes for `prefix` inside the active DB transaction."""
    clean_prefix = prefix.strip().upper().rstrip("-")
    numbers = next_sequence_numbers(db, prefix=clean_prefix, count=count)
    return [f"{clean_prefix}-{num:0{width}d}" for num in numbers]
