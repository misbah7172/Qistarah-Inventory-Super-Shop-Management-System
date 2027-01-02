"""Schemas of offers (phase 46)."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.offers import FixedPriceRule, OfferRule

OfferStatus = Literal["running", "planned", "ended", "stopped"]


class OfferCheckRequest(BaseModel):
    """What decides which prices an offer makes."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    rule: OfferRule
    applies_to: Literal["all", "products", "categories"]
    item_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    category_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    # None = every branch.
    branch_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=100)
    for_price_groups: bool = False

    @model_validator(mode="after")
    def _has_goods(self) -> "OfferCheckRequest":
        if (self.applies_to == "products") != bool(self.item_ids):
            raise ValueError("Choose the products of the offer")
        if (self.applies_to == "categories") != bool(self.category_ids):
            raise ValueError("Choose the categories of the offer")
        if self.applies_to == "all" and isinstance(self.rule, FixedPriceRule):
            raise ValueError("One price for every product of the shop is not possible")
        return self


class OfferSaveRequest(OfferCheckRequest):
    name: str = Field(min_length=2, max_length=120)
    name_bn: str | None = Field(default=None, max_length=120)
    starts_on: date
    ends_on: date | None = None
    allow_extra_discount: bool = False
    # "I know that it goes below the minimum price of these products."
    confirm_below_minimum: bool = False

    @model_validator(mode="after")
    def _dates(self) -> "OfferSaveRequest":
        if self.ends_on is not None and self.ends_on < self.starts_on:
            raise ValueError("The last day is before the first day")
        return self


class OfferActiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool
    confirm_below_minimum: bool = False


class BelowMinimumOut(BaseModel):
    """A product that the offer can sell below its minimum price."""

    item_id: uuid.UUID
    sku: str
    name: str
    unit: str
    branch_name: str | None  # None = price of the head office
    price: Decimal
    offer_price: Decimal
    min_price: Decimal | None  # null without costs:read


class OfferCheckOut(BaseModel):
    product_count: int
    below_minimum_count: int  # products
    below_minimum: list[BelowMinimumOut]  # the first ones


class NamedOut(BaseModel):
    id: uuid.UUID
    name: str


class OfferOut(BaseModel):
    id: uuid.UUID
    name: str
    name_bn: str | None
    rule: OfferRule
    applies_to: str
    items: list[NamedOut]
    categories: list[NamedOut]
    branches: list[NamedOut] | None
    starts_on: date
    ends_on: date | None
    allow_extra_discount: bool
    for_price_groups: bool
    status: OfferStatus
    below_minimum_confirmed: bool
    created_by_name: str
    # Bills that used it and what customers saved, without cancelled bills.
    bill_count: int
    saved_total: Decimal
