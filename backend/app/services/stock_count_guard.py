"""Corrections wait while an item is being counted.

A difference is worked out from the stock at the moment of the count. A stock correction in
between would put the same difference right twice. Normal documents (sales, receipts, transfers)
are not stopped: the count takes them into account.
"""

import uuid
from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.domain.enums import StockCountStatus
from app.models.catalogue import InventoryItem
from app.models.stock_count import StockCount, StockCountLine

OPEN_COUNT = (StockCountStatus.COUNTING.value, StockCountStatus.SUBMITTED.value)


def assert_not_being_counted(
    db: Session, item_ids: Collection[uuid.UUID], location_id: uuid.UUID | None = None
) -> None:
    """409 when an item has a valid entry in an open count at the location (None: anywhere).

    Call it after the balances are locked: saving an entry takes the same lock, so a count is
    either seen here or sees the correction.
    """
    stmt = (
        select(InventoryItem.sku, StockCount.number)
        .select_from(StockCountLine)
        .join(StockCount, StockCount.id == StockCountLine.count_id)
        .join(InventoryItem, InventoryItem.id == StockCountLine.item_id)
        .where(
            StockCount.status.in_(OPEN_COUNT),
            StockCountLine.item_id.in_(set(item_ids)),
            StockCountLine.counted_qty.is_not(None),
            ~StockCountLine.left_out,
        )
        .order_by(InventoryItem.sku)
        .limit(1)
    )
    if location_id is not None:
        stmt = stmt.where(StockCount.location_id == location_id)
    found = db.execute(stmt).first()
    if found is not None:
        raise ConflictError(
            f"'{found.sku}' is being counted in {found.number}. Finish or cancel that stock take "
            "first",
            code="being_counted",
        )


def open_count_at(db: Session, *, location_id: uuid.UUID) -> str | None:
    """Number of the open count at a location."""
    return db.scalar(
        select(StockCount.number).where(
            StockCount.location_id == location_id, StockCount.status.in_(OPEN_COUNT)
        )
    )


def open_count_in_branch(db: Session, branch_id: uuid.UUID) -> str | None:
    return db.scalar(
        select(StockCount.number)
        .where(StockCount.branch_id == branch_id, StockCount.status.in_(OPEN_COUNT))
        .limit(1)
    )


def open_count_of_item(db: Session, item_id: uuid.UUID) -> str | None:
    """Number of an open count that lists the item, counted or not."""
    return db.scalar(
        select(StockCount.number)
        .join(StockCountLine, StockCountLine.count_id == StockCount.id)
        .where(StockCountLine.item_id == item_id, StockCount.status.in_(OPEN_COUNT))
        .limit(1)
    )
