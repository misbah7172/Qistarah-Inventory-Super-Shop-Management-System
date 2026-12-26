"""Shipment, recipient, tracking event, and return ORM models."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.domain.enums import RecipientType, ReturnDisposition, ShipmentStatus
from app.models.catalogue import InventoryItem, Location
from app.models.manufacturing import SerialUnit


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Recipient(Base):
    """Vendor, customer, or shipment recipient directory record."""

    __tablename__ = "recipients"
    __table_args__ = (
        Index("ix_recipients_name", "name"),
        Index("ix_recipients_company_name", "company_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    recipient_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default=RecipientType.CUSTOMER.value
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    company_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    contact_person: Mapped[str | None] = mapped_column(String(128), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(48), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tax_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_terms_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default="30"
    )
    credit_limit: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    default_currency: Mapped[str] = mapped_column(
        String(8), nullable=False, default="BDT", server_default="BDT"
    )
    # Price group; NULL = retail.
    price_tier_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("price_tiers.id", ondelete="RESTRICT"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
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

    addresses: Mapped[list["RecipientAddress"]] = relationship(
        back_populates="recipient", cascade="all, delete-orphan"
    )


class RecipientAddress(Base):
    """Reusable delivery address attached to a recipient."""

    __tablename__ = "recipient_addresses"
    __table_args__ = (Index("ix_recipient_addresses_recipient", "recipient_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    recipient_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="CASCADE"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(64), nullable=False, default="Primary")
    address_line: Mapped[str] = mapped_column(Text, nullable=False)
    city: Mapped[str] = mapped_column(String(96), nullable=False)
    district_state: Mapped[str | None] = mapped_column(String(96), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    country: Mapped[str] = mapped_column(String(96), nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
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

    recipient: Mapped[Recipient] = relationship(back_populates="addresses")


class Shipment(Base):
    """Shipment header preserving immutable historical recipient & address snapshots."""

    __tablename__ = "shipments"
    __table_args__ = (
        Index("ix_shipments_status", "status"),
        Index("ix_shipments_recipient", "recipient_id"),
        Index("ix_shipments_tracking_number", "tracking_number"),
        Index("ix_shipments_shipment_date", "shipment_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    shipment_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    recipient_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="SET NULL"), nullable=True
    )
    source_location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ShipmentStatus.DRAFT.value
    )

    # Historical recipient & delivery address snapshot (immune to future directory edits)
    snap_recipient_name: Mapped[str] = mapped_column(String(160), nullable=False)
    snap_company_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    snap_contact_person: Mapped[str | None] = mapped_column(String(128), nullable=True)
    snap_phone: Mapped[str | None] = mapped_column(String(48), nullable=True)
    snap_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    snap_address_line: Mapped[str] = mapped_column(Text, nullable=False)
    snap_city: Mapped[str] = mapped_column(String(96), nullable=False)
    snap_district_state: Mapped[str | None] = mapped_column(String(96), nullable=True)
    snap_postal_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    snap_country: Mapped[str] = mapped_column(String(96), nullable=False)

    origin_address: Mapped[str] = mapped_column(
        Text, nullable=False, default="Qistarah Warehouse"
    )
    current_location: Mapped[str | None] = mapped_column(String(160), nullable=True)
    courier_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tracking_number: Mapped[str | None] = mapped_column(String(128), nullable=True)

    shipment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expected_delivery_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    actual_delivery_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatched_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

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

    recipient: Mapped[Recipient | None] = relationship()
    source_location: Mapped[Location] = relationship()
    items: Mapped[list["ShipmentItem"]] = relationship(
        back_populates="shipment", cascade="all, delete-orphan"
    )
    serials: Mapped[list["ShipmentSerial"]] = relationship(
        back_populates="shipment", cascade="all, delete-orphan"
    )
    tracking_events: Mapped[list["ShipmentTrackingEvent"]] = relationship(
        back_populates="shipment",
        cascade="all, delete-orphan",
        order_by="ShipmentTrackingEvent.created_at.asc()",
    )
    returns: Mapped[list["ShipmentReturn"]] = relationship(back_populates="shipment")


class ShipmentItem(Base):
    """Line item quantity included in a shipment."""

    __tablename__ = "shipment_items"
    __table_args__ = (
        UniqueConstraint("shipment_id", "item_id", name="uq_shipment_items_shipment_item"),
        CheckConstraint("quantity > 0", name="positive_shipment_item_qty"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    shipment: Mapped[Shipment] = relationship(back_populates="items")
    item: Mapped[InventoryItem] = relationship()


class ShipmentSerial(Base):
    """Individual serialized device/module linked to a shipment."""

    __tablename__ = "shipment_serials"
    __table_args__ = (
        UniqueConstraint("shipment_id", "serial_unit_id", name="uq_shipment_serials_unique"),
        Index("ix_shipment_serials_serial", "serial_unit_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    shipment_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipment_items.id", ondelete="CASCADE"), nullable=False
    )
    serial_unit_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="RESTRICT"), nullable=False
    )

    shipment: Mapped[Shipment] = relationship(back_populates="serials")
    serial_unit: Mapped[SerialUnit] = relationship()


class ShipmentTrackingEvent(Base):
    """Immutable shipment status and location timeline entry."""

    __tablename__ = "shipment_tracking_events"
    __table_args__ = (Index("ix_shipment_tracking_shipment_time", "shipment_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="CASCADE"), nullable=False
    )
    previous_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    location: Mapped[str | None] = mapped_column(String(160), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    courier_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    updated_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    shipment: Mapped[Shipment] = relationship(back_populates="tracking_events")


class ShipmentReturn(Base):
    """Controlled shipment return header preserving original shipment history."""

    __tablename__ = "shipment_returns"
    __table_args__ = (Index("ix_shipment_returns_shipment", "shipment_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="RESTRICT"), nullable=False
    )
    return_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    shipment: Mapped[Shipment] = relationship(back_populates="returns")
    items: Mapped[list["ShipmentReturnItem"]] = relationship(
        back_populates="shipment_return", cascade="all, delete-orphan"
    )


class ShipmentReturnItem(Base):
    """Returned item quantity/serial, inspected condition, and release disposition."""

    __tablename__ = "shipment_return_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="positive_return_item_qty"),
        Index("ix_shipment_return_items_return", "shipment_return_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    shipment_return_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipment_returns.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="RESTRICT"), nullable=False
    )
    serial_unit_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("serial_units.id", ondelete="RESTRICT"), nullable=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    condition: Mapped[str] = mapped_column(String(32), nullable=False)
    disposition_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ReturnDisposition.PENDING_RELEASE.value
    )
    inspected_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    inspected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    shipment_return: Mapped[ShipmentReturn] = relationship(back_populates="items")
    item: Mapped[InventoryItem] = relationship()
    serial_unit: Mapped[SerialUnit | None] = relationship()
