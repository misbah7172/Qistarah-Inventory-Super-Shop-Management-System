"""Stock take: a count of one location, its items, and what was entered per item.

A posted count has at most one stock adjustment, which holds the cost and value of the
differences; the count itself stores quantities only.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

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
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.catalogue import InventoryItem, Location, utcnow
from app.models.unit_entry import EnteredQuantity, entry_checks


def _user(nullable: bool = True) -> Any:
    return mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=nullable
    )


def _moment() -> Any:
    return mapped_column(DateTime(timezone=True), nullable=True)


class StockCount(Base):
    """counting -> submitted -> posted, or cancelled. Only one open count per location."""

    __tablename__ = "stock_counts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('counting', 'submitted', 'posted', 'cancelled')", name="status_values"
        ),
        CheckConstraint(
            "scope_kind IN ('all', 'categories', 'chosen')", name="scope_kind_values"
        ),
        CheckConstraint(
            "status NOT IN ('submitted', 'posted') OR submitted_by IS NOT NULL",
            name="submitted_has_submitter",
        ),
        CheckConstraint(
            "status <> 'posted' OR approved_by IS NOT NULL", name="posted_has_approver"
        ),
        Index(
            "uq_stock_counts_open_location",
            "location_id",
            unique=True,
            postgresql_where=text("status IN ('counting', 'submitted')"),
        ),
        Index("ix_stock_counts_branch_created", "branch_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    scope_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    category_ids: Mapped[list[str] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    # The system quantity is not shown to anybody before the count is submitted.
    is_blind: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Raised with every submit and every item that is left out: an approval names the one it saw.
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_by: Mapped[uuid.UUID] = _user(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    submitted_by: Mapped[uuid.UUID | None] = _user()
    submitted_at: Mapped[datetime | None] = _moment()
    approved_by: Mapped[uuid.UUID | None] = _user()
    approved_at: Mapped[datetime | None] = _moment()
    cancelled_by: Mapped[uuid.UUID | None] = _user()
    cancelled_at: Mapped[datetime | None] = _moment()
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    decision_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # NULL after posting = there was no net difference.
    stock_adjustment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_adjustments.id", ondelete="RESTRICT"),
        unique=True,
        nullable=True,
    )

    location: Mapped[Location] = relationship()


class StockCountLine(Base):
    """One item of a count. ``counted_qty`` NULL = not counted, which never means zero.

    ``counted_qty``, ``started_at`` and ``counted_at`` are the sum and the period of the valid
    entries. ``expected_qty`` and ``difference_qty`` are filled when the count is submitted.
    """

    __tablename__ = "stock_count_lines"
    __table_args__ = (
        UniqueConstraint("count_id", "item_id", name="uq_stock_count_lines_count_item"),
        # Target of the foreign key of the entries.
        UniqueConstraint("id", "item_id", name="uq_stock_count_lines_id_item"),
        CheckConstraint("counted_qty >= 0", name="non_negative_counted"),
        CheckConstraint(
            "num_nonnulls(counted_qty, started_at, counted_at) IN (0, 3)", name="counted_complete"
        ),
        CheckConstraint("started_at <= counted_at", name="period_in_order"),
        CheckConstraint(
            "num_nonnulls(expected_qty, difference_qty) IN (0, 2)", name="difference_complete"
        ),
        CheckConstraint(
            "difference_qty IS NULL OR (counted_qty IS NOT NULL "
            "AND difference_qty = counted_qty - expected_qty)",
            name="difference_matches",
        ),
        Index("ix_stock_count_lines_item", "item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    count_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("stock_counts.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    # Not in the list at the start, added by somebody who found it.
    is_found: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # The flags of the item at its first entry.
    track_batch: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    track_expiry: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    counted_qty: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    started_at: Mapped[datetime | None] = _moment()
    counted_at: Mapped[datetime | None] = _moment()
    needs_recount: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    left_out: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    left_out_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_qty: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    difference_qty: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    # Expected, counted and difference per batch, and how the differences are booked.
    batch_result: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )

    item: Mapped[InventoryItem] = relationship()


class StockCountEntry(EnteredQuantity, Base):
    """What somebody counted at one place. Never changed; a recount voids it."""

    __tablename__ = "stock_count_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["line_id", "item_id"],
            ["stock_count_lines.id", "stock_count_lines.item_id"],
            name="fk_stock_count_entries_line_item",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["batch_id", "item_id"],
            ["item_batches.id", "item_batches.item_id"],
            name="fk_stock_count_entries_batch_item",
            ondelete="RESTRICT",
        ),
        CheckConstraint("quantity >= 0", name="non_negative_quantity"),
        CheckConstraint(
            "started_at <= counted_at AND counted_at <= saved_at", name="times_in_order"
        ),
        CheckConstraint("source IN ('live', 'paper')", name="source_values"),
        CheckConstraint("(batch_no IS NULL) = (batch_key IS NULL)", name="batch_number_and_key"),
        CheckConstraint(
            "batch_id IS NULL OR num_nonnulls(batch_no, mfg_date, expiry_date) = 0",
            name="known_or_new_batch",
        ),
        CheckConstraint(
            "num_nonnulls(voided_at, voided_by, void_reason) IN (0, 3)", name="void_complete"
        ),
        *entry_checks("quantity"),
        Index(
            "ix_stock_count_entries_valid_line",
            "line_id",
            postgresql_where=text("voided_at IS NULL"),
        ),
        Index("ix_stock_count_entries_line", "line_id"),
        Index("ix_stock_count_entries_batch", "batch_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    line_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # A batch the system does not know yet; it is made when the count is approved.
    batch_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    batch_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mfg_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    counted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    counted_by: Mapped[uuid.UUID] = _user(nullable=False)
    voided_at: Mapped[datetime | None] = _moment()
    voided_by: Mapped[uuid.UUID | None] = _user()
    void_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
