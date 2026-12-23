"""Vendor advances (prepayments) against purchase orders and their application to bills.

An advance is cash paid to a vendor before the bill exists. It is held in the
``vendor_advance`` control account (1450 Advances to Vendors) until it is applied to a
posted vendor bill (Dr AP / Cr Advances) or refunded by the vendor (Dr Bank / Cr Advances).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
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
from app.domain.enums import VendorAdvanceStatus
from app.models.accounting import utcnow
from app.models.shipment import Recipient


class VendorAdvance(Base):
    __tablename__ = "vendor_advances"
    __table_args__ = (
        Index("ix_vendor_advances_branch_date", "branch_id", "advance_date"),
        CheckConstraint("amount > 0", name="positive_vendor_advance_amount"),
        CheckConstraint("amount_applied >= 0", name="non_negative_vendor_advance_applied"),
        CheckConstraint("amount_refunded >= 0", name="non_negative_vendor_advance_refunded"),
        CheckConstraint(
            "amount_applied + amount_refunded <= amount",
            name="vendor_advance_used_within_amount",
        ),
        Index("ix_vendor_advances_po", "purchase_order_id"),
        Index("ix_vendor_advances_vendor", "vendor_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    advance_number: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    vendor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=False
    )
    purchase_order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("purchase_orders.id", ondelete="RESTRICT"), nullable=False
    )
    advance_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    advance_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    payment_method: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    amount_applied: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    amount_refunded: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=VendorAdvanceStatus.OPEN.value
    )
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False
    )
    # Refund of the unused balance (vendor returned the money).
    refund_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    refund_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    refund_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    refund_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    refunded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    # Reversal (entered in error; only before any application or refund).
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    vendor: Mapped[Recipient] = relationship()
    applications: Mapped[list["VendorAdvanceApplication"]] = relationship(
        back_populates="advance",
        order_by="VendorAdvanceApplication.created_at",
    )


class VendorAdvanceApplication(Base):
    """Part of an advance applied to a posted bill (Dr AP / Cr Advances)."""

    __tablename__ = "vendor_advance_applications"
    __table_args__ = (
        CheckConstraint("amount > 0", name="positive_application_amount"),
        Index("ix_vendor_advance_applications_advance", "advance_id"),
        Index("ix_vendor_advance_applications_bill", "bill_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    advance_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("vendor_advances.id", ondelete="RESTRICT"), nullable=False
    )
    bill_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("vendor_bills.id", ondelete="RESTRICT"), nullable=False
    )
    application_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False
    )
    is_reversed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    advance: Mapped[VendorAdvance] = relationship(back_populates="applications")
