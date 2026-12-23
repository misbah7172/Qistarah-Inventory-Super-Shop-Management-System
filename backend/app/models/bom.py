"""Bill of Materials (BOM) and Factory Module informational composition models."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.catalogue import InventoryItem


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class BomHeader(Base):
    """Versioned manufacturing/assembly recipe for a custom module or finished device."""

    __tablename__ = "bom_headers"
    __table_args__ = (
        UniqueConstraint("output_item_id", "version", name="uq_bom_headers_item_version"),
        Index("ix_bom_headers_output_active", "output_item_id", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    output_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    output_item: Mapped[InventoryItem] = relationship()
    lines: Mapped[list["BomLine"]] = relationship(
        back_populates="bom", cascade="all, delete-orphan"
    )


class BomLine(Base):
    """Required child item and quantity per single output unit in a BOM."""

    __tablename__ = "bom_lines"
    __table_args__ = (
        UniqueConstraint("bom_id", "child_item_id", name="uq_bom_lines_bom_child"),
        CheckConstraint("quantity_per_unit > 0", name="positive_bom_line_qty"),
        Index("ix_bom_lines_child_item", "child_item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    bom_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("bom_headers.id", ondelete="CASCADE"), nullable=False
    )
    child_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    quantity_per_unit: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    bom: Mapped[BomHeader] = relationship(back_populates="lines")
    child_item: Mapped[InventoryItem] = relationship()


class FactoryModuleComposition(Base):
    """Informational internal component list for a purchased factory-made module."""

    __tablename__ = "factory_module_compositions"
    __table_args__ = (
        UniqueConstraint(
            "factory_module_item_id",
            "component_item_id",
            name="uq_factory_comp_module_component",
        ),
        CheckConstraint("quantity_per_module > 0", name="positive_factory_comp_qty"),
        Index("ix_factory_comp_component", "component_item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    factory_module_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False
    )
    component_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    quantity_per_module: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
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

    factory_module_item: Mapped[InventoryItem] = relationship(
        foreign_keys=[factory_module_item_id]
    )
    component_item: Mapped[InventoryItem] = relationship(foreign_keys=[component_item_id])
