"""Catalogue schemas: categories, locations, and inventory items."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import ItemType, LocationType


class CategoryCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=96)
    slug: str | None = Field(default=None, max_length=96)
    parent_id: uuid.UUID | None = None


class CategoryUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=96)
    is_active: bool | None = None


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    parent_id: uuid.UUID | None
    is_active: bool
    created_at: datetime


class LocationCreateRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=128)
    location_type: LocationType = LocationType.WAREHOUSE
    parent_id: uuid.UUID | None = None
    # Omitted: inherit the parent's branch, or the active branch for a top-level location.
    branch_id: uuid.UUID | None = None
    inventory_account_id: uuid.UUID | None = None
    description: str | None = None


class LocationUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    location_type: LocationType | None = None
    inventory_account_id: uuid.UUID | None = None
    description: str | None = None
    is_active: bool | None = None


class LocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    location_type: LocationType
    parent_id: uuid.UUID | None
    branch_id: uuid.UUID
    inventory_account_id: uuid.UUID | None = None
    description: str | None
    is_active: bool
    created_at: datetime


class ItemBomLineInput(BaseModel):
    child_item_id: uuid.UUID
    quantity_per_unit: Decimal = Field(gt=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class ItemCreateRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=64)

    @field_validator("sku")
    @classmethod
    def validate_sku(cls, v: str) -> str:
        clean = v.strip()
        if not clean:
            raise ValueError("Item Code / SKU cannot be empty")
        if any(ord(ch) < 32 for ch in clean):
            raise ValueError("Item Code / SKU cannot contain control characters")
        return clean
    name: str = Field(min_length=1, max_length=160)
    item_type: ItemType
    category_id: uuid.UUID | None = None
    inventory_account_id: uuid.UUID | None = None
    sales_account_id: uuid.UUID | None = None
    cogs_account_id: uuid.UUID | None = None
    expense_account_id: uuid.UUID | None = None
    description: str | None = None
    brand: str | None = Field(default=None, max_length=128)
    supplier: str | None = Field(default=None, max_length=128)
    part_number: str | None = Field(default=None, max_length=128)
    unit_of_measure: str = Field(default="pcs", min_length=1, max_length=24)
    min_stock_threshold: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    unit_cost: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    selling_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    is_serialized: bool | None = None
    is_recurring: bool = False
    billing_period_months: int | None = Field(default=None, ge=1, le=120)
    attributes: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None
    bom_lines: list[ItemBomLineInput] = Field(default_factory=list)
    bom_notes: str | None = Field(default=None, max_length=1000)


class ItemUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    category_id: uuid.UUID | None = None
    inventory_account_id: uuid.UUID | None = None
    sales_account_id: uuid.UUID | None = None
    cogs_account_id: uuid.UUID | None = None
    expense_account_id: uuid.UUID | None = None
    description: str | None = None
    brand: str | None = Field(default=None, max_length=128)
    supplier: str | None = Field(default=None, max_length=128)
    part_number: str | None = Field(default=None, max_length=128)
    unit_of_measure: str | None = Field(default=None, min_length=1, max_length=24)
    min_stock_threshold: Decimal | None = Field(default=None, ge=Decimal("0"))
    unit_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    selling_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    is_serialized: bool | None = None
    is_recurring: bool | None = None
    billing_period_months: int | None = Field(default=None, ge=1, le=120)
    attributes: dict[str, Any] | None = None
    is_archived: bool | None = None
    notes: str | None = None


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sku: str
    name: str
    item_type: ItemType
    category_id: uuid.UUID | None
    category_name: str | None = None
    inventory_account_id: uuid.UUID | None = None
    sales_account_id: uuid.UUID | None = None
    cogs_account_id: uuid.UUID | None = None
    expense_account_id: uuid.UUID | None = None
    description: str | None
    brand: str | None
    supplier: str | None
    part_number: str | None
    unit_of_measure: str
    min_stock_threshold: Decimal
    unit_cost: Decimal | None
    selling_price: Decimal | None = None
    is_serialized: bool
    is_recurring: bool = False
    billing_period_months: int | None = None
    attributes: dict[str, Any]
    is_archived: bool
    notes: str | None
    created_at: datetime
    updated_at: datetime


class ItemWithStockOut(ItemOut):
    total_on_hand: Decimal = Decimal("0")
    total_reserved: Decimal = Decimal("0")
    total_available: Decimal = Decimal("0")
    total_on_order: Decimal = Decimal("0")
    total_quarantined: Decimal = Decimal("0")
    total_stock_value: Decimal | None = Decimal("0")
    stock_status: str = "in_stock"


class ItemSuggestionsOut(BaseModel):
    brands: list[str]
    suppliers: list[str]
