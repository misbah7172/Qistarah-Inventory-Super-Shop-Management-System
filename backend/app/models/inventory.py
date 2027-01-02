"""Stock balance projection and append-only stock movement ledger models."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.catalogue import InventoryItem, Location


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class InventoryBalance(Base):
    """Transactional stock balance cache per item and storage location."""

    __tablename__ = "inventory_balances"
    __table_args__ = (
        UniqueConstraint("item_id", "location_id", name="uq_inventory_balances_item_location"),
        CheckConstraint("quantity_reserved >= 0", name="non_negative_reserved"),
        # Below zero only after a sale (see ``inventory_service.negative_allowed``), and never
        # with reserved stock or without the cost the sold goods were booked at.
        CheckConstraint(
            "quantity_on_hand >= quantity_reserved "
            "OR (quantity_on_hand < 0 AND quantity_reserved = 0)",
            name="on_hand_ge_reserved",
        ),
        CheckConstraint("quantity_on_hand >= 0 OR unit_cost > 0", name="negative_has_cost"),
        CheckConstraint("quantity_quarantined >= 0", name="non_negative_quarantined"),
        CheckConstraint("quantity_in_transit >= 0", name="non_negative_in_transit"),
        CheckConstraint("unit_cost >= 0", name="non_negative_balance_unit_cost"),
        Index("ix_inventory_balances_location", "location_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    quantity_on_hand: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    quantity_reserved: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    quantity_quarantined: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    quantity_in_transit: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    item: Mapped[InventoryItem] = relationship()
    location: Mapped[Location] = relationship()


class StockMovement(Base):
    """Append-only source-of-truth stock ledger entry."""

    __tablename__ = "stock_movements"
    __table_args__ = (
        Index("ix_stock_movements_branch_date", "branch_id", "created_at"),
        CheckConstraint("quantity_delta <> 0", name="non_zero_quantity_delta"),
        Index("ix_stock_movements_item_created", "item_id", "created_at"),
        Index("ix_stock_movements_type_created", "movement_type", "created_at"),
        Index("ix_stock_movements_reference", "reference_type", "reference_id"),
        Index("ix_stock_movements_performed_by", "performed_by"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False,
        index=True,
    )
    quantity_delta: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_of_measure: Mapped[str] = mapped_column(String(24), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    total_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    movement_type: Mapped[str] = mapped_column(String(48), nullable=False)
    source_location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True
    )
    dest_location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True
    )
    reference_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    reference_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reversed_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("stock_movements.id", ondelete="RESTRICT"), nullable=True,
        index=True,
    )
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="SET NULL"), nullable=True,
        index=True,
    )
    scanned_barcode: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    performed_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now(),
        index=True,
    )

    item: Mapped[InventoryItem] = relationship()
    location: Mapped[Location] = relationship(foreign_keys=[location_id])
