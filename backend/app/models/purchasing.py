"""Purchase order, line items, and receiving batch ORM models."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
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
from app.domain.enums import PurchaseOrderStatus
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement
from app.models.shipment import Recipient
from app.models.unit_entry import EnteredCost, entry_checks


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class PurchaseOrder(Base):
    """Supplier purchase order header tracking ordered vs. received stock."""

    __tablename__ = "purchase_orders"
    __table_args__ = (
        Index("ix_purchase_orders_branch_date", "branch_id", "order_date"),
        Index("ix_purchase_orders_status", "status"),
        Index("ix_purchase_orders_vendor", "vendor_id"),
        Index("ix_purchase_orders_expected_date", "expected_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    po_number: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="SET NULL"), nullable=True
    )
    supplier_name: Mapped[str] = mapped_column(String(160), nullable=False)
    destination_location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=PurchaseOrderStatus.DRAFT.value
    )
    order_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expected_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    supplier_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    ordered_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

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

    vendor: Mapped[Recipient | None] = relationship()
    destination_location: Mapped[Location] = relationship()
    items: Mapped[list["PurchaseOrderItem"]] = relationship(
        back_populates="purchase_order", cascade="all, delete-orphan"
    )
    receipts: Mapped[list["PurchaseOrderReceipt"]] = relationship(
        back_populates="purchase_order",
        cascade="all, delete-orphan",
        order_by="PurchaseOrderReceipt.created_at.desc()",
    )


class PurchaseOrderItem(EnteredCost, Base):
    """Line item ordered on a Purchase Order."""

    __tablename__ = "purchase_order_items"
    __table_args__ = (
        UniqueConstraint("purchase_order_id", "item_id", name="uq_po_items_po_item"),
        CheckConstraint("quantity_ordered > 0", name="positive_po_qty_ordered"),
        CheckConstraint("quantity_received >= 0", name="non_negative_po_qty_received"),
        CheckConstraint("quantity_billed >= 0", name="non_negative_po_qty_billed"),
        CheckConstraint("quantity_returned >= 0", name="non_negative_po_qty_returned"),
        CheckConstraint("unit_cost >= 0", name="non_negative_po_unit_cost"),
        CheckConstraint("line_total >= 0", name="non_negative_po_line_total"),
        *entry_checks("quantity_ordered", "entered_unit_cost"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    purchase_order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    quantity_ordered: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    quantity_received: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    quantity_billed: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    quantity_returned: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Money of the whole line, as ordered. Never rebuild it from quantity_ordered * unit_cost:
    # the cost of one piece of a carton is rounded.
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="items")
    item: Mapped[InventoryItem] = relationship()


class PurchaseOrderReceipt(Base):
    """Partial or full goods receipt recorded against a Purchase Order."""

    __tablename__ = "purchase_order_receipts"
    __table_args__ = (
        Index("ix_po_receipts_po", "purchase_order_id"),
        Index("ix_purchase_order_receipts_branch_date", "branch_id", "receipt_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    purchase_order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    receipt_number: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    receipt_date: Mapped[date] = mapped_column(
        Date, nullable=False, default=date.today, server_default=func.current_date()
    )
    supplier_invoice_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    over_received_approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    over_receive_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    received_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="receipts")
    location: Mapped[Location] = relationship()
    lines: Mapped[list["PurchaseOrderReceiptLine"]] = relationship(
        back_populates="receipt", cascade="all, delete-orphan"
    )


class PurchaseOrderReceiptLine(EnteredCost, Base):
    """Individual item line received inside a PurchaseOrderReceipt."""

    __tablename__ = "purchase_order_receipt_lines"
    __table_args__ = (
        CheckConstraint("quantity_billed >= 0", name="non_negative_po_receipt_qty_billed"),
        CheckConstraint("quantity_returned >= 0", name="non_negative_po_receipt_qty_returned"),
        *entry_checks("quantity_received", "entered_unit_cost"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    receipt_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_order_receipts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    po_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_order_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    stock_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_movements.id", ondelete="RESTRICT"),
        nullable=True,
    )
    quantity_received: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    quantity_billed: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    quantity_returned: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    # Portion of this receipt that settled quantity billed BEFORE receipt (Unbilled Clearing).
    prebilled_qty: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    prebilled_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )

    receipt: Mapped[PurchaseOrderReceipt] = relationship(back_populates="lines")
    item: Mapped[InventoryItem] = relationship()
    stock_movement: Mapped[StockMovement | None] = relationship()
