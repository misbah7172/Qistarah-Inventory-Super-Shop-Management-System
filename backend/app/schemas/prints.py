"""The paper of a bill or a return: everything that is printed on it, and its prints."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.schemas.units import UnitPriceOut

PaperSize = Literal["receipt", "a4"]
AnyPaper = Literal["receipt", "a4", "unknown"]
PrintLanguage = Literal["en", "bn", "both"]


class PrintKind(StrEnum):
    BILL = "bill"
    RETURN = "return"


class PrintRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paper: PaperSize


class PaperLineOut(BaseModel):
    name: str
    name_bn: str | None
    quantity: Decimal
    unit_of_measure: str
    entry: UnitPriceOut | None
    unit_price: Decimal  # per typed unit
    # Given on this line, without the offer and the discount on the whole bill.
    discount: Decimal
    offer_name: str | None
    offer_name_bn: str | None
    offer_discount: Decimal
    # After both of them.
    amount: Decimal
    serial_numbers: list[str]


class PaperMoneyOut(BaseModel):
    """A payment of the customer, or money given back."""

    name: str
    name_bn: str | None
    amount: Decimal
    reference: str | None
    day: date


class PaperGoodsBackOut(BaseModel):
    return_number: str
    day: date
    amount: Decimal


class PaperBillOut(BaseModel):
    number: str
    due_date: date
    lines: list[PaperLineOut]
    bill_discount: Decimal
    offer_discount: Decimal
    total: Decimal
    # Credit of earlier returns, or the goods of this exchange.
    credit_used: Decimal
    payments: list[PaperMoneyOut]
    cash_tendered: Decimal | None
    change: Decimal | None
    # Goods of this bill that came back since, and what that took off the due amount.
    goods_back: list[PaperGoodsBackOut]
    taken_off: Decimal
    due: Decimal


class PaperReturnLineOut(BaseModel):
    name: str
    name_bn: str | None
    quantity: Decimal
    unit_of_measure: str
    entry: UnitPriceOut | None
    amount: Decimal


class PaperReturnOut(BaseModel):
    number: str
    of_bill: str
    lines: list[PaperReturnLineOut]
    total: Decimal
    # Taken off what was still owed for the old bill.
    taken_off: Decimal
    refunds: list[PaperMoneyOut]
    # Credit for a later bill, as it was when the goods came back.
    kept_credit: Decimal


class PrintOut(BaseModel):
    number: int
    paper: AnyPaper
    printed_by: str | None
    printed_at: datetime


class PaperOut(BaseModel):
    """``bill`` only: a bill. ``goods_back`` only: a return. Both: an exchange."""

    kind: PrintKind
    id: uuid.UUID
    number: str
    language: PrintLanguage
    company_name: str
    company_name_bn: str | None
    logo_id: uuid.UUID | None
    branch_name: str
    branch_name_bn: str | None
    address: str | None
    phone: str | None
    vat_bin: str | None
    # None: made in the office.
    counter_code: str | None
    served_by: str
    made_at: datetime
    day: date
    # None: a walk-in customer.
    customer_name: str | None
    customer_phone: str | None
    customer_address: str | None
    is_cancelled: bool
    bill: PaperBillOut | None
    goods_back: PaperReturnOut | None
    print_count: int
    # After a print: whether that one was a copy. Before: whether the next one will be.
    is_copy: bool
    # When this print was made; None = not printed now.
    printed_at: datetime | None
    # The latest first.
    prints: list[PrintOut]


class PrintableOut(BaseModel):
    kind: PrintKind
    id: uuid.UUID
    number: str
    day: date
    made_at: datetime
    customer_name: str
    total: Decimal
    is_cancelled: bool
    print_count: int
