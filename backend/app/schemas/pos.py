"""Schemas of the counter: checkout (phase 42), bills on hold (phase 44), returns, exchange and
cancelling (phase 45)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from app.schemas.catalogue import ItemWithStockOut
from app.schemas.sales import (
    CustomerPaymentOut,
    CustomerRefundOut,
    InvoiceLineInput,
    MinPriceOverrideFields,
    SalesInvoiceDetailOut,
    SalesReturnLineInput,
    SalesReturnOut,
)

Taka = Annotated[Decimal, Field(ge=0, lt=10**10, decimal_places=2)]


class CartIn(MinPriceOverrideFields):
    """The bill on the screen. Lines are sent without a price: the price list decides. A typed
    price needs ``sales:price_override``."""

    customer_id: uuid.UUID | None = None  # None = walk-in customer
    location_id: uuid.UUID | None = None
    lines: list[InvoiceLineInput] = Field(min_length=1, max_length=200)
    # Discount on the whole bill, after the discounts of the lines: percent or amount.
    bill_discount_percent: Annotated[
        Decimal | None, Field(ge=0, le=100, max_digits=7, decimal_places=4)
    ] = None
    bill_discount_amount: Taka | None = None

    @model_validator(mode="after")
    def _one_bill_discount(self) -> "CartIn":
        if self.bill_discount_percent is not None and self.bill_discount_amount is not None:
            raise ValueError("Give the discount on the bill as a percentage or as an amount")
        return self


class PriceRequest(CartIn):
    # What the customer will pay later.
    due_amount: Taka = Decimal("0")


class PricedLineOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    unit_price: Decimal  # per typed unit
    subtotal: Decimal
    # Saving of the offer on this product, and its name.
    offer_discount: Decimal
    offer_name: str | None
    # False: the offer allows no other discount.
    extra_discount_allowed: bool
    # For the cashier: "1 more free: ...".
    offer_hint: str | None
    line_discount: Decimal
    bill_discount: Decimal
    total: Decimal


class ApprovalNeedOut(BaseModel):
    kind: Literal["discount", "due", "return", "late", "cancel"]
    message: str


class PricedCartOut(BaseModel):
    lines: list[PricedLineOut]
    subtotal: Decimal
    offer_discount: Decimal
    line_discount: Decimal
    bill_discount: Decimal
    # What the customer pays, with two decimals.
    to_pay: Decimal
    needs_approval: list[ApprovalNeedOut]


class ApprovalRequest(PriceRequest):
    """A second person approves this bill with their own username and password."""

    username: str = Field(min_length=1, max_length=255)
    password: SecretStr = Field(min_length=1, max_length=128)


class ApprovalOut(BaseModel):
    id: uuid.UUID
    approved_by_name: str
    expires_at: datetime


class TenderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_mode_id: uuid.UUID
    amount: Annotated[Taka, Field(gt=0)]
    reference: str | None = Field(default=None, max_length=128)


class CheckoutRequest(PriceRequest):
    """``payments``, ``credit_amount`` and ``due_amount`` together are exactly what the bill
    costs."""

    # Credit of this customer from earlier returns.
    credit_amount: Taka = Decimal("0")
    payments: list[TenderIn] = Field(default_factory=list, max_length=10)
    # Cash handed over, for the change.
    cash_tendered: Taka | None = None
    approval_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=1000)


class ReceiptHeadOut(BaseModel):
    """Top of the paper receipt."""

    branch_name: str
    branch_name_bn: str | None
    address: str | None
    phone: str | None
    vat_bin: str | None
    counter_code: str
    cashier_name: str
    sold_at: datetime


class CheckoutOut(BaseModel):
    invoice: SalesInvoiceDetailOut
    payments: list[CustomerPaymentOut]
    to_pay: Decimal
    due_amount: Decimal
    # Paid with credit of the customer, or with the goods of an exchange.
    credit_used: Decimal = Decimal("0")
    cash_tendered: Decimal | None
    change_due: Decimal
    approved_by_name: str | None
    # None: answered from a request that was saved before phase 44.
    head: ReceiptHeadOut | None = None


# --------------------------------------------------------------------------------- customers


class CounterCustomerIn(BaseModel):
    """A new customer at the counter: no credit limit, price group or terms."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=160)
    phone: str = Field(min_length=6, max_length=48, pattern=r"^[0-9০-৯+()\-. ]+$")


class CounterCustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    phone: str | None


# ------------------------------------------------------------------------------ bills on hold


class HeldLine(InvoiceLineInput):
    # From a scale label: stays a line of its own.
    is_label: bool = False


class HeldCart(BaseModel):
    location_id: uuid.UUID | None = None
    lines: list[HeldLine] = Field(min_length=1, max_length=200)
    bill_discount_percent: Annotated[
        Decimal | None, Field(ge=0, le=100, max_digits=7, decimal_places=4)
    ] = None
    bill_discount_amount: Taka | None = None


