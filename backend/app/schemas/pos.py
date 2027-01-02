"""Schemas of the checkout at a counter (phase 42) and of bills on hold (phase 44)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from app.schemas.catalogue import ItemWithStockOut
from app.schemas.sales import (
    CustomerPaymentOut,
    InvoiceLineInput,
    MinPriceOverrideFields,
    SalesInvoiceDetailOut,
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
    line_discount: Decimal
    bill_discount: Decimal
    total: Decimal


class ApprovalNeedOut(BaseModel):
    kind: Literal["discount", "due"]
    message: str


class PricedCartOut(BaseModel):
    lines: list[PricedLineOut]
    subtotal: Decimal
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
    """``payments`` and ``due_amount`` together are exactly what the bill costs."""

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
