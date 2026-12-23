"""Disassembly and unit status schemas."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class DisassemblyRecoveryInput(BaseModel):
    recovered_item_id: uuid.UUID
    recovered_serial_number: str | None = None
    quantity: Decimal = Field(gt=Decimal("0"))
    condition: str = Field(pattern=r"^(usable|damaged|scrap|unknown)$")
    notes: str | None = Field(default=None, max_length=500)


class DisassemblyExecuteRequest(BaseModel):
    source_item_id: uuid.UUID
    source_serial_number: str | None = None
    location_id: uuid.UUID | None = None
    quantity: Decimal = Field(default=Decimal("1"), gt=Decimal("0"))
    reason: str = Field(min_length=3, max_length=500)
    recoveries: list[DisassemblyRecoveryInput] = Field(default_factory=list)


class DisassemblyRecoveryOut(BaseModel):
    id: uuid.UUID
    recovered_item_id: uuid.UUID
    recovered_sku: str
    recovered_name: str
    recovered_serial_number: str | None
    quantity: Decimal
    condition: str
    notes: str | None


class DisassemblyRecordOut(BaseModel):
    id: uuid.UUID
    disassembly_code: str
    source_item_id: uuid.UUID
    source_sku: str
    source_name: str
    source_serial_number: str | None
    location_id: uuid.UUID
    location_code: str
    quantity_disassembled: Decimal
    reason: str
    performed_by: uuid.UUID
    created_at: datetime
    recoveries: list[DisassemblyRecoveryOut]


class SerialDefectRequest(BaseModel):
    status: str = Field(pattern=r"^(damaged|scrapped)$")
    reason: str = Field(min_length=3, max_length=500)


class SerialDefectByNumberRequest(SerialDefectRequest):
    serial_number: str = Field(min_length=1, max_length=64)
