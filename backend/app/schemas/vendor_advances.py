"""Vendor advance (purchase order prepayment) request / response schemas."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from app.domain.enums import PaymentMethod


class VendorAdvanceCreateRequest(BaseModel):
    """Pay part (or all) of a purchase order before the vendor bill arrives."""

    amount: Decimal = Field(gt=Decimal("0"))
    advance_date: date | None = None
    payment_account_id: uuid.UUID | None = None
    payment_method: PaymentMethod = PaymentMethod.BANK_TRANSFER
    reference_number: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)


class VendorAdvanceApplyRequest(BaseModel):
    bill_id: uuid.UUID
    # Defaults to the smaller of the advance's available amount and the bill's balance due.
    amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    application_date: date | None = None


class VendorAdvanceRefundRequest(BaseModel):
    """Vendor returned the unused part of the advance."""

    refund_date: date | None = None
    refund_account_id: uuid.UUID | None = None
    reference_number: str | None = Field(default=None, max_length=128)


class VendorAdvanceReverseRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    reversal_date: date | None = None


class VendorAdvanceApplicationReverseRequest(BaseModel):
    reversal_date: date | None = None


class VendorAdvanceApplicationOut(BaseModel):
    id: uuid.UUID
    advance_id: uuid.UUID
    advance_number: str
    bill_id: uuid.UUID
    bill_number: str
    application_date: date
    amount: Decimal
    is_reversed: bool
    journal_entry_id: uuid.UUID
    reversal_journal_entry_id: uuid.UUID | None = None
    created_by_username: str
    created_at: datetime


class VendorAdvanceOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    advance_number: str
    vendor_id: uuid.UUID
    vendor_name: str
    purchase_order_id: uuid.UUID
    po_number: str
    advance_date: date
    payment_account_id: uuid.UUID
    payment_account_name: str
    payment_method: str
    reference_number: str | None
    notes: str | None
    amount: Decimal
    amount_applied: Decimal
    amount_refunded: Decimal
    amount_available: Decimal
    status: str
    journal_entry_id: uuid.UUID
    refund_date: date | None = None
    refund_account_name: str | None = None
    refund_journal_entry_id: uuid.UUID | None = None
    refund_reference: str | None = None
    reversal_journal_entry_id: uuid.UUID | None = None
    reversal_reason: str | None = None
    reversed_at: datetime | None = None
    created_by_username: str
    created_at: datetime
    applications: list[VendorAdvanceApplicationOut] = Field(default_factory=list)


class PurchaseOrderAdvanceTotals(BaseModel):
    """Advance position of one purchase order (reversed advances excluded)."""

    advance_paid: Decimal = Decimal("0")
    advance_refunded: Decimal = Decimal("0")
    advance_applied: Decimal = Decimal("0")
    advance_available: Decimal = Decimal("0")
    # Paid or credited on the PO's posted bills (includes advances applied to them).
    bills_settled: Decimal = Decimal("0")
    # PO total minus everything settled: unused advances + bill payments/credits (never < 0).
    amount_due: Decimal = Decimal("0")
