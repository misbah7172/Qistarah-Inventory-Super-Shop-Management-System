"""Phase 3 ERP Sales ORM models: Quotations, Sales Invoices, Customer Payments, Sales Returns."""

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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.domain.enums import (
    PaymentMethod,
    QuotationStatus,
    ReturnCondition,
    SalesInvoiceStatus,
    SalesReturnStatus,
)
from app.models.accounting import Account
from app.models.cash import PaymentMode
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement
from app.models.price import APPROVAL_CHECK, MinimumPriceSnapshot
from app.models.shipment import Recipient, Shipment, ShipmentItem
from app.models.unit_entry import EnteredPrice, entry_checks


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Quotation(Base):
    """Non-posting sales quotation / estimate that converts 1-to-1 into a SalesInvoice."""

    __tablename__ = "quotations"
    __table_args__ = (
        Index("ix_quotations_branch_date", "branch_id", "quote_date"),
        Index("ix_quotations_customer", "customer_id"),
        Index("ix_quotations_status", "status"),
        Index("ix_quotations_quote_date", "quote_date"),
        CheckConstraint("subtotal >= 0", name="non_negative_quote_subtotal"),
        CheckConstraint("discount_total >= 0", name="non_negative_quote_discount"),
        CheckConstraint("total >= 0", name="non_negative_quote_total"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    quotation_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"), nullable=True
    )
    # Price group of the customer when the document was last priced or posted.
    price_tier_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("price_tiers.id", ondelete="RESTRICT"), nullable=True
    )
    quote_date: Mapped[date] = mapped_column(Date, nullable=False)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=QuotationStatus.DRAFT.value,
        server_default="draft",
    )
    subtotal: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    discount_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    converted_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, unique=True
    )
    terms: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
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

    customer: Mapped[Recipient] = relationship()
    location: Mapped[Location | None] = relationship()
    lines: Mapped[list["QuotationLine"]] = relationship(
        back_populates="quotation",
        cascade="all, delete-orphan",
        order_by="QuotationLine.line_no.asc()",
    )


