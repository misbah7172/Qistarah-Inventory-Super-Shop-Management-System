"""Unified barcode registry and label print event log models."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.catalogue import InventoryItem
from app.models.manufacturing import SerialUnit


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Barcode(Base):
    """Unified barcode identifying catalogue items, serial units, or shipments."""

    __tablename__ = "barcodes"
    __table_args__ = (
        Index("ix_barcodes_item_id", "item_id"),
        Index("ix_barcodes_serial_unit_id", "serial_unit_id"),
        Index("ix_barcodes_shipment_id", "shipment_id"),
        Index("ix_barcodes_entity_type", "entity_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    barcode_value: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    symbology: Mapped[str] = mapped_column(String(24), nullable=False, default="CODE128")
    entity_type: Mapped[str] = mapped_column(String(24), nullable=False)
    item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=True
    )
    serial_unit_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="CASCADE"), nullable=True
    )
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    item: Mapped[InventoryItem | None] = relationship()
    serial_unit: Mapped[SerialUnit | None] = relationship()
