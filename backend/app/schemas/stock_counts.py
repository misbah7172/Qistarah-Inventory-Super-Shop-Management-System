"""Stock take. The schemas used while counting (``CountLineOut``, ``CountItemOut``) have no field
for the system quantity; ``Open...`` adds it for a count that is not blind."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.domain.barcodes import MAX_SCAN_LENGTH
from app.domain.enums import StockCountScope, StockCountStatus
from app.schemas.batches import BatchFields, Reason
from app.schemas.catalogue import CatalogueRequest
from app.schemas.units import UnitQuantityIn, UnitQuantityOut

MAX_SAVE_ITEMS = 100
MAX_SAVE_PARTS = 500
MAX_LINES = 20_000


def _real_year(value: datetime) -> datetime:
    if not 2000 <= value.year <= 2099:
        raise ValueError("The year must be between 2000 and 2099")
    return value


PaperTime = Annotated[datetime, AfterValidator(_real_year)]
ItemIds = Annotated[list[uuid.UUID], Field(min_length=1, max_length=MAX_LINES)]


class _Request(CatalogueRequest):
    model_config = ConfigDict(extra="forbid")


class CountStartRequest(_Request):
    location_id: uuid.UUID
    scope_kind: StockCountScope = StockCountScope.ALL
    category_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    is_blind: bool = True
    notes: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _categories(self) -> "CountStartRequest":
        if (self.scope_kind is StockCountScope.CATEGORIES) != bool(self.category_ids):
            raise ValueError("Choose categories only for a count of some categories")
        return self


class CountScanRequest(_Request):
    code: str = Field(min_length=1, max_length=MAX_SCAN_LENGTH)


class CountPartIn(_Request):
    """A quantity at one place, in the base unit or in a pack. 0 means "looked, none there"."""

    quantity: Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4)] | None = None
    entry: UnitQuantityIn | None = None
    batch: BatchFields | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "CountPartIn":
        if (self.quantity is None) == (self.entry is None):
            raise ValueError("Send either 'quantity' or 'entry'")
        return self


class CountItemIn(_Request):
    item_id: uuid.UUID
    # Needed when the item was counted before: another place, or the same goods again.
    mode: Literal["add", "replace"] | None = None
    # Live counting: seconds since the first piece was counted, measured by the device.
    age_seconds: Annotated[Decimal, Field(ge=0, le=86_400)] | None = None
    parts: list[CountPartIn] = Field(min_length=1, max_length=MAX_SAVE_ITEMS)


class CountEntriesRequest(_Request):
    source: Literal["live", "paper"]
    # Paper sheet: when it was counted. Without a time zone they are Dhaka times.
    started_at: PaperTime | None = None
    finished_at: PaperTime | None = None
    items: list[CountItemIn] = Field(min_length=1, max_length=MAX_SAVE_ITEMS)

    @model_validator(mode="after")
    def _check(self) -> "CountEntriesRequest":
        if len({i.item_id for i in self.items}) != len(self.items):
            raise ValueError("The same item is sent twice; put its quantities together")
        if sum(len(i.parts) for i in self.items) > MAX_SAVE_PARTS:
            raise ValueError(f"At most {MAX_SAVE_PARTS} quantities at a time")
        ages = [i.age_seconds for i in self.items]
        if self.source == "paper":
            if self.started_at is None or self.finished_at is None:
                raise ValueError("Enter the start and finish time of the sheet")
            if any(a is not None for a in ages):
                raise ValueError("'age_seconds' is only for live counting")
        elif self.started_at is not None or self.finished_at is not None:
            raise ValueError("Start and finish time are only for a paper sheet")
        elif any(a is None for a in ages):
            raise ValueError("'age_seconds' is required for live counting")
        return self


class CountReasonRequest(_Request):
    reason: Reason


class CountItemsRequest(_Request):
    item_ids: ItemIds
    reason: Reason


class CountApproveRequest(_Request):
    revision: int = Field(ge=0)
    decision_notes: str | None = Field(default=None, max_length=1000)


# ---------------------------------------------------------------------------- counting


class CountProgressOut(BaseModel):
    listed: int = 0
    counted: int = 0
    not_counted: int = 0
    recount: int = 0
    left_out: int = 0


class StockCountOut(BaseModel):
    id: uuid.UUID
    number: str
    status: StockCountStatus
    branch_id: uuid.UUID
    branch_code: str
    location_id: uuid.UUID
    location_code: str
    location_name: str
    scope_kind: StockCountScope
    is_blind: bool
    notes: str | None
    revision: int
    created_by: uuid.UUID
    created_by_username: str
    created_at: datetime
    submitted_by_username: str | None
    submitted_at: datetime | None
    approved_by_username: str | None
    approved_at: datetime | None
    cancelled_by_username: str | None
    cancelled_at: datetime | None
    cancel_reason: str | None
    decision_notes: str | None
    stock_adjustment_id: uuid.UUID | None
    adjustment_code: str | None
    adjustment_status: str | None
    progress: CountProgressOut


class StockCountDetailOut(StockCountOut):
    category_names: list[str]
    # Items with serial numbers here, which are not part of the count.
    serial_items: int
    # The user submitted the count or entered something that is still valid.
    worked_on: bool


class CountLineOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    name_bn: str | None
    category_name: str | None
    unit_of_measure: str
    whole_units_only: bool
    track_batch: bool
    track_expiry: bool
    is_found: bool
    counted_qty: Decimal | None
    counted_at: datetime | None
    needs_recount: bool
    left_out: bool


class OpenCountLineOut(CountLineOut):
    on_hand: Decimal


class CountBatchOut(BaseModel):
    # Null: a batch that is made when the count is approved.
    batch_id: uuid.UUID | None
    batch_no: str
    mfg_date: date | None
    expiry_date: date | None
    is_placeholder: bool = False


class CountUnitOut(BaseModel):
    unit_code: str
    unit_factor: Decimal


class CountEntryOut(BaseModel):
    id: uuid.UUID
    quantity: Decimal
    entry: UnitQuantityOut | None
    batch: CountBatchOut | None
    source: str
    started_at: datetime
    counted_at: datetime
    counted_by_username: str
    is_mine: bool
    voided_at: datetime | None
    void_reason: str | None


class CountItemOut(CountLineOut):
    """One item for the count screen. ``on_list``: it already belongs to the count."""

    on_list: bool
    units: list[CountUnitOut]
    # Batches known here; that a batch is listed does not say that it has stock.
    batches: list[CountBatchOut]
    entries: list[CountEntryOut]


class OpenCountItemOut(CountItemOut):
    on_hand: Decimal


class CountScanOut(BaseModel):
    status: Literal["matched", "unknown", "refused"]
    message: str | None = None
    unit_code: str | None = None
    unit_factor: Decimal | None = None
    quantity: Decimal | None = None
    item: OpenCountItemOut | CountItemOut | None = None


class CountSavedOut(BaseModel):
    lines: list[CountLineOut]


class CountSheetRowOut(BaseModel):
    """One row of the printed sheet; it never has a system quantity."""

    sku: str
    name: str
    name_bn: str | None
    category_name: str | None
    unit_of_measure: str
    tracks_batches: bool
    batches: list[CountBatchOut]


class CountSheetOut(BaseModel):
    number: str
    location_code: str
    location_name: str
    rows: list[CountSheetRowOut]


class CountProblemOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    code: str
    message: str
    # Batches somebody still has to count; ``None found`` enters 0 for them.
    batches: list[CountBatchOut] = Field(default_factory=list)


# ------------------------------------------------------------------------------ review


class ReviewMovementOut(BaseModel):
    created_at: datetime
    movement_type: str
    reference_id: str | None
    quantity_delta: Decimal


class ReviewBatchOut(CountBatchOut):
    expected: Decimal
    counted: Decimal
    difference: Decimal


class ReviewMoveOut(BaseModel):
    from_batch_no: str
    to_batch_no: str
    quantity: Decimal
    later: bool


class ReviewVoidedOut(BaseModel):
    """An entry that was taken back, replaced or sent back."""

    quantity: Decimal
    batch_no: str | None
    counted_by: str
    counted_at: datetime
    voided_by: str
    voided_at: datetime
    reason: str


class ReviewLineOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    name_bn: str | None
    category_name: str | None
    unit_of_measure: str
    is_found: bool
    left_out: bool
    left_out_reason: str | None
    counted: Decimal | None
    expected: Decimal | None
    difference: Decimal | None
    moved_after: Decimal
    moved_after_count: int
    movements: list[ReviewMovementOut]
    in_transit: Decimal
    unit_cost: Decimal | None
    cost_value: Decimal | None
    batches: list[ReviewBatchOut]
    moves: list[ReviewMoveOut]
    counted_by: list[str]
    counted_at: datetime | None
    voided_count: int
    voided: list[ReviewVoidedOut]
    problems: list[str]
    warnings: list[str]


class ReviewTotalsOut(BaseModel):
    differences: int
    losses: int
    gains: int
    batch_changes: int
    moved_after: int
    not_counted: int
    left_out: int
    problems: int
    loss_value: Decimal | None
    gain_value: Decimal | None
    net_value: Decimal | None
    # Stock value of the items nobody counted; it stays as it is.
    uncounted_value: Decimal | None


class ReviewArchivedOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str


class CountReviewOut(BaseModel):
    count: StockCountDetailOut
    totals: ReviewTotalsOut
    # Archived items that still have stock here: they cannot be counted before they are restored.
    archived: list[ReviewArchivedOut]
    # Goods would get a later expiry date, which needs ``stock:batch_correct``.
    needs_batch_correct: bool
    items: list[ReviewLineOut]
    total: int
    page: int
    page_size: int


ReviewFilter = Literal[
    "all", "differences", "loss", "gain", "moved_after", "not_counted", "left_out", "problems",
    "voided",
]
LineFilter = Literal["all", "open", "counted", "recount"]
