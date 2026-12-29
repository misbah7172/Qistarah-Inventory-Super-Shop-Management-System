"""Maker-checker stock adjustment document and line models."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.accounting import Account
from app.models.auth import User
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class StockAdjustment(Base):
    """QuickBooks-style batch stock adjustment request requiring Admin approval."""

    __tablename__ = "stock_adjustments"
    __table_args__ = (
        Index("ix_stock_adjustments_branch_date", "branch_id", "requested_at"),
        Index("ix_stock_adjustments_status_requested_at", "status", "requested_at"),
        Index("ix_stock_adjustments_location", "location_id"),
        Index("ix_stock_adjustments_requested_by", "requested_by"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    reference_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    reason_category: Mapped[str] = mapped_column(String(64), nullable=False)
    reason_notes: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    total_cost_impact: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )

    requested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    rejected_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    decision_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    offset_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reversal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    location: Mapped[Location] = relationship()
    requester: Mapped[User] = relationship(foreign_keys=[requested_by])
    approver: Mapped[User | None] = relationship(foreign_keys=[approved_by])
    rejector: Mapped[User | None] = relationship(foreign_keys=[rejected_by])
    reverser: Mapped[User | None] = relationship(foreign_keys=[reversed_by])
    offset_account: Mapped[Account | None] = relationship(foreign_keys=[offset_account_id])
    lines: Mapped[list["StockAdjustmentLine"]] = relationship(
        back_populates="adjustment",
        cascade="all, delete-orphan",
        order_by="StockAdjustmentLine.created_at.asc()",
    )


class StockAdjustmentLine(Base):
    """Individual item line inside a StockAdjustment request."""

    __tablename__ = "stock_adjustment_lines"
    __table_args__ = (
        Index("ix_stock_adjustment_lines_adjustment", "adjustment_id"),
        Index("ix_stock_adjustment_lines_item", "item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    adjustment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_adjustments.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    system_qty_snapshot: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    counted_qty: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    direction: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_cost_snapshot: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    line_cost_impact: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    serial_numbers: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    # Decrease: [{"batch_id", "quantity"}]. Increase: the same, or a new batch with "batch_no",
    # "mfg_date" and "expiry_date" that is created on approval. NULL = not tracked.
    batches: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("stock_movements.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    adjustment: Mapped[StockAdjustment] = relationship(back_populates="lines")
    item: Mapped[InventoryItem] = relationship()
    movement: Mapped[StockMovement | None] = relationship()
