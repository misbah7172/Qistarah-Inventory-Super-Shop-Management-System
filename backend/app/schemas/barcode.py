"""Barcode registration, resolution, and label reprint schemas."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.catalogue import ItemWithStockOut
from app.schemas.manufacturing import SerialDetailOut


class BarcodeCreateRequest(BaseModel):
    barcode_value: str = Field(min_length=2, max_length=128)
    symbology: str = Field(default="CODE128", pattern=r"^(CODE128|QR|EAN13|OTHER)$")
    entity_type: str = Field(pattern=r"^(item|serial_unit)$")
    item_id: uuid.UUID | None = None
    serial_unit_id: uuid.UUID | None = None


class BarcodeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    barcode_value: str
    symbology: str
    entity_type: str
    item_id: uuid.UUID | None
    serial_unit_id: uuid.UUID | None
    qr_payload: str | None = None
    is_active: bool
    created_at: datetime


class BarcodeResolveRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)


class BarcodeResolveResponse(BaseModel):
    status: str  # "matched" | "unknown"
    barcode_value: str
    entity_type: str | None = None
    symbology: str | None = None
    item: ItemWithStockOut | None = None
    serial: SerialDetailOut | None = None
    shipment: dict[str, Any] | None = None


class ReprintLogRequest(BaseModel):
    barcode_value: str = Field(min_length=1, max_length=128)
    label_size: str = Field(default="50x30mm", max_length=32)
    copies: int = Field(default=1, ge=1, le=100)
    reason: str | None = Field(default=None, max_length=500)
