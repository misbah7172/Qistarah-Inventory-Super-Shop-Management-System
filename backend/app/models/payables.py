"""Phase 2 ERP Payables, Vendor Bills, Bill Payments, Expenses, and Purchase Returns ORM models."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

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
from app.domain.enums import (
    ExpenseStatus,
    PaymentMethod,
    PurchaseReturnStatus,
    VendorBillStatus,
)
from app.models.accounting import Account
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement
from app.models.purchasing import PurchaseOrder, PurchaseOrderItem, PurchaseOrderReceiptLine
from app.models.shipment import Recipient
from app.models.unit_entry import EnteredPrice, entry_checks


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class VendorBill(Base):
    """Accounts Payable vendor bill header with 3-way PO/Receipt matching."""

    __tablename__ = "vendor_bills"
    __table_args__ = (
        Index("ix_vendor_bills_branch_date", "branch_id", "bill_date"),
        Index("ix_vendor_bills_vendor", "vendor_id"),
        Index("ix_vendor_bills_status", "status"),
        Index("ix_vendor_bills_po", "purchase_order_id"),
        Index("ix_vendor_bills_due_date", "due_date"),
        CheckConstraint("subtotal >= 0", name="non_negative_bill_subtotal"),
        CheckConstraint("total >= 0", name="non_negative_bill_total"),
        CheckConstraint("amount_paid >= 0", name="non_negative_bill_amount_paid"),
        CheckConstraint("amount_credited >= 0", name="non_negative_bill_amount_credited"),
        CheckConstraint("amount_paid + amount_credited <= total", name="bill_paid_within_total"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    bill_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    vendor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    purchase_order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_orders.id", ondelete="RESTRICT"),
        nullable=True,
    )
    vendor_invoice_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bill_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=VendorBillStatus.DRAFT.value,
        server_default="draft",
    )
    subtotal: Mapped[Decimal] = mapped_column(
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
    has_discrepancy: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    discrepancy_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    discrepancy_approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    discrepancy_override_reason: Mapped[str | None] = mapped_column(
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

    vendor: Mapped[Recipient] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    lines: Mapped[list["VendorBillLine"]] = relationship(
        back_populates="bill",
        cascade="all, delete-orphan",
        order_by="VendorBillLine.line_no.asc()",
    )


class VendorBillLine(EnteredPrice, Base):
    """Line item inside a VendorBill, matched to receipt/PO or direct expense GL."""

    __tablename__ = "vendor_bill_lines"
    __table_args__ = (
        UniqueConstraint("bill_id", "line_no", name="uq_vendor_bill_lines_line_no"),
        CheckConstraint("quantity > 0", name="positive_bill_line_qty"),
        CheckConstraint("unit_price >= 0", name="non_negative_bill_line_price"),
        CheckConstraint("line_total >= 0", name="non_negative_bill_line_total"),
        CheckConstraint(
            "entered_unit_code IS NULL OR item_id IS NOT NULL", name="entry_needs_item"
        ),
        *entry_checks("quantity", "entered_unit_price"),
        Index("ix_vendor_bill_lines_receipt_line", "po_receipt_line_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    bill_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("vendor_bills.id", ondelete="CASCADE"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    po_receipt_line_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_order_receipt_lines.id", ondelete="RESTRICT"),
        nullable=True,
    )
    po_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_order_items.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=True,
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)

    matched_receipt_qty: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    unreceived_excess_qty: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Money of ``unreceived_excess_qty``: exactly what posting puts in Unbilled Clearing.
    unreceived_excess_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # On a reversed bill: what the reversal took out of Unbilled Clearing again.
    clearing_released_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    qty_discrepancy: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    price_discrepancy: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    expected_unit_cost: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 4), nullable=True
    )
    price_variance_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    inventory_reval_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    ppv_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )

    bill: Mapped[VendorBill] = relationship(back_populates="lines")
    po_receipt_line: Mapped[PurchaseOrderReceiptLine | None] = relationship()
    po_item: Mapped[PurchaseOrderItem | None] = relationship()
    item: Mapped[InventoryItem | None] = relationship()
    account: Mapped[Account | None] = relationship()


class VendorPayment(Base):
    """Payment issued to a vendor against one or more posted VendorBills."""

    __tablename__ = "vendor_payments"
    __table_args__ = (
        Index("ix_vendor_payments_branch_date", "branch_id", "payment_date"),
        Index("ix_vendor_payments_vendor", "vendor_id"),
        Index("ix_vendor_payments_date", "payment_date"),
        CheckConstraint("total_amount > 0", name="positive_vendor_payment_amount"),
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
    vendor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_account_id: Mapped[uuid.UUID] = mapped_column(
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

    vendor: Mapped[Recipient] = relationship()
    payment_account: Mapped[Account] = relationship()
    allocations: Mapped[list["VendorPaymentAllocation"]] = relationship(
        back_populates="payment", cascade="all, delete-orphan"
    )


class VendorPaymentAllocation(Base):
    """Allocation linking a VendorPayment to a specific VendorBill."""

    __tablename__ = "vendor_payment_allocations"
    __table_args__ = (
        UniqueConstraint("payment_id", "bill_id", name="uq_vendor_payment_bill"),
        CheckConstraint("amount_applied > 0", name="positive_payment_allocation_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    payment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("vendor_payments.id", ondelete="CASCADE"),
        nullable=False,
    )
    bill_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("vendor_bills.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount_applied: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)

    payment: Mapped[VendorPayment] = relationship(back_populates="allocations")
    bill: Mapped[VendorBill] = relationship()


class Expense(Base):
    """QuickBooks-style immediate paid Expense posting Dr Expense / Cr Bank-Cash."""

    __tablename__ = "expenses"
    __table_args__ = (
        Index("ix_expenses_branch_date", "branch_id", "expense_date"),
        Index("ix_expenses_vendor", "vendor_id"),
        Index("ix_expenses_date", "expense_date"),
        Index("ix_expenses_status", "status"),
        CheckConstraint("total_amount > 0", name="positive_expense_total"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    expense_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=True
    )
    payee_name: Mapped[str] = mapped_column(String(160), nullable=False)
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_account_id: Mapped[uuid.UUID] = mapped_column(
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
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=ExpenseStatus.POSTED.value,
        server_default="posted",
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
    # Edit of a posted expense = reverse it and post a corrected copy; these link the pair.
    replaces_expense_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expenses.id", ondelete="RESTRICT"), nullable=True
    )
    replaced_by_expense_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expenses.id", ondelete="RESTRICT"), nullable=True
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    vendor: Mapped[Recipient | None] = relationship()
    payment_account: Mapped[Account] = relationship()
    lines: Mapped[list["ExpenseLine"]] = relationship(
        back_populates="expense",
        cascade="all, delete-orphan",
        order_by="ExpenseLine.line_no.asc()",
    )


class ExpenseLine(Base):
    """Allocation line inside an immediate paid Expense."""

    __tablename__ = "expense_lines"
    __table_args__ = (
        UniqueConstraint("expense_id", "line_no", name="uq_expense_lines_line_no"),
        CheckConstraint("amount > 0", name="positive_expense_line_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    expense_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("expenses.id", ondelete="CASCADE"), nullable=False
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"), nullable=True
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)

    expense: Mapped[Expense] = relationship(back_populates="lines")
    account: Mapped[Account] = relationship()
    location: Mapped[Location | None] = relationship()


class PurchaseReturn(Base):
    """Purchase Return to Vendor with physical stock deduction, serial status, and GL reversal."""

    __tablename__ = "purchase_returns"
    __table_args__ = (
        Index("ix_purchase_returns_branch_date", "branch_id", "return_date"),
        Index("ix_purchase_returns_vendor", "vendor_id"),
        Index("ix_purchase_returns_po", "purchase_order_id"),
        Index("ix_purchase_returns_bill", "vendor_bill_id"),
        CheckConstraint("total_amount >= 0", name="non_negative_purchase_return_total"),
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
    vendor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    purchase_order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_orders.id", ondelete="RESTRICT"),
        nullable=True,
    )
    vendor_bill_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("vendor_bills.id", ondelete="RESTRICT"),
        nullable=True,
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=False
    )
    return_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=PurchaseReturnStatus.POSTED.value,
        server_default="posted",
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

    vendor: Mapped[Recipient] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    vendor_bill: Mapped[VendorBill | None] = relationship()
    location: Mapped[Location] = relationship()
    lines: Mapped[list["PurchaseReturnLine"]] = relationship(
        back_populates="purchase_return",
        cascade="all, delete-orphan",
        order_by="PurchaseReturnLine.line_no.asc()",
    )


class PurchaseReturnLine(EnteredPrice, Base):
    """Returned SKU line linked to outbound StockMovement and optional receipt line."""

    __tablename__ = "purchase_return_lines"
    __table_args__ = (
        UniqueConstraint("purchase_return_id", "line_no", name="uq_purchase_return_lines_no"),
        CheckConstraint("quantity > 0", name="positive_purchase_return_qty"),
        CheckConstraint("return_unit_cost >= 0", name="non_negative_purchase_return_cost"),
        Index("ix_purchase_return_lines_bill_line", "vendor_bill_line_id"),
        *entry_checks("quantity", "entered_unit_price"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    purchase_return_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_returns.id", ondelete="CASCADE"),
        nullable=False,
    )
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    po_receipt_line_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("purchase_order_receipt_lines.id", ondelete="RESTRICT"),
        nullable=True,
    )
    # Bill line this credit belongs to. NULL without a bill, and on returns made before
    # phase 33 when the bill had several possible lines.
    vendor_bill_line_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("vendor_bill_lines.id", ondelete="RESTRICT"),
        nullable=True,
    )
    stock_movement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_movements.id", ondelete="RESTRICT"),
        nullable=False,
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    return_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    inventory_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    # The credit is a typed price, not the returned share of the bill line.
    price_typed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Billed quantity released from the receipt line / PO item by an AP-credit return;
    # restored exactly on reversal.
    billed_qty_released: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    credit_target: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ap", server_default="ap"
    )
    serial_numbers: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )

    purchase_return: Mapped[PurchaseReturn] = relationship(back_populates="lines")
    item: Mapped[InventoryItem] = relationship()
    po_receipt_line: Mapped[PurchaseOrderReceiptLine | None] = relationship()
    stock_movement: Mapped[StockMovement] = relationship()
