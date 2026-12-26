"""Manufacturing batches, serial tracking, genealogy, and idempotency models."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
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
from app.domain.enums import SerialStatus
from app.models.bom import BomHeader
from app.models.catalogue import InventoryItem, Location


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class SerialSequence(Base):
    """Monotonic atomic sequence counter per prefix (serials, batches, shipments)."""

    __tablename__ = "serial_sequences"

    prefix: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class IdempotencyKey(Base):
    """Stores completed idempotent operation responses to prevent duplicate submissions."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("scope", "key", name="uq_idempotency_scope_key"),
        Index("ix_idempotency_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    scope: Mapped[str] = mapped_column(String(48), nullable=False)
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )


class AssemblyBatch(Base):
    """Immutable manufacturing/assembly batch record with BOM snapshot."""

    __tablename__ = "assembly_batches"
    __table_args__ = (
        CheckConstraint("output_quantity > 0", name="positive_assembly_output_qty"),
        Index("ix_assembly_batches_item_created", "output_item_id", "created_at"),
        Index("ix_assembly_batches_type", "batch_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    batch_type: Mapped[str] = mapped_column(String(32), nullable=False)
    output_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    bom_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bom_headers.id", ondelete="RESTRICT"), nullable=True
    )
    bom_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    output_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    total_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="completed")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    performed_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    output_item: Mapped[InventoryItem] = relationship()
    bom: Mapped[BomHeader | None] = relationship()
    location: Mapped[Location] = relationship()
    consumptions: Mapped[list["AssemblyConsumption"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )
    output_serials: Mapped[list["SerialUnit"]] = relationship(back_populates="batch")


class SerialUnit(Base):
    """Individually serialized physical unit (custom module, finished device, or factory module)."""

    __tablename__ = "serial_units"
    __table_args__ = (
        Index("ix_serial_units_item_status", "item_id", "status"),
        Index("ix_serial_units_batch_id", "batch_id"),
        Index("ix_serial_units_serial_number_lower", text("lower(serial_number)")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    serial_number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assembly_batches.id", ondelete="RESTRICT"), nullable=True
    )
    source_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("stock_movements.id", ondelete="SET NULL"), nullable=True
    )
    current_location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=SerialStatus.IN_STOCK.value
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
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

    item: Mapped[InventoryItem] = relationship()
    batch: Mapped[AssemblyBatch | None] = relationship(back_populates="output_serials")
    current_location: Mapped[Location | None] = relationship()


class AssemblyConsumption(Base):
    """Exact component/module consumption snapshot for an assembly batch."""

    __tablename__ = "assembly_consumptions"
    __table_args__ = (
        CheckConstraint("quantity_consumed > 0", name="positive_consumption_qty"),
        Index("ix_assembly_consumptions_batch", "batch_id"),
        Index("ix_assembly_consumptions_item", "consumed_item_id"),
        Index("ix_assembly_consumptions_serial", "consumed_serial_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assembly_batches.id", ondelete="CASCADE"), nullable=False
    )
    consumed_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    quantity_consumed: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    consumed_serial_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="RESTRICT"), nullable=True
    )

    batch: Mapped[AssemblyBatch] = relationship(back_populates="consumptions")
    consumed_item: Mapped[InventoryItem] = relationship()
    consumed_serial: Mapped[SerialUnit | None] = relationship()


class SerialGenealogy(Base):
    """Parent-child serial hierarchy linking consumed serialized modules into parent devices."""

    __tablename__ = "serial_genealogy"
    __table_args__ = (
        UniqueConstraint("parent_serial_id", "child_serial_id", name="uq_genealogy_parent_child"),
        Index("ix_genealogy_child", "child_serial_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    parent_serial_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="CASCADE"), nullable=False
    )
    child_serial_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="RESTRICT"), nullable=False
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assembly_batches.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("1")
    )

    parent_serial: Mapped[SerialUnit] = relationship(foreign_keys=[parent_serial_id])
    child_serial: Mapped[SerialUnit] = relationship(foreign_keys=[child_serial_id])