class HoldRequest(HeldCart):
    model_config = ConfigDict(str_strip_whitespace=True)

    customer_id: uuid.UUID | None = None
    label: str | None = Field(default=None, max_length=80)


class HeldBillOut(BaseModel):
    id: uuid.UUID
    number: int
    business_date: date
    label: str | None
    customer_name: str | None
    held_by_name: str
    held_at: datetime
    line_count: int
    goods: list[str]  # names of the first products


class RecalledBillOut(BaseModel):
    """The bill again. Prices and stock are those of now."""

    id: uuid.UUID
    number: int
    customer: CounterCustomerOut | None
    cart: HeldCart
    # Products that were deleted meanwhile are missing here.
    items: list[ItemWithStockOut]


# --------------------------------------------------------- returns, exchange and cancelling


class CreditOut(BaseModel):
    available: Decimal


class CounterBillOut(BaseModel):
    """A bill in the list to choose from."""

    id: uuid.UUID
    invoice_number: str
    invoice_date: date
    customer_name: str
    total: Decimal
    balance_due: Decimal
    line_count: int


class BillPaymentOut(BaseModel):
    name: str
    amount: Decimal
    reference: str | None


class CounterBillDetailOut(BaseModel):
    invoice: SalesInvoiceDetailOut
    payments: list[BillPaymentOut]
    days_since: int
    # The last day for returns is over: only somebody with ``sales:return_late`` may approve.
    is_late: bool
    return_days: int | None
    # Why the whole bill cannot be cancelled; None = it can.
    cancel_problem: str | None


class CounterReturnLine(SalesReturnLineInput):
    """Goods that come back. The bill decides the price."""

    @model_validator(mode="after")
    def _no_price(self) -> "CounterReturnLine":
        typed = self.entry.price if self.entry is not None else None
        if self.return_unit_price is not None or typed is not None:
            raise ValueError("Goods come back at the price that was paid for them")
        return self


class ReturnPriceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    invoice_id: uuid.UUID
    lines: list[CounterReturnLine] = Field(min_length=1, max_length=100)
    # Exchange: the goods the customer takes instead. ``customer_id`` is that of the bill.
    new_bill: CartIn | None = None
    # Part of the new bill that the customer pays later.
    due_amount: Taka = Decimal("0")

    @model_validator(mode="after")
    def _makes_sense(self) -> "ReturnPriceRequest":
        ids = [line.sales_invoice_line_id for line in self.lines]
        if len(ids) != len(set(ids)):
            raise ValueError("A line of the bill is there twice")
        if self.new_bill is not None and self.new_bill.customer_id is not None:
            raise ValueError("The new bill is for the customer of the old one")
        if self.new_bill is None and self.due_amount > 0:
            raise ValueError("Without new goods nothing can be paid later")
        return self


class ReturnedLineOut(BaseModel):
    sales_invoice_line_id: uuid.UUID
    amount: Decimal
    # The offer that the goods the customer keeps no longer earn in full.
    lost_offer: str | None


class ReturnPricedOut(BaseModel):
    lines: list[ReturnedLineOut]
    # Value of the goods that come back.
    goods: Decimal
    # Part of it that only lowers what the customer still owes for the old bill.
    settles_due: Decimal
    new_bill: PricedCartOut | None
    # Exactly one of them is above zero, or none.
    to_pay: Decimal
    to_give_back: Decimal
    # Credit is kept for named customers only.
    may_keep_credit: bool
    needs_approval: list[ApprovalNeedOut]


class ReturnApprovalRequest(ReturnPriceRequest):
    username: str = Field(min_length=1, max_length=255)
    password: SecretStr = Field(min_length=1, max_length=128)


class CounterReturnRequest(ReturnPriceRequest):
    """``refunds`` and ``keep_credit`` together are what the customer gets back; ``payments`` and
    ``due_amount`` what the customer pays for an exchange."""

    reason: str = Field(min_length=3, max_length=500)
    refunds: list[TenderIn] = Field(default_factory=list, max_length=10)
    keep_credit: Taka = Decimal("0")
    payments: list[TenderIn] = Field(default_factory=list, max_length=10)
    cash_tendered: Taka | None = None
    approval_id: uuid.UUID | None = None


class CounterReturnOut(BaseModel):
    sales_return: SalesReturnOut
    refunds: list[CustomerRefundOut]
    given_back: Decimal
    kept_credit: Decimal
    # The new bill of an exchange.
    sale: CheckoutOut | None
    approved_by_name: str | None
    head: ReceiptHeadOut


class CancelApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=255)
    password: SecretStr = Field(min_length=1, max_length=128)


class CancelBillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=3, max_length=500)
    approval_id: uuid.UUID | None = None


class CancelledBillOut(BaseModel):
    invoice_number: str
    total: Decimal
    given_back: list[BillPaymentOut]
    credit_back: Decimal
    approved_by_name: str | None
