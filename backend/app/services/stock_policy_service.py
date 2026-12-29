"""May sales take stock below zero? The company setting and the policy of one item.

Both are changed only here, with a reason and an audit row. ``inventory_service.negative_allowed``
reads them for every sale after locking the stock balance, so a change counts from the next sale.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationDomainError
from app.domain.enums import NegativeStockPolicy
from app.models.catalogue import InventoryItem
from app.models.settings import SystemSetting
from app.services.audit_service import record_audit
from app.services.inventory_service import may_go_negative
from app.services.settings_service import get_system_settings


def set_company_negative_stock(
    db: Session, *, allow: bool, reason: str, actor_id: uuid.UUID
) -> SystemSetting:
    get_system_settings(db)  # creates the row when it is missing
    settings = db.scalars(
        select(SystemSetting)
        .where(SystemSetting.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if settings.allow_negative_stock != allow:
        settings.allow_negative_stock = allow
        record_audit(
            db,
            actor_id=actor_id,
            action="settings.negative_stock",
            entity_type="system_settings",
            entity_id="1",
            details={"from": not allow, "to": allow, "reason": reason},
        )
    db.commit()
    return settings


def set_item_negative_stock(
    db: Session,
    item_id: uuid.UUID,
    *,
    policy: NegativeStockPolicy,
    reason: str,
    actor_id: uuid.UUID,
) -> None:
    db.flush()
    item = db.scalar(
        select(InventoryItem)
        .where(InventoryItem.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise NotFoundError("Inventory item not found")
    if policy is NegativeStockPolicy.ALLOW and not may_go_negative(item):
        raise ValidationDomainError(
            f"'{item.sku}' cannot go below zero: only goods without serial numbers can, "
            "and not when they track batches or expiry dates"
        )
    if item.negative_stock_policy != policy.value:
        before = item.negative_stock_policy
        item.negative_stock_policy = policy.value
        record_audit(
            db,
            actor_id=actor_id,
            action="item.negative_stock_policy",
            entity_type="inventory_item",
            entity_id=str(item.id),
            details={"sku": item.sku, "from": before, "to": policy.value, "reason": reason},
        )
    db.commit()
