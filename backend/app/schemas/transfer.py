"""Inter-warehouse stock transfer schemas (Dispatch -> In-Transit -> Receive / Shortfall)."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator

from app.schemas.batches import BatchList, BatchQuantityOut
from app.schemas.units import UnitQuantityIn, UnitQuantityOut, check_one_form


class StockTransferLineCreate(BaseModel):
    item_id: uuid.UUID
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=14, decimal_places=4)
    entry: UnitQuantityIn | None = None
    serial_numbers: list[str] = Field(default_factory=list)
    # Only when the user picked batches; an expired batch is sent only when it is picked.
    batches: BatchList | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "StockTransferLineCreate":
        check_one_form(self, "quantity")
        return self


class StockTransferCreateRequest(BaseModel):
    source_location_id: uuid.UUID
    dest_location_id: uuid.UUID
    transfer_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    dispatch_immediately: bool = False
    lines: list[StockTransferLineCreate] = Field(min_length=1, max_length=200)


class StockTransferReceiveLineInput(BaseModel):
    transfer_line_id: uuid.UUID
    quantity_received: Decimal | None = Field(
        default=None, gt=Decimal("0"), max_digits=14, decimal_places=4
    )
    entry: UnitQuantityIn | None = None
    serial_numbers: list[str] = Field(default_factory=list)
    batches: BatchList | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "StockTransferReceiveLineInput":
        check_one_form(self, "quantity_received")
        return self


class StockTransferReceiveRequest(BaseModel):
    received_date: date | None = None
    notes: str | None = Field(default=None, max_length=500)
    lines: list[StockTransferReceiveLineInput] = Field(min_length=1, max_length=200)


class StockTransferShortfallCloseRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class StockTransferCancelRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class StockTransferLineOut(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    unit_of_measure: str
    is_serialized: bool
    quantity_requested: Decimal
    quantity_dispatched: Decimal
    quantity_received: Decimal
    quantity_shortfall: Decimal
    quantity_remaining: Decimal
    entry: UnitQuantityOut | None = None
    unit_cost: Decimal | None
    line_dispatched_value: Decimal | None
    requested_serials: list[str]
    dispatched_serials: list[str]
    received_serials: list[str]
    shortfall_serials: list[str]
    tracks_batches: bool = False
    # Dispatched batches; on a draft the ones the user picked (none = automatic).
    batches: list[BatchQuantityOut] = Field(default_factory=list)
    # Batches on the way, or lost when the shortfall was closed.
    batches_remaining: list[BatchQuantityOut] = Field(default_factory=list)
    dispatch_movement_id: uuid.UUID | None = None


class StockTransferReceiptLineOut(BaseModel):
    id: uuid.UUID
    transfer_line_id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    unit_of_measure: str = ""
    quantity_received: Decimal
    entry: UnitQuantityOut | None = None
    unit_cost: Decimal | None
    received_serials: list[str]
    batches: list[BatchQuantityOut] = Field(default_factory=list)
    stock_movement_id: uuid.UUID | None = None


class StockTransferReceiptOut(BaseModel):
    id: uuid.UUID
    receipt_number: str
    received_date: date
    received_by: uuid.UUID
    received_by_username: str
    notes: str | None = None
    journal_entry_id: uuid.UUID | None = None
    created_at: datetime
    lines: list[StockTransferReceiptLineOut] = Field(default_factory=list)


class StockTransferOut(BaseModel):
    id: uuid.UUID
    transfer_number: str
    source_location_id: uuid.UUID
    source_location_code: str
    source_location_name: str
    dest_location_id: uuid.UUID
    dest_location_code: str
    dest_location_name: str
    source_branch_id: uuid.UUID | None = None
    source_branch_code: str = ""
    source_branch_name: str = ""
    dest_branch_id: uuid.UUID | None = None
    dest_branch_code: str = ""
    dest_branch_name: str = ""
    status: str
    transfer_date: date
    notes: str | None = None
    shortfall_reason: str | None = None
    cancel_reason: str | None = None
    total_dispatched_value: Decimal | None
    total_received_value: Decimal | None
    total_shortfall_value: Decimal | None
    dispatch_journal_entry_id: uuid.UUID | None = None
    shortfall_journal_entry_id: uuid.UUID | None = None
    cancel_journal_entry_id: uuid.UUID | None = None
    created_by: uuid.UUID
    created_by_username: str
    dispatched_by: uuid.UUID | None = None
    dispatched_by_username: str | None = None
    dispatched_at: datetime | None = None
    shortfall_closed_by: uuid.UUID | None = None
    shortfall_closed_by_username: str | None = None
    shortfall_closed_at: datetime | None = None
    cancelled_by: uuid.UUID | None = None
    cancelled_by_username: str | None = None
    cancelled_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    lines: list[StockTransferLineOut] = Field(default_factory=list)
    receipts: list[StockTransferReceiptOut] = Field(default_factory=list)


class TransferDestinationOut(BaseModel):
    """A location an inter-branch transfer may be sent to (any active branch)."""

    id: uuid.UUID
    code: str
    name: str
    location_type: str
    branch_id: uuid.UUID
    branch_code: str
    branch_name: str


class InTransitQtyDiscrepancy(BaseModel):
    item_id: uuid.UUID
    item_sku: str
    location_id: uuid.UUID
    location_code: str
    balance_in_transit: Decimal
    open_transfers_qty: Decimal
    difference: Decimal


class TransferReconciliationOut(BaseModel):
    is_reconciled: bool
    in_transit_gl_balance: Decimal | None
    in_transit_subledger_value: Decimal | None
    gl_variance: Decimal | None
    quantity_discrepancies: list[InTransitQtyDiscrepancy] = Field(default_factory=list)
    # Inter-branch Clearing: consolidated balance (must be 0) and per-branch balances.
    interbranch_clearing_total: Decimal | None = Decimal("0")
    interbranch_clearing_by_branch: dict[str, Decimal] = Field(default_factory=dict)
