"""Reorder settings per branch, and the cost differences of stock that was below zero."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.catalogue import utcnow


class ItemBranchSetting(Base):
    """Reorder level, quantity and maximum of an item in one branch.

    ``reorder_level`` NULL = the item's ``min_stock_threshold``; 0 = no alert in this branch.
    """

    __tablename__ = "item_branch_settings"
    __table_args__ = (
        UniqueConstraint("item_id", "branch_id", name="uq_item_branch_settings_item_branch"),
        Index("ix_item_branch_settings_branch_id", "branch_id"),
        CheckConstraint("reorder_level >= 0", name="non_negative_level"),
        CheckConstraint("reorder_qty > 0", name="positive_qty"),
        CheckConstraint("max_level > 0", name="positive_max"),
        CheckConstraint("max_level > reorder_level", name="max_above_level"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    reorder_level: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    reorder_qty: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    max_level: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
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


class StockCostSettlement(Base):
    """Cost difference posted when goods arrived while on hand was below zero (append-only).

    ``amount`` > 0: the goods cost more than was booked when they were sold (Dr 5050 / Cr
    Inventory); < 0: they cost less. The journal is the one of the movement.
    """

    __tablename__ = "stock_cost_settlements"
    __table_args__ = (
        Index("ix_stock_cost_settlements_branch_date", "branch_id", "created_at"),
        Index("ix_stock_cost_settlements_item_id", "item_id"),
        CheckConstraint("quantity_settled > 0", name="positive_quantity"),
        CheckConstraint("amount <> 0", name="non_zero_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    stock_movement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_movements.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    quantity_settled: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    held_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    incoming_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
