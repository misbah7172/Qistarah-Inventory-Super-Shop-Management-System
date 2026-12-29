"""Expired quantities for the places that show what can be sold.

Available = on hand - reserved - expired, everywhere it is shown or compared with a reorder level.
Transfers and stock adjustments use on hand - reserved, because they can take expired goods.
"""

import uuid
from collections.abc import Collection
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.domain.branch_scope import BranchScope
from app.domain.pricing import business_today_sql
from app.models.batch import BatchBalance, ItemBatch
from app.models.catalogue import Location


def expired_stmt(
    *group_by: Any,
    scope: BranchScope | None = None,
    location_id: uuid.UUID | None = None,
    item_ids: Collection[uuid.UUID] | None = None,
) -> Select[Any]:
    """``group_by`` columns of ``BatchBalance``, and the expired ``quantity`` per group."""
    stmt: Select[Any] = (
        select(*group_by, func.sum(BatchBalance.quantity).label("quantity"))
        .join(ItemBatch, ItemBatch.id == BatchBalance.batch_id)
        .where(BatchBalance.quantity > 0, ItemBatch.expiry_date < business_today_sql())
        .group_by(*group_by)
    )
    if scope is not None:
        stmt = scope.filter(
            stmt.join(Location, Location.id == BatchBalance.location_id), Location.branch_id
        )
    if location_id is not None:
        stmt = stmt.where(BatchBalance.location_id == location_id)
    if item_ids is not None:
        stmt = stmt.where(BatchBalance.item_id.in_(item_ids))
    return stmt


def expired_per_item(
    db: Session,
    item_ids: Collection[uuid.UUID],
    *,
    scope: BranchScope | None = None,
    location_id: uuid.UUID | None = None,
) -> dict[uuid.UUID, Decimal]:
    """Only items with expired stock are in the answer. Pass the ids of tracked items."""
    if not item_ids:
        return {}
    stmt = expired_stmt(
        BatchBalance.item_id, scope=scope, location_id=location_id, item_ids=item_ids
    )
    return {r.item_id: r.quantity for r in db.execute(stmt)}
