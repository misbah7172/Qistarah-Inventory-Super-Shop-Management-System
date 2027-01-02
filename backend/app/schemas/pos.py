"""Schemas of the checkout at a counter (phase 42)."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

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


class CheckoutOut(BaseModel):
    invoice: SalesInvoiceDetailOut
    payments: list[CustomerPaymentOut]
    to_pay: Decimal
    due_amount: Decimal
    cash_tendered: Decimal | None
    change_due: Decimal
    approved_by_name: str | None