class QuotationLine(EnteredPrice, MinimumPriceSnapshot, Base):
    """Product or service line inside a Quotation."""

    __tablename__ = "quotation_lines"
    __table_args__ = (
        UniqueConstraint("quotation_id", "line_no", name="uq_quotation_lines_no"),
        CheckConstraint("quantity > 0", name="positive_quote_line_qty"),
        CheckConstraint("unit_price >= 0", name="non_negative_quote_line_price"),
        CheckConstraint(
            "discount_percent >= 0 AND discount_percent <= 100",
            name="valid_quote_line_disc_pct",
        ),
        CheckConstraint("discount_amount >= 0", name="non_negative_quote_line_disc_amt"),
        CheckConstraint("line_total >= 0", name="non_negative_quote_line_total"),
        CheckConstraint(APPROVAL_CHECK, name="min_price_approval"),
        *entry_checks("quantity", "entered_unit_price"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    quotation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("quotations.id", ondelete="CASCADE"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    discount_percent: Mapped[Decimal] = mapped_column(
        Numeric(7, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    line_subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)

    quotation: Mapped[Quotation] = relationship(back_populates="lines")
    item: Mapped[InventoryItem] = relationship()


class SalesInvoice(Base):
    """Accounts Receivable sales invoice header posting AR, Sales Revenue, COGS, and Inventory."""

    __tablename__ = "sales_invoices"
    __table_args__ = (
        Index("ix_sales_invoices_branch_date", "branch_id", "invoice_date"),
        Index("ix_sales_invoices_customer", "customer_id"),
        Index("ix_sales_invoices_status", "status"),
        Index("ix_sales_invoices_due_date", "due_date"),
        Index("ix_sales_invoices_date", "invoice_date"),
        Index(
            "uq_sales_invoices_active_quotation",
            "quotation_id",
            unique=True,
            postgresql_where=text("quotation_id IS NOT NULL AND status <> 'reversed'"),
        ),
        Index(
            "uq_sales_invoices_active_shipment",
            "shipment_id",
            unique=True,
            postgresql_where=text("shipment_id IS NOT NULL AND status <> 'reversed'"),
        ),
        CheckConstraint("subtotal >= 0", name="non_negative_inv_subtotal"),
        CheckConstraint("discount_total >= 0", name="non_negative_inv_discount"),
        CheckConstraint("total >= 0", name="non_negative_inv_total"),
        CheckConstraint(
            "bill_discount_total >= 0 AND bill_discount_total <= discount_total",
            name="bill_discount_within_total",
        ),
        CheckConstraint(
            "offer_discount_total >= 0 AND offer_discount_total + bill_discount_total "
            "<= discount_total",
            name="offer_discount_within_total",
        ),
        CheckConstraint(
            "(cash_tendered IS NULL) = (change_given IS NULL) AND change_given >= 0 "
            "AND change_given <= cash_tendered",
            name="cash_and_change",
        ),
        CheckConstraint("amount_paid >= 0", name="non_negative_inv_amount_paid"),
        CheckConstraint("amount_credited >= 0", name="non_negative_inv_amount_credited"),
        CheckConstraint(
            "amount_paid + amount_credited <= total", name="inv_paid_within_total"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    invoice_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    quotation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("quotations.id", ondelete="RESTRICT"),
        nullable=True,
    )
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="RESTRICT"),
        nullable=True,
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    # Price group of the customer when the document was last priced or posted.
    price_tier_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("price_tiers.id", ondelete="RESTRICT"), nullable=True
    )
    invoice_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=SalesInvoiceStatus.DRAFT.value,
        server_default="draft",
    )
    subtotal: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    discount_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Part of ``discount_total`` given on the whole bill (POS); it is spread over the lines.
    bill_discount_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Part of ``discount_total`` from offers (phase 46).
    offer_discount_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    amount_paid: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    amount_credited: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    total_cogs: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Counter sales: the drawer.
    drawer_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("drawer_sessions.id", ondelete="RESTRICT"), nullable=True
    )
    # For the receipt: what the customer handed over, and the change.
    cash_tendered: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    change_given: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)

    credit_limit_overridden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    credit_limit_approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    credit_limit_override_reason: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )

    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reversal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    posted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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

    customer: Mapped[Recipient] = relationship()
    quotation: Mapped[Quotation | None] = relationship()
    shipment: Mapped[Shipment | None] = relationship()
    location: Mapped[Location] = relationship()
    lines: Mapped[list["SalesInvoiceLine"]] = relationship(
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by="SalesInvoiceLine.line_no.asc()",
    )


