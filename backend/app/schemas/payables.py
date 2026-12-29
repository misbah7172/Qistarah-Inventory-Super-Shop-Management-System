"""Pydantic schemas for Payables, Vendor Bills, Payments, Expenses, and Purchase Returns."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator

from app.domain.enums import (
    ExpenseStatus,
    PaymentMethod,
    PurchaseReturnStatus,
    VendorBillStatus,
)
from app.schemas.batches import BatchList, BatchQuantityOut
from app.schemas.shipment import RecipientOut
from app.schemas.units import UnitPriceIn, UnitPriceOut, check_one_form
from app.schemas.vendor_advances import VendorAdvanceApplicationOut


class VendorSummaryOut(BaseModel):
    recipient: RecipientOut
    open_bill_count: int
    total_billed: Decimal
    total_paid: Decimal
    total_credited: Decimal
    open_ap_balance: Decimal
    open_advance_balance: Decimal = Decimal("0")


class VendorBillLineInput(BaseModel):
    po_receipt_line_id: uuid.UUID | None = None
    po_item_id: uuid.UUID | None = None
    item_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=500)
    # Either both per base unit, or ``entry`` (a pack unit as typed).
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=14, decimal_places=4)
    unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    entry: UnitPriceIn | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "VendorBillLineInput":
        check_one_form(self, "quantity", "unit_price")
        if (self.entry.unit_price if self.entry is not None else self.unit_price) is None:
            raise ValueError("A bill line needs a 'unit_price'")
        return self


class VendorBillCreateRequest(BaseModel):
    vendor_id: uuid.UUID
    purchase_order_id: uuid.UUID | None = None
    vendor_invoice_number: str | None = Field(default=None, max_length=128)
    bill_date: date | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    post_immediately: bool = False
    # When posting a bill linked to a PO, apply that PO's unused vendor advances.
    apply_po_advances: bool = True
    allow_discrepancy_override: bool = False
    discrepancy_override_reason: str | None = Field(default=None, max_length=500)
    lines: list[VendorBillLineInput] = Field(min_length=1, max_length=200)


class VendorBillUpdateDraftRequest(BaseModel):
    vendor_id: uuid.UUID | None = None
    purchase_order_id: uuid.UUID | None = None
    vendor_invoice_number: str | None = Field(default=None, max_length=128)
    bill_date: date | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[VendorBillLineInput] | None = Field(default=None, min_length=1, max_length=200)


class VendorBillPostRequest(BaseModel):
    apply_po_advances: bool = True
    allow_discrepancy_override: bool = False
    discrepancy_override_reason: str | None = Field(default=None, max_length=500)


class VendorBillReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class VendorBillLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    po_receipt_line_id: uuid.UUID | None
    po_item_id: uuid.UUID | None
    item_id: uuid.UUID | None
    item_sku: str | None = None
    item_name: str | None = None
    unit_of_measure: str | None = None
    account_id: uuid.UUID | None
    account_code: str | None = None
    account_name: str | None = None
    description: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal
    entry: UnitPriceOut | None = None
    matched_receipt_qty: Decimal
    unreceived_excess_qty: Decimal
    unreceived_excess_value: Decimal = Decimal("0")
    qty_discrepancy: bool
    price_discrepancy: bool
    expected_unit_cost: Decimal | None
    price_variance_amount: Decimal | None
    inventory_reval_amount: Decimal | None
    ppv_amount: Decimal | None


class VendorBillSummaryOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    bill_number: str
    vendor_id: uuid.UUID
    vendor_name: str
    purchase_order_id: uuid.UUID | None
    po_number: str | None = None
    vendor_invoice_number: str | None
    bill_date: date
    due_date: date
    status: VendorBillStatus | str
    subtotal: Decimal
    total: Decimal
    amount_paid: Decimal
    amount_credited: Decimal
    balance_due: Decimal
    has_discrepancy: bool
    discrepancy_notes: str | None
    journal_entry_id: uuid.UUID | None = None
    created_at: datetime


class VendorBillDetailOut(VendorBillSummaryOut):
    discrepancy_approved_by: uuid.UUID | None = None
    discrepancy_override_reason: str | None = None
    reversal_journal_entry_id: uuid.UUID | None = None
    reversed_by: uuid.UUID | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None
    notes: str | None = None
    created_by: uuid.UUID
    created_by_username: str
    posted_by: uuid.UUID | None = None
    posted_by_username: str | None = None
    posted_at: datetime | None = None
    lines: list[VendorBillLineOut] = Field(default_factory=list)
    advance_applications: list[VendorAdvanceApplicationOut] = Field(default_factory=list)


class VendorPaymentAllocationInput(BaseModel):
    bill_id: uuid.UUID
    amount_applied: Decimal = Field(gt=Decimal("0"))


class VendorPaymentCreateRequest(BaseModel):
    vendor_id: uuid.UUID
    payment_date: date | None = None
    payment_account_id: uuid.UUID | None = None
    payment_method: PaymentMethod = PaymentMethod.BANK_TRANSFER
    reference_number: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    allocations: list[VendorPaymentAllocationInput] = Field(min_length=1, max_length=100)


class VendorPaymentReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class VendorPaymentAllocationOut(BaseModel):
    id: uuid.UUID
    bill_id: uuid.UUID
    bill_number: str
    amount_applied: Decimal


class VendorPaymentOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    payment_number: str
    vendor_id: uuid.UUID
    vendor_name: str
    payment_date: date
    payment_account_id: uuid.UUID
    payment_account_code: str
    payment_account_name: str
    payment_method: str
    reference_number: str | None
    total_amount: Decimal
    status: str
    notes: str | None
    journal_entry_id: uuid.UUID
    reversal_journal_entry_id: uuid.UUID | None = None
    reversed_by: uuid.UUID | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None
    created_by: uuid.UUID
    created_by_username: str
    created_at: datetime
    allocations: list[VendorPaymentAllocationOut] = Field(default_factory=list)


class ExpenseLineInput(BaseModel):
    account_id: uuid.UUID
    location_id: uuid.UUID | None = None
    # Optional: the expense-level description (``notes``) is used when blank.
    description: str | None = Field(default=None, max_length=500)
    amount: Decimal = Field(gt=Decimal("0"))


class ExpenseCreateRequest(BaseModel):
    vendor_id: uuid.UUID | None = None
    payee_name: str | None = Field(default=None, max_length=160)
    expense_date: date | None = None
    payment_account_id: uuid.UUID | None = None
    payment_method: PaymentMethod = PaymentMethod.BANK_TRANSFER
    reference_number: str | None = Field(default=None, max_length=128)
    # Shown in the UI as "Description": what the expense was for.
    notes: str | None = Field(default=None, max_length=4000)
    lines: list[ExpenseLineInput] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_payee(self) -> "ExpenseCreateRequest":
        if self.vendor_id is None and (not self.payee_name or not self.payee_name.strip()):
            raise ValueError("Provide vendor_id or payee_name for expense")
        return self


class ExpenseUpdateRequest(ExpenseCreateRequest):
    """Full new state of a posted expense.

    If only descriptive fields change (payee name, method, reference, description) the expense
    is updated in place. If the vendor, date, payment account or category lines/amounts change,
    the original is reversed and a corrected expense is posted that links back to it.
    """

    edit_reason: str | None = Field(default=None, max_length=500)


class ExpenseReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class ExpenseLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    account_id: uuid.UUID
    account_code: str
    account_name: str
    location_id: uuid.UUID | None = None
    location_code: str | None = None
    description: str
    amount: Decimal


class ExpenseOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    expense_number: str
    vendor_id: uuid.UUID | None
    payee_name: str
    expense_date: date
    payment_account_id: uuid.UUID
    payment_account_code: str
    payment_account_name: str
    payment_method: str
    reference_number: str | None
    total_amount: Decimal
    status: ExpenseStatus | str
    notes: str | None
    journal_entry_id: uuid.UUID
    reversal_journal_entry_id: uuid.UUID | None = None
    reversed_by: uuid.UUID | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None
    replaces_expense_id: uuid.UUID | None = None
    replaces_expense_number: str | None = None
    replaced_by_expense_id: uuid.UUID | None = None
    replaced_by_expense_number: str | None = None
    created_by: uuid.UUID
    created_by_username: str
    created_at: datetime
    lines: list[ExpenseLineOut] = Field(default_factory=list)


class PurchaseReturnLineInput(BaseModel):
    item_id: uuid.UUID
    po_receipt_line_id: uuid.UUID | None = None
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=14, decimal_places=4)
    # Leave the price out to credit what was billed; send one only when the user typed it.
    return_unit_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    entry: UnitPriceIn | None = None
    serial_numbers: list[str] = Field(default_factory=list)
    batches: BatchList | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "PurchaseReturnLineInput":
        check_one_form(self, "quantity", "return_unit_cost")
        return self


class PurchaseReturnCreateRequest(BaseModel):
    vendor_id: uuid.UUID
    purchase_order_id: uuid.UUID | None = None
    vendor_bill_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    return_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)
    lines: list[PurchaseReturnLineInput] = Field(min_length=1, max_length=100)


class PurchaseReturnReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class PurchaseReturnLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    po_receipt_line_id: uuid.UUID | None = None
    vendor_bill_line_id: uuid.UUID | None = None
    stock_movement_id: uuid.UUID
    unit_of_measure: str = ""
    quantity: Decimal
    return_unit_cost: Decimal
    inventory_unit_cost: Decimal | None
    line_total: Decimal
    entry: UnitPriceOut | None = None
    credit_target: str
    serial_numbers: list[str] = Field(default_factory=list)
    batches: list[BatchQuantityOut] = Field(default_factory=list)


class PurchaseReturnOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    return_number: str
    vendor_id: uuid.UUID
    vendor_name: str
    purchase_order_id: uuid.UUID | None = None
    po_number: str | None = None
    vendor_bill_id: uuid.UUID | None = None
    bill_number: str | None = None
    location_id: uuid.UUID
    location_code: str
    return_date: date
    reason: str
    total_amount: Decimal
    status: PurchaseReturnStatus | str
    journal_entry_id: uuid.UUID | None = None
    reversal_journal_entry_id: uuid.UUID | None = None
    reversed_by: uuid.UUID | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None
    created_by: uuid.UUID
    created_by_username: str
    created_at: datetime
    lines: list[PurchaseReturnLineOut] = Field(default_factory=list)


class PayablesReconciliationOut(BaseModel):
    ap_gl_balance: Decimal
    open_bills_balance: Decimal
    unlinked_vendor_ap_credits: Decimal
    subledger_ap_balance: Decimal
    ap_variance: Decimal
    is_ap_reconciled: bool
    grni_gl_balance: Decimal
    unbilled_receipts_value: Decimal
    grni_variance: Decimal
    is_grni_reconciled: bool
    clearing_gl_balance: Decimal = Decimal("0")
    billed_not_received_value: Decimal = Decimal("0")
    clearing_variance: Decimal = Decimal("0")
    is_clearing_reconciled: bool = True
    advances_gl_balance: Decimal = Decimal("0")
    open_advances_balance: Decimal = Decimal("0")
    advances_variance: Decimal = Decimal("0")
    is_advances_reconciled: bool = True
