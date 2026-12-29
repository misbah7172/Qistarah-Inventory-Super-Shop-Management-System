"""Barcode registration, resolution, and label reprint schemas."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.barcodes import MAX_SCAN_LENGTH, BarcodeKind
from app.domain.enums import ItemType
from app.schemas.catalogue import ItemWithStockOut
from app.schemas.manufacturing import SerialDetailOut
from app.schemas.units import ItemUnitOut

MAX_LABEL_TARGETS = 200


class BarcodeCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    barcode_value: str = Field(min_length=2, max_length=128)
    # Left out: chosen from the code (EAN-13, UPC-A, ..., else Code 128).
    symbology: str | None = Field(
        default=None, pattern=r"^(CODE128|QR|EAN13|EAN8|UPCA|ITF14|OTHER)$"
    )
    entity_type: str = Field(pattern=r"^(item|serial_unit)$")
    item_id: uuid.UUID | None = None
    serial_unit_id: uuid.UUID | None = None
    # Item codes only. Pack unit the code is on; left out = one base unit.
    item_unit_id: uuid.UUID | None = None
    # Left out: manufacturer for a valid product number, else internal. "legacy" also accepts a
    # wrong check digit.
    kind: BarcodeKind | None = None
    is_primary: bool = False


class BarcodeUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_primary: Literal[True]


class BarcodeGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_unit_id: uuid.UUID | None = None
    # Also when the unit has a primary code already.
    force_new: bool = False


class BarcodeOut(BaseModel):
    id: uuid.UUID
    barcode_value: str
    symbology: str
    entity_type: str
    item_id: uuid.UUID | None
    serial_unit_id: uuid.UUID | None
    kind: BarcodeKind | None = None
    item_unit_id: uuid.UUID | None = None
    unit_code: str | None = None
    unit_factor: Decimal | None = None
    is_primary: bool = False
    qr_payload: str | None = None
    is_active: bool
    created_at: datetime


class BarcodeResolveRequest(BaseModel):
    code: str = Field(min_length=1, max_length=MAX_SCAN_LENGTH)


class ScanUnitOut(BaseModel):
    unit_code: str
    unit_factor: Decimal
    is_active: bool


class ScanItemOut(BaseModel):
    """The item of a scan for a user without ``items:read``: enough to add a line."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sku: str
    name: str
    name_bn: str | None = None
    item_type: ItemType
    unit_of_measure: str
    whole_units_only: bool
    units: list[ItemUnitOut]
    selling_price: Decimal | None
    is_serialized: bool
    is_archived: bool


class BarcodeResolveResponse(BaseModel):
    # "invalid": a scale label that cannot be used; ``message`` says why.
    status: Literal["matched", "unknown", "invalid"]
    barcode_value: str
    entity_type: str | None = None
    symbology: str | None = None
    item: ItemWithStockOut | ScanItemOut | None = None
    serial: SerialDetailOut | None = None
    shipment: dict[str, Any] | None = None
    source: Literal["barcode", "serial", "sku", "scale"] | None = None
    message: str | None = None
    # Unit the code is on and how many of it one scan means (the weight on a scale label).
    unit: ScanUnitOut | None = None
    quantity: Decimal | None = None
    # Only for scale labels that show a price: per unit, and the amount printed on the label.
    unit_price: Decimal | None = None
    label_total: Decimal | None = None


class LabelTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: uuid.UUID
    item_unit_id: uuid.UUID | None = None


class LabelDataRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: Annotated[list[LabelTarget], Field(min_length=1, max_length=MAX_LABEL_TARGETS)]


class LabelOut(BaseModel):
    item_id: uuid.UUID
    item_unit_id: uuid.UUID | None
    sku: str
    name: str
    name_bn: str | None
    base_unit: str
    # False: sold by weight or measure, the price is per base unit.
    whole_units_only: bool
    unit_code: str
    unit_factor: Decimal
    # Primary code of the item and unit; null when it has none.
    barcode_value: str | None
    symbology: str | None
    # Today's retail price of one unit, VAT included; null = not set.
    price: Decimal | None


class ReprintLogRequest(BaseModel):
    barcode_value: str = Field(min_length=1, max_length=128)
    label_size: str = Field(default="50x30mm", max_length=32)
    copies: int = Field(default=1, ge=1, le=500)
    reason: str | None = Field(default=None, max_length=500)