class SalesInvoiceLine(EnteredPrice, MinimumPriceSnapshot, Base):
    """Product or service line inside a SalesInvoice capturing historical COGS cost."""

    __tablename__ = "sales_invoice_lines"
    __table_args__ = (
        UniqueConstraint("invoice_id", "line_no", name="uq_sales_invoice_lines_no"),
        CheckConstraint("quantity > 0", name="positive_inv_line_qty"),
        CheckConstraint("unit_price >= 0", name="non_negative_inv_line_price"),
        CheckConstraint(
            "discount_percent >= 0 AND discount_percent <= 100",
            name="valid_inv_line_disc_pct",
        ),
        CheckConstraint("discount_amount >= 0", name="non_negative_inv_line_disc_amt"),
        CheckConstraint("line_total >= 0", name="non_negative_inv_line_total"),
        CheckConstraint("quantity_returned >= 0", name="non_negative_inv_line_qty_returned"),
        CheckConstraint(
            "bill_discount_amount >= 0 AND bill_discount_amount <= discount_amount",
            name="bill_discount_within_line",
        ),
        CheckConstraint(
            "offer_discount_amount >= 0 AND offer_discount_amount + bill_discount_amount "
            "<= discount_amount",
            name="offer_discount_within_line",
        ),
        CheckConstraint(
            "(promotion_id IS NULL) = (offer IS NULL) AND "
            "(promotion_id IS NOT NULL OR offer_discount_amount = 0)",
            name="offer_complete",
        ),
        Index(
            "ix_sales_invoice_lines_promotion_id",
            "promotion_id",
            postgresql_where=text("promotion_id IS NOT NULL"),
        ),
        CheckConstraint(APPROVAL_CHECK, name="min_price_approval"),
        *entry_checks("quantity", "entered_unit_price"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoices.id", ondelete="CASCADE"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    shipment_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("shipment_items.id", ondelete="RESTRICT"),
        nullable=True,
    )
    stock_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_movements.id", ondelete="RESTRICT"),
        nullable=True,
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    quantity_returned: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    discount_percent: Mapped[Decimal] = mapped_column(
        Numeric(7, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Share of the discount on the whole bill, included in ``discount_amount``.
    bill_discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Saving of the offer on this line, included in ``discount_amount``. Only the counter
    # (``pos_service``) sets these three.
    offer_discount_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    promotion_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("promotions.id", ondelete="RESTRICT"), nullable=True
    )
    # {"name", "name_bn", "rule"} at the time of the sale; returns calculate with it.
    offer: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    line_subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    cogs_unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    cogs_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    serial_numbers: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    # Batches the user chose, [{"batch_id", "quantity"}] in base units; NULL = the system picks
    # them when the invoice is posted. The batches that left are in stock_batch_entries.
    batch_choices: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )

    invoice: Mapped[SalesInvoice] = relationship(back_populates="lines")
    item: Mapped[InventoryItem] = relationship()
    shipment_item: Mapped[ShipmentItem | None] = relationship()
    stock_movement: Mapped[StockMovement | None] = relationship()


class CustomerPayment(Base):
    """Payment received from a customer applied to one or more SalesInvoices."""

    __tablename__ = "customer_payments"
    __table_args__ = (
        Index("ix_customer_payments_branch_date", "branch_id", "payment_date"),
        Index("ix_customer_payments_customer", "customer_id"),
        Index("ix_customer_payments_date", "payment_date"),
        CheckConstraint("total_amount > 0", name="positive_customer_payment_amount"),
        CheckConstraint(
            "charge_amount >= 0 AND charge_amount <= total_amount", name="charge_range"
        ),
        Index(
            "uq_customer_payments_mfs_txn",
            "payment_mode_id",
            "mfs_txn_ref",
            unique=True,
            postgresql_where=text("mfs_txn_ref IS NOT NULL AND status = 'posted'"),
        ),
        Index(
            "ix_customer_payments_drawer_session",
            "drawer_session_id",
            postgresql_where=text("drawer_session_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    payment_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    deposit_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    payment_method: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=PaymentMethod.BANK_TRANSFER.value,
        server_default="bank_transfer",
    )
    reference_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    # NULL: a payment entered with a money account instead of a payment method.
    payment_mode_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("payment_modes.id", ondelete="RESTRICT"), nullable=True
    )
    # Kept back by bKash, the card bank...; a cost of the shop, inside ``total_amount``.
    charge_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    drawer_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("drawer_sessions.id", ondelete="RESTRICT"), nullable=True
    )
    # The transaction id in capitals without spaces; usable once per method while posted.
    mfs_txn_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="posted", server_default="posted"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reversal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    customer: Mapped[Recipient] = relationship()
    deposit_account: Mapped[Account] = relationship()
    payment_mode: Mapped[PaymentMode | None] = relationship()
    allocations: Mapped[list["CustomerPaymentAllocation"]] = relationship(
        back_populates="payment", cascade="all, delete-orphan"
    )


class CustomerPaymentAllocation(Base):
    """Allocation linking a CustomerPayment to a specific SalesInvoice."""

    __tablename__ = "customer_payment_allocations"
    __table_args__ = (
        UniqueConstraint("payment_id", "invoice_id", name="uq_customer_payment_invoice"),
        CheckConstraint("amount_applied > 0", name="positive_cust_alloc_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    payment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("customer_payments.id", ondelete="CASCADE"),
        nullable=False,
    )
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount_applied: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)

    payment: Mapped[CustomerPayment] = relationship(back_populates="allocations")
    invoice: Mapped[SalesInvoice] = relationship()


class SalesReturn(Base):
    """Customer Sales Return crediting AR, restocking good items, or writing off defects."""

    __tablename__ = "sales_returns"
    __table_args__ = (
        Index("ix_sales_returns_branch_date", "branch_id", "return_date"),
        Index("ix_sales_returns_customer", "customer_id"),
        Index("ix_sales_returns_invoice", "sales_invoice_id"),
        CheckConstraint("total_amount >= 0", name="non_negative_sales_return_total"),
        CheckConstraint(
            "credit_used >= 0 AND credit_applied_to_invoice + credit_used <= total_amount",
            name="credit_used_range",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    return_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    sales_invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
        nullable=False,
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    return_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    total_cogs_restored: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    total_shrinkage_loss: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=SalesReturnStatus.POSTED.value,
        server_default="posted",
    )
    # Settled what was still open on the returned invoice itself.
    credit_applied_to_invoice: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Given back (``CustomerRefund``) or used for a later bill (``CustomerCreditUse``).
    credit_used: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # The bill with the new goods, when this was an exchange.
    exchange_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    # Taken back at a counter: the drawer.
    drawer_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("drawer_sessions.id", ondelete="RESTRICT"), nullable=True
    )
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reversal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    customer: Mapped[Recipient] = relationship()
    sales_invoice: Mapped[SalesInvoice] = relationship(foreign_keys=[sales_invoice_id])
    exchange_invoice: Mapped[SalesInvoice | None] = relationship(
        foreign_keys=[exchange_invoice_id]
    )
    location: Mapped[Location] = relationship()
    refunds: Mapped[list["CustomerRefund"]] = relationship(
        back_populates="sales_return", order_by="CustomerRefund.created_at.asc()"
    )
    lines: Mapped[list["SalesReturnLine"]] = relationship(
        back_populates="sales_return",
        cascade="all, delete-orphan",
        order_by="SalesReturnLine.line_no.asc()",
    )

    @hybrid_property
    def credit_left(self) -> Decimal:
        """Credit the customer can still get back or use; 0 for a reversed return is up to the
        caller, who looks at ``status``."""
        return self.total_amount - self.credit_applied_to_invoice - self.credit_used


class SalesReturnLine(EnteredPrice, Base):
    """Returned SKU line linked to historical SalesInvoiceLine."""

    __tablename__ = "sales_return_lines"
    __table_args__ = (
        UniqueConstraint("sales_return_id", "line_no", name="uq_sales_return_lines_no"),
        CheckConstraint("quantity > 0", name="positive_sales_return_qty"),
        CheckConstraint("return_unit_price >= 0", name="non_negative_sales_return_price"),
        *entry_checks("quantity", "entered_unit_price"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    sales_return_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_returns.id", ondelete="CASCADE"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    sales_invoice_line_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoice_lines.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    stock_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_movements.id", ondelete="RESTRICT"),
        nullable=True,
    )
    condition: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ReturnCondition.GOOD_CONDITION.value,
        server_default="good_condition",
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    return_unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    # The credit is a typed price, not the returned share of the invoice line.
    price_typed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    cogs_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    cogs_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    serial_numbers: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    # [{"batch_id", "quantity"}] in base units, also for defective goods, which have no movement.
    batches: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )

    sales_return: Mapped[SalesReturn] = relationship(back_populates="lines")
    item: Mapped[InventoryItem] = relationship()
    sales_invoice_line: Mapped[SalesInvoiceLine] = relationship()
    stock_movement: Mapped[StockMovement | None] = relationship()


