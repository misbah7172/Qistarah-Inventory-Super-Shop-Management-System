"""Schemas for Customers AR, Quotations, Sales Invoices, Customer Payments, Sales Returns."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.enums import (
    PaymentMethod,
    QuotationStatus,
    ReturnCondition,
    SalesInvoiceStatus,
    SalesReturnStatus,
)
from app.schemas.batches import BatchList, BatchQuantityOut
from app.schemas.shipment import RecipientOut
from app.schemas.units import UnitPriceIn, UnitPriceOut, check_one_form


class CustomerSummaryOut(BaseModel):
    recipient: RecipientOut
    open_invoice_count: int
    total_invoiced: Decimal
    total_collected: Decimal
    total_credited: Decimal
    open_ar_balance: Decimal


class MinPriceOverrideFields(BaseModel):
    """Sell below the minimum price (sales:min_price_override, with a reason). Covers the lines
    of this request only; a changed line needs it again."""

    allow_min_price_override: bool = False
    min_price_override_reason: str | None = Field(default=None, max_length=500)


class SalesLineInput(BaseModel):
    item_id: uuid.UUID
    description: str | None = Field(default=None, max_length=500)
    # Either both per base unit, or ``entry`` (a pack unit as typed).
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=14, decimal_places=4)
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
    # Only when the user picked batches; otherwise the earliest expiry is sold first.
    batches: BatchList | None = None


class QuotationCreateRequest(MinPriceOverrideFields):
    customer_id: uuid.UUID
    location_id: uuid.UUID | None = None
    quote_date: date | None = None
    valid_until: date | None = None
    terms: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[SalesLineInput] = Field(min_length=1, max_length=200)


class QuotationUpdateRequest(MinPriceOverrideFields):
    customer_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    quote_date: date | None = None
    valid_until: date | None = None
    status: QuotationStatus | None = None
    terms: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[SalesLineInput] | None = Field(default=None, min_length=1, max_length=200)


class QuotationConvertRequest(MinPriceOverrideFields):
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
    # Lowest allowed price per typed unit when it was last checked (null without costs:read).
    min_price_snapshot: Decimal | None = None
    min_price_overridden: bool = False
    min_price_override_reason: str | None = None
    # Below the minimum and not approved: posting will refuse it.
    below_min_price: bool = False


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
    price_tier_id: uuid.UUID | None = None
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


class SalesInvoiceCreateRequest(MinPriceOverrideFields):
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


class SalesInvoiceFromShipmentRequest(MinPriceOverrideFields):
    shipment_id: uuid.UUID
    customer_id: uuid.UUID | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    post_immediately: bool = True
    allow_credit_limit_override: bool = False
    credit_limit_override_reason: str | None = Field(default=None, max_length=500)
    line_overrides: list[SalesInvoiceFromShipmentLineOverride] = Field(default_factory=list)


class SalesInvoiceUpdateDraftRequest(MinPriceOverrideFields):
    customer_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[InvoiceLineInput] | None = Field(default=None, min_length=1, max_length=200)


class SalesInvoicePostRequest(MinPriceOverrideFields):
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
    # Share of the discount on the whole bill, included in ``discount_amount``.
    bill_discount_amount: Decimal = Decimal("0")
    # Saving of the offer, also included, and the name of the offer.
    offer_discount_amount: Decimal = Decimal("0")
    offer_name: str | None = None
    line_subtotal: Decimal
    line_total: Decimal
    entry: UnitPriceOut | None = None
    # Lowest allowed price per typed unit when it was last checked (null without costs:read).
    min_price_snapshot: Decimal | None = None
    min_price_overridden: bool = False
    min_price_override_reason: str | None = None
    # Below the minimum and not approved: posting will refuse it.
    below_min_price: bool = False
    cogs_unit_cost: Decimal | None
    cogs_total: Decimal | None
    serial_numbers: list[str] = Field(default_factory=list)
    tracks_batches: bool = False
    # Sold batches; on a draft the ones the user picked (none = automatic).
    batches: list[BatchQuantityOut] = Field(default_factory=list)
    # Batches of this line that can still come back.
    batches_returnable: list[BatchQuantityOut] = Field(default_factory=list)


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
    bill_discount_total: Decimal = Decimal("0")
    offer_discount_total: Decimal = Decimal("0")
    total: Decimal
    amount_paid: Decimal
    amount_credited: Decimal
    balance_due: Decimal
    total_cogs: Decimal | None
    credit_limit_overridden: bool = False
    price_tier_id: uuid.UUID | None = None
    # A draft with a line below its minimum price and no approval.
    below_min_price: bool = False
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


def _mode_or_account(request: Any) -> Any:
    """A payment method decides the account; the two ways of paying cannot be mixed."""
    if request.payment_mode_id is not None and (
        request.deposit_account_id is not None or "payment_method" in request.model_fields_set
    ):
        raise ValueError("Send payment_mode_id without deposit_account_id and payment_method")
    return request


class CustomerPaymentAllocationInput(BaseModel):
    invoice_id: uuid.UUID
    amount_applied: Decimal = Field(gt=Decimal("0"))


class CustomerPaymentCreateRequest(BaseModel):
    customer_id: uuid.UUID
    payment_date: date | None = None
    deposit_account_id: uuid.UUID | None = None
    payment_method: PaymentMethod = PaymentMethod.BANK_TRANSFER
    # Instead of an account and ``payment_method``; the transaction id is ``reference_number``.
    payment_mode_id: uuid.UUID | None = None
    reference_number: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    allocations: list[CustomerPaymentAllocationInput] = Field(min_length=1, max_length=100)

    _one_way = model_validator(mode="after")(_mode_or_account)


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
    # Phase 41; the defaults keep older idempotency replays valid.
    payment_mode_id: uuid.UUID | None = None
    payment_mode_name: str | None = None
    charge_amount: Decimal = Decimal("0")
    drawer_session_id: uuid.UUID | None = None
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
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=14, decimal_places=4)
    # Leave the price out to credit what was invoiced; send one only when the user typed it.
    return_unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    entry: UnitPriceIn | None = None
    condition: ReturnCondition = ReturnCondition.GOOD_CONDITION
    serial_numbers: list[str] = Field(default_factory=list)
    batches: BatchList | None = None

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
    batches: list[BatchQuantityOut] = Field(default_factory=list)


class CustomerRefundOut(BaseModel):
    """Money given back for a sales return."""

    id: uuid.UUID
    refund_number: str
    refund_date: date
    payment_mode_id: uuid.UUID
    payment_mode_name: str
    amount: Decimal
    reference_number: str | None
    status: str
    journal_entry_id: uuid.UUID
    reversal_reason: str | None = None


class CustomerRefundRequest(BaseModel):
    """Give back (a part of) the credit of a return."""

    model_config = ConfigDict(extra="forbid")

    payment_mode_id: uuid.UUID
    amount: Decimal = Field(gt=Decimal("0"), max_digits=14, decimal_places=4)
    reference: str | None = Field(default=None, max_length=128)


class CustomerRefundReverseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=3, max_length=500)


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
    # Phase 45; the defaults keep older idempotency replays valid.
    credit_used: Decimal = Decimal("0")
    credit_left: Decimal = Decimal("0")
    exchange_invoice_number: str | None = None
    refunds: list[CustomerRefundOut] = Field(default_factory=list)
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


class QuickSaleRequest(MinPriceOverrideFields):
    """POS-style checkout: posted invoice + full payment in one atomic step."""

    customer_id: uuid.UUID | None = None  # None -> "Walk-in Customer"
    location_id: uuid.UUID | None = None
    sale_date: date | None = None
    payment_method: PaymentMethod = PaymentMethod.CASH
    deposit_account_id: uuid.UUID | None = None  # default: 1000 Cash for cash, else bank
    # Instead of the two fields above; required where the branch has counters.
    payment_mode_id: uuid.UUID | None = None
    amount_tendered: Decimal | None = Field(default=None, ge=Decimal("0"))
    reference_number: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    lines: list[InvoiceLineInput] = Field(min_length=1, max_length=200)

    _one_way = model_validator(mode="after")(_mode_or_account)


class QuickSaleOut(BaseModel):
    invoice: SalesInvoiceDetailOut
    payment: CustomerPaymentOut
    amount_tendered: Decimal | None
    change_due: Decimal
