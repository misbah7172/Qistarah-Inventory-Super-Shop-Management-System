"""Stock balance, receiving, adjustment, transfer, and movement ledger schemas."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    MovementType,
    StockAdjustmentReason,
    StockAdjustmentStatus,
)
from app.schemas.batches import BatchList, BatchQuantityOut


class BalanceOut(BaseModel):
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    item_type: str
    unit_of_measure: str
    location_id: uuid.UUID
    location_code: str
    location_name: str
    branch_id: uuid.UUID | None = None
    quantity_on_hand: Decimal
    quantity_reserved: Decimal
    # Past the expiry date: part of on hand, not of available.
    quantity_expired: Decimal = Decimal("0")
    quantity_available: Decimal
    quantity_quarantined: Decimal
    quantity_in_transit: Decimal = Decimal("0")
    unit_cost: Decimal | None = Decimal("0")
    stock_value: Decimal | None = Decimal("0")
    updated_at: datetime


class ReceiveStockRequest(BaseModel):
    item_id: uuid.UUID
    location_id: uuid.UUID | None = None
    quantity: Decimal = Field(gt=Decimal("0"), max_digits=14, decimal_places=4)
    unit_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    movement_type: MovementType = MovementType.PURCHASE_RECEIVE
    reference_id: str | None = Field(default=None, max_length=128)
    scanned_barcode: str | None = Field(default=None, max_length=128)
    serial_numbers: list[str] = Field(default_factory=list)
    batches: BatchList | None = None
    reason: str | None = Field(default=None, max_length=500)


class AdjustStockRequest(BaseModel):
    item_id: uuid.UUID
    location_id: uuid.UUID | None = None
    direction: str = Field(pattern=r"^(increase|decrease|defect_scrap)$")
    quantity: Decimal = Field(gt=Decimal("0"), max_digits=14, decimal_places=4)
    reason: str = Field(min_length=3, max_length=500)
    offset_account_id: uuid.UUID | None = None
    scanned_barcode: str | None = Field(default=None, max_length=128)
    serial_numbers: list[str] = Field(default_factory=list)
    batches: BatchList | None = None


class TransferStockRequest(BaseModel):
    item_id: uuid.UUID
    source_location_id: uuid.UUID
    dest_location_id: uuid.UUID
    quantity: Decimal = Field(gt=Decimal("0"), max_digits=14, decimal_places=4)
    serial_numbers: list[str] = Field(default_factory=list)
    batches: BatchList | None = None
    reason: str | None = Field(default=None, max_length=500)


class ReverseMovementRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class StockMovementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    location_id: uuid.UUID
    location_code: str
    branch_id: uuid.UUID | None = None
    quantity_delta: Decimal
    unit_of_measure: str
    unit_cost: Decimal | None = None
    total_cost: Decimal | None = None
    movement_type: str
    source_location_id: uuid.UUID | None
    dest_location_id: uuid.UUID | None
    reference_type: str | None
    reference_id: str | None
    reversed_movement_id: uuid.UUID | None
    scanned_barcode: str | None
    reason: str | None
    performed_by: uuid.UUID
    performed_by_username: str
    created_at: datetime
    # Only for items that track batches or expiry dates.
    batches: list[BatchQuantityOut] = Field(default_factory=list)


class ReconciliationDiscrepancy(BaseModel):
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    unit_of_measure: str
    location_id: uuid.UUID
    location_code: str
    balance_on_hand: Decimal
    ledger_sum: Decimal
    difference: Decimal


class BatchDiscrepancy(BaseModel):
    """``check``: balance (batches do not add up to on hand), entries (a batch is not the sum of
    its entries) or movement (the batches of a movement do not add up to it)."""

    check: str
    item_id: uuid.UUID
    item_sku: str
    location_id: uuid.UUID
    location_code: str
    batch_no: str | None = None
    movement_id: uuid.UUID | None = None
    expected: Decimal
    actual: Decimal


class StockValueCheck(BaseModel):
    """Stock at cost and the inventory accounts of the ledger. Costs are rounded per receipt, so a
    very small difference is normal."""

    stock_value: Decimal
    ledger_value: Decimal
    difference: Decimal


class ReconciliationResponse(BaseModel):
    is_reconciled: bool
    checked_pairs: int
    discrepancies: list[ReconciliationDiscrepancy]
    batch_discrepancies: list[BatchDiscrepancy] = Field(default_factory=list)
    # Only with accounting:read and costs:read. Not part of ``is_reconciled``.
    value: StockValueCheck | None = None


class StockAdjustmentLineCreate(BaseModel):
    item_id: uuid.UUID
    counted_qty: Decimal | None = Field(
        default=None, ge=Decimal("0"), max_digits=14, decimal_places=4
    )
    direction: str | None = Field(
        default=None, pattern=r"^(increase|decrease|defect_scrap)$"
    )
    quantity: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=14, decimal_places=4)
    serial_numbers: list[str] = Field(default_factory=list)
    batches: BatchList | None = None


class StockAdjustmentCreateRequest(BaseModel):
    location_id: uuid.UUID | None = None
    reason_category: StockAdjustmentReason
    reason_notes: str = Field(min_length=5, max_length=500)
    offset_account_id: uuid.UUID | None = None
    lines: list[StockAdjustmentLineCreate] = Field(min_length=1, max_length=100)


class StockAdjustmentReasonOut(BaseModel):
    reason: StockAdjustmentReason
    # The reason cannot be used to add stock.
    decrease_only: bool
    # Where it posts when nobody chooses another account.
    account_id: uuid.UUID | None
    account_code: str | None
    account_name: str | None


class StockAdjustmentApproveRequest(BaseModel):
    decision_notes: str | None = Field(default=None, max_length=500)
    offset_account_id: uuid.UUID | None = None


class StockAdjustmentReverseRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class StockAdjustmentRejectRequest(BaseModel):
    decision_notes: str = Field(min_length=3, max_length=500)


class StockAdjustmentLineOut(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    unit_of_measure: str
    is_serialized: bool
    system_qty_snapshot: Decimal
    counted_qty: Decimal | None
    direction: str
    quantity: Decimal
    unit_cost_snapshot: Decimal | None
    line_cost_impact: Decimal | None
    serial_numbers: list[str]
    tracks_batches: bool = False
    batches: list[BatchQuantityOut] = Field(default_factory=list)
    movement_id: uuid.UUID | None


class StockAdjustmentOut(BaseModel):
    id: uuid.UUID
    reference_code: str
    location_id: uuid.UUID
    location_code: str
    location_name: str
    branch_id: uuid.UUID | None = None
    reason_category: str
    reason_notes: str
    status: StockAdjustmentStatus | str
    total_cost_impact: Decimal | None
    requested_by: uuid.UUID
    requested_by_username: str
    requested_at: datetime
    approved_by: uuid.UUID | None = None
    approved_by_username: str | None = None
    approved_at: datetime | None = None
    rejected_by: uuid.UUID | None = None
    rejected_by_username: str | None = None
    rejected_at: datetime | None = None
    decision_notes: str | None = None
    offset_account_id: uuid.UUID | None = None
    offset_account_code: str | None = None
    offset_account_name: str | None = None
    journal_entry_id: uuid.UUID | None = None
    reversal_journal_entry_id: uuid.UUID | None = None
    reversed_by: uuid.UUID | None = None
    reversed_by_username: str | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None
    # Empty in the list for the adjustment of a stock take; ``line_count`` is always right.
    lines: list[StockAdjustmentLineOut]
    line_count: int = 0
    # Value of the lines that lose stock.
    loss_value: Decimal | None = None
    stock_count_id: uuid.UUID | None = None
    stock_count_number: str | None = None