class CustomerRefund(Base):
    """Money given back to a customer out of the credit of one sales return."""

    __tablename__ = "customer_refunds"
    __table_args__ = (
        Index("ix_customer_refunds_branch_date", "branch_id", "refund_date"),
        CheckConstraint("amount > 0", name="positive_amount"),
        CheckConstraint("status IN ('posted', 'reversed')", name="status_values"),
        Index(
            "uq_customer_refunds_mfs_txn",
            "payment_mode_id",
            "mfs_txn_ref",
            unique=True,
            postgresql_where=text("mfs_txn_ref IS NOT NULL AND status = 'posted'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    refund_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    sales_return_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_returns.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("recipients.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    refund_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_mode_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("payment_modes.id", ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    reference_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # The transaction id in capitals without spaces; usable once per method while posted.
    mfs_txn_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    drawer_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("drawer_sessions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="posted", server_default="posted"
    )
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reversal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    sales_return: Mapped[SalesReturn] = relationship(back_populates="refunds")
    payment_mode: Mapped[PaymentMode] = relationship()


class CustomerCreditUse(Base):
    """Credit of a sales return that paid (a part of) a later bill of the same customer and
    branch. No journal: both sides are receivables of this customer."""

    __tablename__ = "customer_credit_uses"
    __table_args__ = (
        CheckConstraint("amount > 0", name="positive_amount"),
        CheckConstraint(
            "(released_at IS NULL) = (released_by IS NULL)", name="released_by_somebody"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    sales_return_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_returns.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    # The bill was cancelled, so the customer has this credit again.
    released_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
