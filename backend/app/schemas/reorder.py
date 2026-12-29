"""Reorder levels per branch, the low-stock list and purchase suggestions."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# numeric(14, 4): more decimals are refused, not rounded.
Quantity = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4)]
PositiveQuantity = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=4)]
MAX_SETTING_ROWS = 500


class LowStockRowOut(BaseModel):
    """An item at or below its reorder level in one branch."""

    item_id: uuid.UUID
    sku: str
    name: str
    unit_of_measure: str
    thumb_url: str | None = None
    branch_id: uuid.UUID
    branch_code: str
    branch_name: str
    on_hand: Decimal
    available: Decimal
    reorder_level: Decimal
    on_order: Decimal
    in_transit: Decimal
    status: Literal["below_zero", "out_of_stock", "low_stock"]


class LowStockSummaryOut(BaseModel):
    # Different items / item and branch pairs that need a reorder.
    items: int
    rows: int
    # Of these pairs: nothing left to sell.
    out_of_stock: int
    # Items with stock below zero somewhere, with or without a reorder level.
    negative: int


class ReorderSettingOut(BaseModel):
    """Reorder settings of an item in one branch. NULL = not set in this branch."""

    item_id: uuid.UUID
    sku: str
    name: str
    unit_of_measure: str
    whole_units_only: bool
    branch_id: uuid.UUID
    branch_code: str
    branch_name: str
    reorder_level: Decimal | None
    reorder_qty: Decimal | None
    max_level: Decimal | None
    default_level: Decimal
    # The company default only counts in a branch that carries the item.
    effective_level: Decimal
    is_carried: bool
    available: Decimal
    updated_at: datetime | None


class ReorderSettingRow(BaseModel):
    """All three empty = back to the company default."""

    model_config = ConfigDict(extra="forbid")

    item_id: uuid.UUID
    reorder_level: Quantity | None = None
    reorder_qty: PositiveQuantity | None = None
    max_level: PositiveQuantity | None = None


class ReorderSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[ReorderSettingRow] = Field(min_length=1, max_length=MAX_SETTING_ROWS)

    @model_validator(mode="after")
    def _one_row_per_item(self) -> "ReorderSettingsRequest":
        if len({row.item_id for row in self.rows}) != len(self.rows):
            raise ValueError("Send each item only once")
        return self


class ReorderSettingsSavedOut(BaseModel):
    changed: int


class ReorderImportOut(BaseModel):
    # Rows of the file; settings that are different now.
    rows: int
    changed: int
