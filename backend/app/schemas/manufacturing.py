"""Manufacturing, finished device assembly, and serial tracking schemas."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AssemblyPreviewRequest(BaseModel):
    output_item_id: uuid.UUID
    quantity: int = Field(gt=0, le=10000)
    location_id: uuid.UUID | None = None
    bom_id: uuid.UUID | None = None


class AssemblyRequirementLine(BaseModel):
    child_item_id: uuid.UUID
    child_sku: str
    child_name: str
    child_item_type: str
    unit_of_measure: str
    is_serialized: bool
    quantity_per_unit: Decimal
    required_quantity: Decimal
    available_loose_quantity: Decimal
    remaining_after: Decimal
    shortage_quantity: Decimal
    unit_cost: Decimal = Decimal("0")
    line_cost: Decimal = Decimal("0")
    available_serials: list[str] = Field(default_factory=list)


class AssemblyPreviewResponse(BaseModel):
    output_item_id: uuid.UUID
    output_sku: str
    output_name: str
    output_item_type: str
    bom_id: uuid.UUID
    bom_version: int
    location_id: uuid.UUID
    location_code: str
    quantity: int
    can_execute: bool
    estimated_unit_cost: Decimal | None = Decimal("0")
    estimated_total_cost: Decimal | None = Decimal("0")
    errors: list[str]
    requirements: list[AssemblyRequirementLine]


class AssemblyExecuteRequest(BaseModel):
    output_item_id: uuid.UUID
    quantity: int = Field(gt=0, le=10000)
    location_id: uuid.UUID | None = None
    bom_id: uuid.UUID | None = None
    consumed_serials: dict[uuid.UUID, list[str]] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=1000)


class SerialUnitOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    serial_number: str
    item_id: uuid.UUID
    item_sku: str
    item_name: str
    item_type: str
    batch_id: uuid.UUID | None
    batch_code: str | None
    current_location_id: uuid.UUID | None
    location_code: str | None
    status: str
    barcode_value: str | None = None
    parent_serial_number: str | None = None
    parent_item_sku: str | None = None
    parent_item_name: str | None = None
    root_machine_serial: str | None = None
    root_machine_sku: str | None = None
    root_machine_name: str | None = None
    child_count: int = 0
    notes: str | None
    created_at: datetime


class AssemblyConsumptionOut(BaseModel):
    id: uuid.UUID
    consumed_item_id: uuid.UUID
    consumed_sku: str
    consumed_name: str
    consumed_item_type: str
    quantity_consumed: Decimal
    consumed_serial_id: uuid.UUID | None
    consumed_serial_number: str | None


class AssemblyBatchOut(BaseModel):
    id: uuid.UUID
    batch_code: str
    batch_type: str
    output_item_id: uuid.UUID
    output_sku: str
    output_name: str
    bom_id: uuid.UUID | None
    bom_snapshot: dict[str, Any]
    output_quantity: Decimal
    unit_cost: Decimal | None = None
    total_cost: Decimal | None = None
    location_id: uuid.UUID
    location_code: str
    status: str
    notes: str | None
    performed_by: uuid.UUID
    performed_by_username: str
    created_at: datetime
    consumptions: list[AssemblyConsumptionOut] = Field(default_factory=list)
    output_serials: list[SerialUnitOut] = Field(default_factory=list)


class GenealogyChildNode(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    item_type: str
    quantity: Decimal
    serial_number: str | None = None
    status: str | None = None
    children: list["GenealogyChildNode"] = Field(default_factory=list)


class SerialParentRef(BaseModel):
    serial_number: str
    item_sku: str
    item_name: str
    item_type: str
    status: str


class SerialDetailOut(SerialUnitOut):
    parent_serials: list[str] = Field(default_factory=list)
    parent_chain: list[SerialParentRef] = Field(default_factory=list)
    child_tree: list[GenealogyChildNode] = Field(default_factory=list)
    shipment_history: list[dict[str, Any]] = Field(default_factory=list)
