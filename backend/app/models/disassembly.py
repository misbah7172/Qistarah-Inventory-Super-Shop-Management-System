"""Controlled disassembly and component recovery models."""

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
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.catalogue import InventoryItem, Location
from app.models.manufacturing import SerialUnit


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class DisassemblyRecord(Base):
    """Records controlled disassembly of a factory module, custom module, or device."""

    __tablename__ = "disassembly_records"
    __table_args__ = (
        CheckConstraint("quantity_disassembled > 0", name="positive_disassembled_qty"),
        Index("ix_disassembly_records_source_item", "source_item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    disassembly_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    source_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    source_serial_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="RESTRICT"), nullable=True
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    quantity_disassembled: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    performed_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    source_item: Mapped[InventoryItem] = relationship()
    source_serial: Mapped[SerialUnit | None] = relationship()
    location: Mapped[Location] = relationship()
    recoveries: Mapped[list["DisassemblyRecovery"]] = relationship(
        back_populates="disassembly", cascade="all, delete-orphan"
    )


class DisassemblyRecovery(Base):
    """Explicit recovery line with inspected condition (usable/damaged/scrap/unknown)."""

    __tablename__ = "disassembly_recoveries"
    __table_args__ = (CheckConstraint("quantity > 0", name="positive_recovery_qty"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    disassembly_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("disassembly_records.id", ondelete="CASCADE"),
        nullable=False,
    )
    recovered_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    recovered_serial_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="RESTRICT"), nullable=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    condition: Mapped[str] = mapped_column(String(24), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    disassembly: Mapped[DisassemblyRecord] = relationship(back_populates="recoveries")
    recovered_item: Mapped[InventoryItem] = relationship()
    recovered_serial: Mapped[SerialUnit | None] = relationship()
