"""Schemas for Customers AR, Quotations, Sales Invoices, Customer Payments, Sales Returns."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator

from app.domain.enums import (
    PaymentMethod,
    QuotationStatus,
    ReturnCondition,
    SalesInvoiceStatus,
    SalesReturnStatus,
)
from app.schemas.shipment import RecipientOut
from app.schemas.units import UnitPriceIn, UnitPriceOut, check_one_form


class CustomerSummaryOut(BaseModel):
    recipient: RecipientOut
    open_invoice_count: int
    total_invoiced: Decimal
    total_collected: Decimal
    total_credited: Decimal
    open_ar_balance: Decimal


class SalesLineInput(BaseModel):
    item_id: uuid.UUID
    description: str | None = Field(default=None, max_length=500)
    # Either both per base unit, or ``entry`` (a pack unit as typed).
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"))
    unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    entry: UnitPriceIn | None = None
    discount_percent: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), le=Decimal("100"))
    discount_amount: Decimal | None = Field(default=None, ge=Decimal("0"))

    @model_validator(mode="after")
    def _one_form(self) -> "SalesLineInput":
        check_one_form(self, "quantity", "unit_price")
        return self


class InvoiceLineInput(SalesLineInput):
    serial_numbers: list[str] = Field(default_factory=list)


class QuotationCreateRequest(BaseModel):
    customer_id: uuid.UUID
    location_id: uuid.UUID | None = None
    quote_date: date | None = None
    valid_until: date | None = None
    terms: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[SalesLineInput] = Field(min_length=1, max_length=200)


class QuotationUpdateRequest(BaseModel):
    customer_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    quote_date: date | None = None
    valid_until: date | None = None
    status: QuotationStatus | None = None
    terms: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[SalesLineInput] | None = Field(default=None, min_length=1, max_length=200)


class QuotationConvertRequest(BaseModel):
    location_id: uuid.UUID | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    post_immediately: bool = False
    allow_credit_limit_override: bool = False
    credit_limit_override_reason: str | None = Field(default=None, max_length=500)
    line_serials: dict[int, list[str]] = Field(default_factory=dict)


class QuotationLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    item_type: str
    unit_of_measure: str
    is_serialized: bool = False
    description: str
    quantity: Decimal
    unit_price: Decimal
    discount_percent: Decimal
    discount_amount: Decimal
    line_subtotal: Decimal
    line_total: Decimal
    entry: UnitPriceOut | None = None


class QuotationOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    quotation_number: str
    customer_id: uuid.UUID
    customer_name: str
    location_id: uuid.UUID | None = None
    location_code: str | None = None
    quote_date: date
    valid_until: date | None
    status: QuotationStatus | str
    subtotal: Decimal
    discount_total: Decimal
    total: Decimal
    converted_invoice_id: uuid.UUID | None = None
    terms: str | None = None
    notes: str | None = None
    created_by: uuid.UUID
    created_by_username: str
    created_at: datetime
    lines: list[QuotationLineOut] = Field(default_factory=list)


class SalesInvoiceCreateRequest(BaseModel):
    customer_id: uuid.UUID
    location_id: uuid.UUID | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    post_immediately: bool = False
    allow_credit_limit_override: bool = False
    credit_limit_override_reason: str | None = Field(default=None, max_length=500)
    lines: list[InvoiceLineInput] = Field(min_length=1, max_length=200)


class SalesInvoiceFromShipmentLineOverride(BaseModel):
    shipment_item_id: uuid.UUID
    unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    discount_percent: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), le=Decimal("100"))
    discount_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    description: str | None = Field(default=None, max_length=500)


class SalesInvoiceFromShipmentRequest(BaseModel):
    shipment_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    post_immediately: bool = True
    allow_credit_limit_override: bool = False
    credit_limit_override_reason: str | None = Field(default=None, max_length=500)
    line_overrides: list[SalesInvoiceFromShipmentLineOverride] = Field(default_factory=list)


class SalesInvoiceUpdateDraftRequest(BaseModel):
    customer_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[InvoiceLineInput] | None = Field(default=None, min_length=1, max_length=200)


class SalesInvoicePostRequest(BaseModel):
    allow_credit_limit_override: bool = False
    credit_limit_override_reason: str | None = Field(default=None, max_length=500)


class SalesInvoiceReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class SalesInvoiceLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    item_type: str
    unit_of_measure: str
    is_serialized: bool = False
    shipment_item_id: uuid.UUID | None = None
    stock_movement_id: uuid.UUID | None = None
    description: str
    quantity: Decimal
    quantity_returned: Decimal
    quantity_returnable: Decimal
    unit_price: Decimal
    discount_percent: Decimal
    discount_amount: Decimal
    line_subtotal: Decimal
    line_total: Decimal
    entry: UnitPriceOut | None = None
    cogs_unit_cost: Decimal | None
    cogs_total: Decimal | None
    serial_numbers: list[str] = Field(default_factory=list)


class SalesInvoiceSummaryOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    invoice_number: str
    customer_id: uuid.UUID
    customer_name: str
    quotation_id: uuid.UUID | None = None
    quotation_number: str | None = None
    shipment_id: uuid.UUID | None = None
    shipment_code: str | None = None
    location_id: uuid.UUID
    location_code: str
    invoice_date: date
    due_date: date
    status: SalesInvoiceStatus | str
    subtotal: Decimal
    discount_total: Decimal
    total: Decimal
    amount_paid: Decimal
    amount_credited: Decimal
    balance_due: Decimal
    total_cogs: Decimal | None
    credit_limit_overridden: bool = False
    journal_entry_id: uuid.UUID | None = None
    created_at: datetime


class SalesInvoiceDetailOut(SalesInvoiceSummaryOut):
    credit_limit_approved_by: uuid.UUID | None = None
    credit_limit_override_reason: str | None = None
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
    lines: list[SalesInvoiceLineOut] = Field(default_factory=list)


class CustomerPaymentAllocationInput(BaseModel):
    invoice_id: uuid.UUID
    amount_applied: Decimal = Field(gt=Decimal("0"))


class CustomerPaymentCreateRequest(BaseModel):
    customer_id: uuid.UUID
    payment_date: date | None = None
    deposit_account_id: uuid.UUID | None = None
    payment_method: PaymentMethod = PaymentMethod.BANK_TRANSFER
    reference_number: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    allocations: list[CustomerPaymentAllocationInput] = Field(min_length=1, max_length=100)


class CustomerPaymentReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class CustomerPaymentAllocationOut(BaseModel):
    id: uuid.UUID
    invoice_id: uuid.UUID
    invoice_number: str
    amount_applied: Decimal


class CustomerPaymentOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    payment_number: str
    customer_id: uuid.UUID
    customer_name: str
    payment_date: date
    deposit_account_id: uuid.UUID
    deposit_account_code: str
    deposit_account_name: str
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
    allocations: list[CustomerPaymentAllocationOut] = Field(default_factory=list)


class SalesReturnLineInput(BaseModel):
    sales_invoice_line_id: uuid.UUID
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"))
    # Leave the price out to credit what was invoiced; send one only when the user typed it.
    return_unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    entry: UnitPriceIn | None = None
    condition: ReturnCondition = ReturnCondition.GOOD_CONDITION
    serial_numbers: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _one_form(self) -> "SalesReturnLineInput":
        check_one_form(self, "quantity", "return_unit_price")
        return self


class SalesReturnCreateRequest(BaseModel):
    customer_id: uuid.UUID
    sales_invoice_id: uuid.UUID
    location_id: uuid.UUID | None = None
    return_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)
    lines: list[SalesReturnLineInput] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_lines(self) -> "SalesReturnCreateRequest":
        seen: set[uuid.UUID] = set()
        for ln in self.lines:
            if ln.sales_invoice_line_id in seen:
                raise ValueError("Duplicate sales_invoice_line_id in sales return request")
            seen.add(ln.sales_invoice_line_id)
        return self


class SalesReturnReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class SalesReturnLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    sales_invoice_line_id: uuid.UUID
    stock_movement_id: uuid.UUID | None = None
    condition: str
    unit_of_measure: str = ""
    quantity: Decimal
    return_unit_price: Decimal
    line_total: Decimal
    entry: UnitPriceOut | None = None
    cogs_unit_cost: Decimal | None
    cogs_total: Decimal | None
    serial_numbers: list[str] = Field(default_factory=list)


class SalesReturnOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    return_number: str
    customer_id: uuid.UUID
    customer_name: str
    sales_invoice_id: uuid.UUID
    invoice_number: str
    location_id: uuid.UUID
    location_code: str
    return_date: date
    reason: str
    total_amount: Decimal
    total_cogs_restored: Decimal | None
    total_shrinkage_loss: Decimal | None
    credit_applied_to_invoice: Decimal
    status: SalesReturnStatus | str
    journal_entry_id: uuid.UUID | None = None
    reversal_journal_entry_id: uuid.UUID | None = None
    reversed_by: uuid.UUID | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None
    created_by: uuid.UUID
    created_by_username: str
    created_at: datetime
    lines: list[SalesReturnLineOut] = Field(default_factory=list)


class ReceivablesReconciliationOut(BaseModel):
    ar_gl_balance: Decimal
    open_invoices_balance: Decimal
    unapplied_sales_credits: Decimal
    subledger_ar_balance: Decimal
    ar_variance: Decimal
    is_ar_reconciled: bool
    sni_gl_balance: Decimal | None
    uninvoiced_shipments_cogs: Decimal | None
    sni_variance: Decimal | None
    is_sni_reconciled: bool


class QuickSaleRequest(BaseModel):
    """POS-style checkout: posted invoice + full payment in one atomic step."""

    customer_id: uuid.UUID | None = None  # None -> "Walk-in Customer"
    location_id: uuid.UUID | None = None
    sale_date: date | None = None
    payment_method: PaymentMethod = PaymentMethod.CASH
    deposit_account_id: uuid.UUID | None = None  # default: 1000 Cash for cash, else bank
    amount_tendered: Decimal | None = Field(default=None, ge=Decimal("0"))
    reference_number: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[InvoiceLineInput] = Field(min_length=1, max_length=200)


class QuickSaleOut(BaseModel):
    invoice: SalesInvoiceDetailOut
    payment: CustomerPaymentOut
    amount_tendered: Decimal | None
    change_due: Decimal
