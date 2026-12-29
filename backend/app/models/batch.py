"""Batches (lots) of goods with an optional expiry date, below the stock balances.

``inventory_balances`` stays the one row per item and location with the cost and the lock. For an
item that tracks batches or expiry dates the rows here say which batches that quantity is made of.
Only ``batch_service`` writes them, while the balance row is locked.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.catalogue import utcnow


class ItemBatch(Base):
    """One batch of an item, the same in every branch.

    ``batch_key`` (upper case) finds a batch by its number. The placeholder holds stock from
    before the item was tracked; its key is empty, so no typed number can find it.
    """

    __tablename__ = "item_batches"
    __table_args__ = (
        UniqueConstraint("item_id", "batch_key", name="uq_item_batches_item_key"),
        # Target of the foreign keys below: a batch cannot be used for another item.
        UniqueConstraint("id", "item_id", name="uq_item_batches_id_item"),
        Index(
            "uq_item_batches_placeholder",
            "item_id",
            unique=True,
            postgresql_where=text("is_placeholder"),
        ),
        Index(
            "ix_item_batches_expiry_date",
            "expiry_date",
            postgresql_where=text("expiry_date IS NOT NULL"),
        ),
        CheckConstraint("expiry_date >= mfg_date", name="expiry_after_mfg"),
        CheckConstraint("(batch_key = '') = is_placeholder", name="placeholder_key"),
        CheckConstraint(
            "NOT is_placeholder OR (expiry_date IS NULL AND mfg_date IS NULL)",
            name="placeholder_has_no_dates",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    batch_no: Mapped[str] = mapped_column(String(64), nullable=False)
    batch_key: Mapped[str] = mapped_column(String(64), nullable=False)
    mfg_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # The last day the goods may be sold.
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_placeholder: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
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


class BatchBalance(Base):
    """Quantity of one batch at one location (the sum of its entries)."""

    __tablename__ = "batch_balances"
    __table_args__ = (
        PrimaryKeyConstraint("batch_id", "location_id"),
        ForeignKeyConstraint(
            ["batch_id", "item_id"],
            ["item_batches.id", "item_batches.item_id"],
            name="fk_batch_balances_batch_item",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["item_id", "location_id"],
            ["inventory_balances.item_id", "inventory_balances.location_id"],
            name="fk_batch_balances_balance",
            ondelete="RESTRICT",
        ),
        CheckConstraint("quantity >= 0", name="non_negative_quantity"),
        Index(
            "ix_batch_balances_item_location",
            "item_id",
            "location_id",
            postgresql_where=text("quantity > 0"),
        ),
    )

    batch_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    location_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StockBatchEntry(Base):
    """Append-only ledger of the batch quantities.

    ``movement``: the part of a stock movement that a batch takes. ``tracking_on`` /
    ``tracking_off``: opening and closing entries of the tracking switch. ``move``: quantity
    corrected from one batch to another (two rows with one ``group_id``).
    """

    __tablename__ = "stock_batch_entries"
    __table_args__ = (
        UniqueConstraint(
            "stock_movement_id", "batch_id", name="uq_stock_batch_entries_movement_batch"
        ),
        ForeignKeyConstraint(
            ["batch_id", "item_id"],
            ["item_batches.id", "item_batches.item_id"],
            name="fk_stock_batch_entries_batch_item",
            ondelete="RESTRICT",
        ),
        CheckConstraint("quantity_delta <> 0", name="non_zero_quantity"),
        CheckConstraint(
            "entry_type IN ('movement', 'tracking_on', 'tracking_off', 'move')",
            name="entry_type_values",
        ),
        CheckConstraint(
            "(entry_type = 'movement') = (stock_movement_id IS NOT NULL)",
            name="movement_reference",
        ),
        CheckConstraint("(entry_type = 'move') = (group_id IS NOT NULL)", name="move_group"),
        Index("ix_stock_batch_entries_batch_created", "batch_id", "created_at"),
        Index("ix_stock_batch_entries_item_location", "item_id", "location_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    quantity_delta: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(16), nullable=False)
    stock_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("stock_movements.id", ondelete="RESTRICT"), nullable=True
    )
    group_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    performed_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
