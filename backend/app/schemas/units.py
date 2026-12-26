"""Pack units: item unit requests and the ``entry`` object of document lines."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _clean_unit_code(value: str) -> str:
    code = " ".join(value.split()).lower()
    if not code or any(ord(ch) < 32 for ch in code):
        raise ValueError("Enter a unit name such as 'carton'")
    if len(code) > 24:  # lower case can be longer: "İ" becomes two characters
        raise ValueError("A unit name has at most 24 characters")
    return code


UnitCode = Annotated[str, Field(min_length=1, max_length=24), AfterValidator(_clean_unit_code)]
UnitMoney = Annotated[Decimal, Field(ge=0, lt=10**10)]  # numeric(14, 4)
UnitFactor = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=6)]


class ItemUnitCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit_code: UnitCode
    factor_to_base: UnitFactor
    is_purchase_default: bool = False
    is_sale_default: bool = False


class ItemUnitUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    factor_to_base: UnitFactor | None = None
    # Factor the user saw; when it is out of date the change is refused with 409.
    expected_factor: UnitFactor | None = None
    is_purchase_default: bool | None = None
    is_sale_default: bool | None = None
    is_active: bool | None = None


class ItemUnitOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    unit_code: str
    factor_to_base: Decimal
    is_purchase_default: bool
    is_sale_default: bool
    is_active: bool
    created_at: datetime


class UnitQuantityIn(BaseModel):
    """A quantity as typed: 2 cartons. ``unit_factor`` is the factor the user saw; when it is
    out of date the request is refused with 409 instead of posting other quantities."""

    model_config = ConfigDict(extra="forbid")

    unit_code: UnitCode
    unit_factor: UnitFactor | None = None
    quantity: Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=4)]

    @property
    def price(self) -> Decimal | None:
        return None


class UnitPriceIn(UnitQuantityIn):
    # Per typed unit (1,000.00 per carton).
    unit_price: UnitMoney | None = None

    @property
    def price(self) -> Decimal | None:
        return self.unit_price


class UnitCostIn(UnitQuantityIn):
    # Named like the base column, so the cost guards and redaction catch it.
    unit_cost: UnitMoney | None = None

    @property
    def price(self) -> Decimal | None:
        return self.unit_cost


class UnitQuantityOut(BaseModel):
    """What was typed. Send it back unchanged to save the line unchanged."""

    unit_code: str
    unit_factor: Decimal
    quantity: Decimal


class UnitPriceOut(UnitQuantityOut):
    unit_price: Decimal


class UnitCostOut(UnitQuantityOut):
    unit_cost: Decimal | None  # null without costs:read


def check_one_form(line: Any, quantity: str, *others: str) -> None:
    """A line has either ``entry`` or the base fields: a client that reads 12 pieces must not be
    able to send back 12 cartons."""
    if line.entry is None:
        if getattr(line, quantity) is None:
            raise ValueError(f"Send '{quantity}' or 'entry'")
        return
    sent = [
        name
        for name in (quantity, *others)
        if name in line.model_fields_set and getattr(line, name) is not None
    ]
    if sent:
        raise ValueError(f"Send either 'entry' or {', '.join(sent)}, not both")
