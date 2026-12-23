"""Atomic monotonic sequence number generator for serials, batches, and shipments."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.manufacturing import SerialSequence


def next_sequence_codes(
    db: Session, *, prefix: str, count: int = 1, width: int = 6
) -> list[str]:
    """Reserve `count` monotonic codes for `prefix` inside the active DB transaction."""
    clean_prefix = prefix.strip().upper().rstrip("-")
    db.execute(
        pg_insert(SerialSequence)
        .values(prefix=clean_prefix, last_number=0)
        .on_conflict_do_nothing(index_elements=["prefix"])
    )
    seq = db.scalar(
        select(SerialSequence)
        .where(SerialSequence.prefix == clean_prefix)
        .with_for_update()
    )
    if seq is None:
        raise RuntimeError(f"Unable to lock sequence for prefix {clean_prefix}")

    start = seq.last_number + 1
    seq.last_number = seq.last_number + count
    return [f"{clean_prefix}-{num:0{width}d}" for num in range(start, start + count)]
