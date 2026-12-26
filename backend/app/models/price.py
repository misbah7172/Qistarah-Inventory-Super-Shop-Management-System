"""Price list: tiers (customer price groups) and dated selling prices."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class PriceTier(Base):
    """Customer price group. The four system tiers are seeded by the phase 34 migration."""

    __tablename__ = "price_tiers"
    __table_args__ = (CheckConstraint("code = lower(code) AND code <> ''", name="code"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    name_bn: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )


class ItemPrice(Base):
    """VAT-inclusive selling price of one unit of an item from ``effective_from`` on.

    It lasts until the next row of the same key (item, unit, tier, branch), so prices can never
    overlap. ``price`` NULL ends a price. ``item_unit_id`` NULL = the base unit, ``branch_id``
    NULL = the head-office price. Only ``price_list_service`` writes this table.
    """

    __tablename__ = "item_prices"
    __table_args__ = (
        UniqueConstraint(
            "item_id",
            "item_unit_id",
            "tier_id",
            "branch_id",
            "effective_from",
            name="uq_item_prices_key",
            postgresql_nulls_not_distinct=True,
        ),
        # A price cannot use a unit of another item.
        ForeignKeyConstraint(
            ["item_unit_id", "item_id"],
            ["item_units.id", "item_units.item_id"],
            name="fk_item_prices_unit_of_item",
        ),
        CheckConstraint("price >= 0", name="non_negative_price"),
        CheckConstraint(
            "min_price IS NULL OR (price IS NOT NULL AND min_price >= 0 AND min_price <= price)",
            name="min_price",
        ),
        CheckConstraint(
            "(item_unit_id IS NULL) = (unit_factor IS NULL) "
            "AND (unit_factor IS NULL OR unit_factor > 0)",
            name="unit_factor",
        ),
        Index("ix_item_prices_item_unit_id", "item_unit_id"),
        Index("ix_item_prices_tier_id", "tier_id"),
        Index("ix_item_prices_branch_id", "branch_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False
    )
    item_unit_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # Base units in the pack the price was made for. Read it here, never from the unit: the unit
    # can have another size since.
    unit_factor: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)
    tier_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("price_tiers.id", ondelete="RESTRICT"), nullable=False
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=True
    )
    price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    min_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )


class MinimumPriceSnapshot:
    """Columns of a sales line: the minimum it was checked against, and who approved less."""

    # Per typed unit (per carton for a line in cartons), or per base unit.
    min_price_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    # The line total that was approved; anything lower needs a new approval.
    min_price_approved_total: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 4), nullable=True
    )
    min_price_override_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    min_price_override_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)


APPROVAL_CHECK = (
    "num_nonnulls(min_price_approved_total, min_price_override_by, min_price_override_reason) "
    "IN (0, 3) AND (min_price_override_by IS NULL OR min_price_snapshot IS NOT NULL)"
)
