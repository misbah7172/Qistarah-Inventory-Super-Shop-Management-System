"""Unified barcode registry and label print event log models."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.engine.default import DefaultExecutionContext
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.domain.barcodes import BARCODE_LENGTH, scan_key
from app.models.catalogue import InventoryItem, ItemUnit
from app.models.manufacturing import SerialUnit


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def _scan_key_default(context: DefaultExecutionContext) -> str:
    """Every writer gets the lookup key from the value; nobody sets it by hand."""
    return scan_key(
        context.get_current_parameters()["barcode_value"]  # type: ignore[no-untyped-call]
    )


class Barcode(Base):
    """Unified barcode identifying catalogue items, serial units, or shipments.

    Look codes up by ``scan_key`` (``app.domain.barcodes.scan_key``) among active rows, never by
    ``barcode_value``. Item codes are written by ``barcode_service`` only.
    """

    __tablename__ = "barcodes"
    __table_args__ = (
        Index("ix_barcodes_item_id", "item_id"),
        Index("ix_barcodes_serial_unit_id", "serial_unit_id"),
        Index("ix_barcodes_shipment_id", "shipment_id"),
        Index("ix_barcodes_entity_type", "entity_type"),
        Index("ix_barcodes_item_unit_id", "item_unit_id"),
        # A code cannot use a unit of another item.
        ForeignKeyConstraint(
            ["item_unit_id", "item_id"],
            ["item_units.id", "item_units.item_id"],
            name="fk_barcodes_unit_of_item",
        ),
        CheckConstraint(
            "barcode_kind IN ('manufacturer', 'internal', 'legacy')", name="kind_values"
        ),
        CheckConstraint("(barcode_kind IS NULL) = (item_id IS NULL)", name="kind_of_item"),
        CheckConstraint("item_unit_id IS NULL OR item_id IS NOT NULL", name="unit_of_item"),
        CheckConstraint(
            "NOT is_primary OR (item_id IS NOT NULL AND is_active)", name="primary_of_item"
        ),
        Index(
            "uq_barcodes_scan_key_active",
            "scan_key",
            unique=True,
            postgresql_where=text("is_active"),
        ),
        # One primary code per item and unit (no unit = the base unit).
        Index(
            "uq_barcodes_primary",
            "item_id",
            "item_unit_id",
            unique=True,
            postgresql_where=text("is_primary"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    barcode_value: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    # Twice the length of the value: some letters become two in lower case.
    scan_key: Mapped[str] = mapped_column(
        String(2 * BARCODE_LENGTH), nullable=False, default=_scan_key_default
    )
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
    # Item codes only: manufacturer, internal or legacy.
    barcode_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Pack the code stands for; None = the base unit.
    item_unit_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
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
    item_unit: Mapped[ItemUnit | None] = relationship(
        primaryjoin="foreign(Barcode.item_unit_id) == ItemUnit.id", viewonly=True
    )
