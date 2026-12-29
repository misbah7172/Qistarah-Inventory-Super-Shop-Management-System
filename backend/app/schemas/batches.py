"""Batches on document lines, and the batch list, move and correction."""

import unicodedata
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.domain.batches import batch_key, clean_batch_no
from app.domain.enums import BatchStatus

MAX_LINE_BATCHES = 50

# Wide enough for real goods; catches a year typed as 0027 or 20027.
BatchDate = Annotated[date, Field(ge=date(2000, 1, 1), le=date(2099, 12, 31))]
BatchNo = Annotated[str, Field(max_length=200), AfterValidator(clean_batch_no)]
BatchQuantity = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=4)]


def _clean_reason(value: str) -> str:
    text = value.strip()
    if len(text) < 3:
        raise ValueError("Enter a reason of at least 3 characters")
    if any(unicodedata.category(ch) in ("Cc", "Cs") and ch not in "\r\n\t" for ch in text):
        raise ValueError("Control characters are not allowed")
    return text


Reason = Annotated[str, Field(max_length=500), AfterValidator(_clean_reason)]


class BatchFields(BaseModel):
    """An existing batch, or the number and dates of the goods in hand."""

    model_config = ConfigDict(extra="forbid")

    batch_id: uuid.UUID | None = None
    batch_no: BatchNo | None = None
    mfg_date: BatchDate | None = None
    expiry_date: BatchDate | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "BatchFields":
        typed = (self.batch_no, self.mfg_date, self.expiry_date)
        if self.batch_id is not None and any(v is not None for v in typed):
            raise ValueError("Send either 'batch_id' or the number and dates, not both")
        if self.batch_id is None and self.batch_no is None and self.expiry_date is None:
            raise ValueError("Choose a batch, or enter a batch number or an expiry date")
        if self.mfg_date and self.expiry_date and self.expiry_date < self.mfg_date:
            raise ValueError("The expiry date is before the manufacturing date")
        return self


class BatchIn(BatchFields):
    # In the unit of the document line (3 cartons of batch A + 2 of batch B).
    quantity: BatchQuantity


def _no_batch_twice(batches: list[BatchIn]) -> list[BatchIn]:
    seen: set[Any] = set()
    for b in batches:
        key: Any = b.batch_id or (batch_key(b.batch_no) if b.batch_no else b.expiry_date)
        if key in seen:
            raise ValueError("The same batch is entered twice; put the quantities together")
        seen.add(key)
    return batches


BatchList = Annotated[
    list[BatchIn],
    Field(min_length=1, max_length=MAX_LINE_BATCHES),
    AfterValidator(_no_batch_twice),
]


class BatchQuantityOut(BaseModel):
    """Part of a line or movement. ``quantity`` is in base units and always positive."""

    # Null for a new batch of an adjustment that is not approved yet.
    batch_id: uuid.UUID | None = None
    batch_no: str
    mfg_date: date | None = None
    expiry_date: date | None = None
    is_placeholder: bool = False
    quantity: Decimal


class BatchOut(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    batch_no: str
    mfg_date: date | None
    expiry_date: date | None
    is_placeholder: bool


class BatchStockOut(BaseModel):
    """Quantity of one batch at one location."""

    batch_id: uuid.UUID
    batch_no: str
    is_placeholder: bool
    mfg_date: date | None
    expiry_date: date | None
    # Days until the last selling day; below zero = expired.
    days_left: int | None
    status: BatchStatus
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    unit_of_measure: str
    location_id: uuid.UUID
    location_code: str
    location_name: str
    branch_id: uuid.UUID
    branch_code: str
    quantity: Decimal
    stock_value: Decimal | None
    updated_at: datetime


class BatchSummaryOut(BaseModel):
    """Batches with stock in the active branches."""

    expired: int
    soon: int
    near_expiry_days: int


class BatchMoveRequest(BaseModel):
    """Correct which batch the goods are in, at one location. Stock and value do not change."""

    model_config = ConfigDict(extra="forbid")

    location_id: uuid.UUID
    from_batch_id: uuid.UUID
    to: BatchFields
    quantity: BatchQuantity  # base units
    reason: Reason


class BatchMoveOut(BaseModel):
    group_id: uuid.UUID
    from_batch: BatchQuantityOut
    to_batch: BatchQuantityOut


class BatchCorrectRequest(BaseModel):
    """Only the fields that are sent change; null clears a date."""

    model_config = ConfigDict(extra="forbid")

    batch_no: BatchNo | None = None
    mfg_date: BatchDate | None = None
    expiry_date: BatchDate | None = None
    reason: Reason


class BatchTrackingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track_batch: bool
    track_expiry: bool
    reason: Reason
