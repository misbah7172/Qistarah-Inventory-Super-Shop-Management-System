"""Recipient, address, shipment, tracking, label, and return Pydantic schemas."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    RecipientType,
    ReturnCondition,
    ShipmentStatus,
)


class RecipientAddressCreateRequest(BaseModel):
    label: str = Field(default="Primary", min_length=1, max_length=64)
    address_line: str = Field(min_length=3, max_length=500)
    city: str = Field(min_length=1, max_length=96)
    district_state: str | None = Field(default=None, max_length=96)
    postal_code: str | None = Field(default=None, max_length=32)
    country: str = Field(min_length=1, max_length=96)
    is_default: bool = False


class RecipientAddressUpdateRequest(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=64)
    address_line: str | None = Field(default=None, min_length=3, max_length=500)
    city: str | None = Field(default=None, min_length=1, max_length=96)
    district_state: str | None = Field(default=None, max_length=96)
    postal_code: str | None = Field(default=None, max_length=32)
    country: str | None = Field(default=None, min_length=1, max_length=96)
    is_default: bool | None = None
    is_archived: bool | None = None


class RecipientAddressOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    recipient_id: uuid.UUID
    label: str
    address_line: str
    city: str
    district_state: str | None
    postal_code: str | None
    country: str
    is_default: bool
    is_archived: bool
    created_at: datetime


class RecipientCreateRequest(BaseModel):
    recipient_type: RecipientType = RecipientType.CUSTOMER
    name: str = Field(min_length=1, max_length=160)
    company_name: str | None = Field(default=None, max_length=160)
    contact_person: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=48)
    email: str | None = Field(default=None, max_length=255)
    tax_number: str | None = Field(default=None, max_length=64)
    payment_terms_days: int = Field(default=30, ge=0, le=3650)
    credit_limit: Decimal | None = Field(default=None, ge=Decimal("0"))
    # Left out: the system currency.
    default_currency: str | None = Field(default=None, min_length=2, max_length=8)
    # Price group; None = retail. Needs prices:manage.
    price_tier_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=1000)
    initial_address: RecipientAddressCreateRequest | None = None


class RecipientUpdateRequest(BaseModel):
    recipient_type: RecipientType | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    company_name: str | None = Field(default=None, max_length=160)
    contact_person: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=48)
    email: str | None = Field(default=None, max_length=255)
    tax_number: str | None = Field(default=None, max_length=64)
    payment_terms_days: int | None = Field(default=None, ge=0, le=3650)
    credit_limit: Decimal | None = Field(default=None, ge=Decimal("0"))
    default_currency: str | None = Field(default=None, min_length=2, max_length=8)
    price_tier_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=1000)
    is_archived: bool | None = None


class RecipientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    recipient_type: str
    name: str
    company_name: str | None
    contact_person: str | None
    phone: str | None
    email: str | None
    tax_number: str | None = None
    payment_terms_days: int = 30
    credit_limit: Decimal | None = None
    default_currency: str = "BDT"
    price_tier_id: uuid.UUID | None = None
    notes: str | None
    is_archived: bool
    created_at: datetime
    addresses: list[RecipientAddressOut] = Field(default_factory=list)


class ShipmentItemInput(BaseModel):
    item_id: uuid.UUID
    quantity: Decimal = Field(gt=Decimal("0"))
    unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    serial_numbers: list[str] = Field(default_factory=list)
    notes: str | None = Field(default=None, max_length=500)


class ShipmentAddressSnapshotInput(BaseModel):
    recipient_name: str = Field(min_length=1, max_length=160)
    company_name: str | None = Field(default=None, max_length=160)
    contact_person: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=48)
    email: str | None = Field(default=None, max_length=255)
    address_line: str = Field(min_length=3, max_length=500)
    city: str = Field(min_length=1, max_length=96)
    district_state: str | None = Field(default=None, max_length=96)
    postal_code: str | None = Field(default=None, max_length=32)
    country: str = Field(min_length=1, max_length=96)


class ShipmentCreateRequest(BaseModel):
    recipient_id: uuid.UUID | None = None
    address_id: uuid.UUID | None = None
    custom_recipient: ShipmentAddressSnapshotInput | None = None
    source_location_id: uuid.UUID | None = None
    origin_address: str = Field(default="Qistarah Warehouse", max_length=500)
    courier_name: str | None = Field(default=None, max_length=128)
    tracking_number: str | None = Field(default=None, max_length=128)
    shipment_date: date | None = None
    expected_delivery_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    items: list[ShipmentItemInput] = Field(default_factory=list)


class ShipmentUpdateDraftRequest(BaseModel):
    recipient_id: uuid.UUID | None = None
    address_id: uuid.UUID | None = None
    custom_recipient: ShipmentAddressSnapshotInput | None = None
    origin_address: str | None = Field(default=None, max_length=500)
    courier_name: str | None = Field(default=None, max_length=128)
    tracking_number: str | None = Field(default=None, max_length=128)
    shipment_date: date | None = None
    expected_delivery_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    items: list[ShipmentItemInput] | None = None


class ShipmentDispatchRequest(BaseModel):
    courier_name: str | None = Field(default=None, max_length=128)
    tracking_number: str | None = Field(default=None, max_length=128)
    shipment_date: date | None = None
    location: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=500)


class ShipmentStatusUpdateRequest(BaseModel):
    status: ShipmentStatus
    location: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=500)
    actual_delivery_date: date | None = None


class ShipmentTrackingAddRequest(BaseModel):
    location: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=500)


class ShipmentCancelRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ShipmentSerialOut(BaseModel):
    serial_unit_id: uuid.UUID
    serial_number: str
    barcode_value: str | None
    batch_code: str | None
    status: str


class ShipmentItemOut(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    item_type: str
    unit_of_measure: str = "pcs"
    is_serialized: bool
    quantity: Decimal
    unit_cost: Decimal | None = None
    unit_price: Decimal | None = None
    line_total: Decimal | None = None
    notes: str | None
    serials: list[ShipmentSerialOut] = Field(default_factory=list)


class ShipmentTrackingEventOut(BaseModel):
    id: uuid.UUID
    previous_status: str | None
    new_status: str
    location: str | None
    description: str | None
    updated_by: uuid.UUID
    updated_by_username: str
    created_at: datetime


class ShipmentReturnItemInput(BaseModel):
    item_id: uuid.UUID
    serial_number: str | None = None
    quantity: Decimal = Field(default=Decimal("1"), gt=Decimal("0"))
    condition: ReturnCondition
    notes: str | None = Field(default=None, max_length=500)


class ShipmentReturnCreateRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)
    items: list[ShipmentReturnItemInput] = Field(min_length=1)


class ShipmentReturnReleaseRequest(BaseModel):
    action: str = Field(pattern=r"^(release_to_stock|quarantine_defect|scrap)$")
    location_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=500)


class ShipmentReturnItemOut(BaseModel):
    id: uuid.UUID
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    serial_unit_id: uuid.UUID | None
    serial_number: str | None
    quantity: Decimal
    condition: str
    disposition_status: str
    inspected_by: uuid.UUID | None
    inspected_at: datetime | None
    notes: str | None


class ShipmentReturnOut(BaseModel):
    id: uuid.UUID
    shipment_id: uuid.UUID
    return_code: str
    reason: str
    notes: str | None
    processed_by: uuid.UUID
    created_at: datetime
    items: list[ShipmentReturnItemOut] = Field(default_factory=list)


class ShipmentSummaryOut(BaseModel):
    id: uuid.UUID
    shipment_code: str
    recipient_id: uuid.UUID | None
    source_location_id: uuid.UUID
    source_location_code: str
    status: str
    snap_recipient_name: str
    snap_company_name: str | None
    snap_city: str
    snap_country: str
    courier_name: str | None
    tracking_number: str | None
    current_location: str | None
    shipment_date: date | None
    expected_delivery_date: date | None
    actual_delivery_date: date | None
    total_quantity: Decimal
    total_cogs: Decimal | None = None
    total_price: Decimal | None = None
    journal_entry_id: uuid.UUID | None = None
    invoice_id: uuid.UUID | None = None
    created_at: datetime


class ShipmentDetailOut(ShipmentSummaryOut):
    snap_contact_person: str | None
    snap_phone: str | None
    snap_email: str | None
    snap_address_line: str
    snap_district_state: str | None
    snap_postal_code: str | None
    origin_address: str
    notes: str | None
    created_by: uuid.UUID
    confirmed_by: uuid.UUID | None
    confirmed_at: datetime | None
    dispatched_by: uuid.UUID | None
    dispatched_at: datetime | None
    items: list[ShipmentItemOut] = Field(default_factory=list)
    tracking_events: list[ShipmentTrackingEventOut] = Field(default_factory=list)
    returns: list[ShipmentReturnOut] = Field(default_factory=list)


class ShipmentScanResolveResponse(BaseModel):
    scan_kind: str  # "serial_unit" | "item" | "shipment" | "unknown"
    barcode_value: str
    eligible_for_shipment: bool
    message: str
    item_id: uuid.UUID | None = None
    item_sku: str | None = None
    item_name: str | None = None
    item_type: str | None = None
    is_serialized: bool | None = None
    serial_number: str | None = None
    available_quantity: Decimal | None = None
    # Base units one scan stands for: 12 for a carton of 12, the weight on a scale label.
    quantity: Decimal | None = None
    shipment: ShipmentDetailOut | None = None


class ShipmentLabelDataOut(BaseModel):
    company_name: str
    shipment_code: str
    recipient_name: str
    company_name_recipient: str | None
    delivery_address: str
    contact_number: str | None
    courier_name: str | None
    tracking_number: str | None
    shipment_barcode: str
