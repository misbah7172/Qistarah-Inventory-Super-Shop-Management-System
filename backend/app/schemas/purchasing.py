"""Purchase order, receiving, and low-stock reorder Pydantic schemas."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator

from app.schemas.batches import BatchList, BatchQuantityOut
from app.schemas.units import UnitCostIn, UnitCostOut, check_one_form
from app.schemas.vendor_advances import VendorAdvanceCreateRequest, VendorAdvanceOut


class PurchaseOrderItemInput(BaseModel):
    """Either ``entry`` (a pack unit as typed) or the quantity and cost per base unit."""

    item_id: uuid.UUID
    quantity_ordered: Decimal | None = Field(
        default=None, gt=Decimal("0"), max_digits=14, decimal_places=4
    )
    unit_cost: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    entry: UnitCostIn | None = None
    notes: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _one_form(self) -> "PurchaseOrderItemInput":
        check_one_form(self, "quantity_ordered", "unit_cost")
        return self


class PurchaseOrderCreateRequest(BaseModel):
    vendor_id: uuid.UUID | None = None
    supplier_name: str | None = Field(default=None, max_length=160)
    destination_location_id: uuid.UUID | None = None
    expected_date: date | None = None
    supplier_ref: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    submit_immediately: bool = False
    items: list[PurchaseOrderItemInput] = Field(min_length=1)
    # Optional advance paid with the order; requires a saved vendor and submit_immediately.
    advance: VendorAdvanceCreateRequest | None = None


class PurchaseOrderUpdateDraftRequest(BaseModel):
    vendor_id: uuid.UUID | None = None
    supplier_name: str | None = Field(default=None, max_length=160)
    destination_location_id: uuid.UUID | None = None
    expected_date: date | None = None
    supplier_ref: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=1000)
    items: list[PurchaseOrderItemInput] | None = None


class PurchaseOrderReceiveLineInput(BaseModel):
    po_item_id: uuid.UUID
    quantity_received: Decimal | None = Field(
        default=None, gt=Decimal("0"), max_digits=14, decimal_places=4
    )
    unit_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    entry: UnitCostIn | None = None
    serial_numbers: list[str] = Field(default_factory=list)
    # Required for items that track batches or expiry dates; quantities in the unit of the line.
    batches: BatchList | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "PurchaseOrderReceiveLineInput":
        check_one_form(self, "quantity_received", "unit_cost")
        return self


class PurchaseOrderReceiveRequest(BaseModel):
    location_id: uuid.UUID | None = None
    receipt_date: date | None = None
    supplier_invoice_ref: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=500)
    allow_over_receive: bool = False
    over_receive_reason: str | None = Field(default=None, max_length=500)
    lines: list[PurchaseOrderReceiveLineInput] = Field(min_length=1)


class PurchaseOrderCancelRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class PurchaseOrderItemOut(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    item_type: str
    unit_of_measure: str
    whole_units_only: bool = False
    is_serialized: bool = False
    track_batch: bool = False
    track_expiry: bool = False
    quantity_ordered: Decimal
    quantity_received: Decimal
    quantity_remaining: Decimal
    quantity_billed: Decimal = Decimal("0")
    quantity_returned: Decimal = Decimal("0")
    quantity_unbilled: Decimal = Decimal("0")
    unit_cost: Decimal | None
    line_total: Decimal | None
    # As typed, when ordered in a pack unit; the other fields are per base unit.
    entry: UnitCostOut | None = None
    notes: str | None


class PurchaseOrderReceiptLineOut(BaseModel):
    id: uuid.UUID
    po_item_id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    stock_movement_id: uuid.UUID | None = None
    quantity_received: Decimal
    quantity_billed: Decimal = Decimal("0")
    quantity_returned: Decimal = Decimal("0")
    quantity_unbilled: Decimal = Decimal("0")
    quantity_returnable: Decimal = Decimal("0")
    unit_cost: Decimal | None
    line_cost: Decimal | None
    entry: UnitCostOut | None = None
    batches: list[BatchQuantityOut] = Field(default_factory=list)


class PurchaseOrderReceiptOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    receipt_number: str
    location_id: uuid.UUID
    location_code: str
    receipt_date: date
    supplier_invoice_ref: str | None
    notes: str | None
    journal_entry_id: uuid.UUID | None = None
    over_received_approved_by: uuid.UUID | None = None
    over_received_approved_by_username: str | None = None
    over_receive_reason: str | None = None
    received_by: uuid.UUID
    received_by_username: str
    created_at: datetime
    lines: list[PurchaseOrderReceiptLineOut] = Field(default_factory=list)


class PurchaseOrderSummaryOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    po_number: str
    vendor_id: uuid.UUID | None
    supplier_name: str
    destination_location_id: uuid.UUID
    destination_location_code: str
    status: str
    order_date: date | None
    expected_date: date | None
    supplier_ref: str | None
    total_ordered_qty: Decimal
    total_received_qty: Decimal
    total_cost: Decimal | None
    created_at: datetime
    # Settlement position: null without costs:read (the PO total can be derived from it).
    advance_paid: Decimal | None = Decimal("0")
    advance_refunded: Decimal | None = Decimal("0")
    advance_applied: Decimal | None = Decimal("0")
    advance_available: Decimal | None = Decimal("0")
    bills_settled: Decimal | None = Decimal("0")
    amount_due: Decimal | None = Decimal("0")


class PurchaseOrderDetailOut(PurchaseOrderSummaryOut):
    notes: str | None
    created_by: uuid.UUID
    created_by_username: str
    ordered_by: uuid.UUID | None
    ordered_at: datetime | None
    items: list[PurchaseOrderItemOut] = Field(default_factory=list)
    receipts: list[PurchaseOrderReceiptOut] = Field(default_factory=list)
    advances: list[VendorAdvanceOut] = Field(default_factory=list)


class ReorderSuggestionOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    item_type: str
    supplier: str | None
    unit_of_measure: str
    branch_id: uuid.UUID
    branch_code: str
    branch_name: str
    available_loose: Decimal
    on_order: Decimal
    # On the way from another location.
    in_transit: Decimal
    # On draft orders: shown, but not counted as coming.
    in_draft: Decimal
    projected: Decimal
    # Company default; ``reorder_level`` is the one that counts in the branch.
    min_stock_threshold: Decimal
    reorder_level: Decimal
    max_level: Decimal | None
    suggested_order_qty: Decimal
    # The pack the item is bought in; null = the base unit.
    unit_code: str | None
    unit_factor: Decimal | None
    packs: Decimal | None
    # The order would bring stock above the maximum (one pack is too big).
    over_max: bool
    unit_cost: Decimal | None
    estimated_cost: Decimal | None
