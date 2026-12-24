"""BOM, factory module composition, and loose-vs-embedded reporting schemas."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class BomLineInput(BaseModel):
    child_item_id: uuid.UUID
    quantity_per_unit: Decimal = Field(gt=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class BomCreateRequest(BaseModel):
    output_item_id: uuid.UUID
    lines: list[BomLineInput] = Field(min_length=1)
    notes: str | None = Field(default=None, max_length=1000)
    activate: bool = True


class BomLineOut(BaseModel):
    id: uuid.UUID
    child_item_id: uuid.UUID
    child_sku: str
    child_name: str
    child_item_type: str
    child_unit_of_measure: str
    quantity_per_unit: Decimal
    child_unit_cost: Decimal | None = Decimal("0")
    line_cost: Decimal | None = Decimal("0")
    notes: str | None


class BomHeaderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    output_item_id: uuid.UUID
    output_sku: str
    output_name: str
    output_item_type: str
    version: int
    is_active: bool
    estimated_unit_cost: Decimal | None = Decimal("0")
    notes: str | None
    created_by: uuid.UUID
    created_at: datetime
    lines: list[BomLineOut]


class BomTreeNodeOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    item_type: str
    unit_of_measure: str
    quantity_per_parent: Decimal
    cumulative_quantity: Decimal
    unit_cost: Decimal | None = Decimal("0")
    line_cost: Decimal | None = Decimal("0")
    is_informational: bool = False
    children: list["BomTreeNodeOut"] = Field(default_factory=list)


class FactoryCompositionLineInput(BaseModel):
    component_item_id: uuid.UUID
    quantity_per_module: Decimal = Field(gt=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class FactoryCompositionSetRequest(BaseModel):
    lines: list[FactoryCompositionLineInput]


class FactoryCompositionLineOut(BaseModel):
    id: uuid.UUID
    factory_module_item_id: uuid.UUID
    component_item_id: uuid.UUID
    component_sku: str
    component_name: str
    component_unit_of_measure: str
    quantity_per_module: Decimal
    notes: str | None


class EmbeddedSourceOut(BaseModel):
    container_item_id: uuid.UUID
    container_sku: str
    container_name: str
    container_type: str
    container_on_hand_qty: Decimal
    embedded_component_qty: Decimal
    is_informational: bool = False


class ComponentAccountingOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    item_type: str
    unit_of_measure: str
    loose_on_hand: Decimal
    loose_available: Decimal
    embedded_in_custom_modules: Decimal
    embedded_in_finished_devices: Decimal
    informational_in_factory_modules: Decimal
    total_accounted: Decimal
    sources: list[EmbeddedSourceOut] = Field(default_factory=list)
