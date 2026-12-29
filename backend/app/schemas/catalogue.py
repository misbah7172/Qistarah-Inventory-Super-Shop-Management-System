"""Catalogue schemas: categories, brands, locations, inventory items and variants."""

import re
import uuid
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from app.domain.barcodes import MAX_SCALE_CODE
from app.domain.enums import (
    ItemStatus,
    ItemType,
    LocationType,
    NegativeStockPolicy,
    VariantAxis,
)
from app.domain.text import clean_name
from app.schemas.units import ItemUnitOut

HS_CODE_RE = re.compile(r"[A-Z0-9.]{1,16}")


PRICE_LIMIT = Decimal(10) ** 10  # numeric(14, 4)


class CatalogueRequest(BaseModel):
    """Base of the request bodies: PostgreSQL cannot store NUL in text or JSON."""

    @model_validator(mode="before")
    @classmethod
    def _refuse_nul(cls, data: Any) -> Any:
        todo = [data]
        while todo:
            value = todo.pop()
            if isinstance(value, str):
                if "\x00" in value:
                    raise ValueError("Control characters are not allowed")
            elif isinstance(value, dict):
                todo.extend(value.keys())
                todo.extend(value.values())
            elif isinstance(value, list | tuple):
                todo.extend(value)
        return data


def _clean_required(value: Any) -> Any:
    return clean_name(value) if isinstance(value, str) else value


def _clean_optional(value: Any) -> Any:
    """Tidy an optional name; blank means "none"."""
    if not isinstance(value, str):
        return value
    return clean_name(value) if value.strip() else None


def _round_price(value: Decimal) -> Decimal:
    """Round like the database column does, so extra decimals stay accepted."""
    if value < PRICE_LIMIT:
        value = value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if value >= PRICE_LIMIT:
        raise ValueError(f"Must be less than {PRICE_LIMIT:,}")
    return value


def _clean_hs_code(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    code = value.strip().upper()
    if not code:
        return None
    if HS_CODE_RE.fullmatch(code) is None:
        raise ValueError("HS code can only have letters, digits and dots (up to 16)")
    return code


def _clean_sku(value: str) -> str:
    clean = value.strip()
    if not clean:
        raise ValueError("Item Code / SKU cannot be empty")
    if any(ord(ch) < 32 for ch in clean):
        raise ValueError("Item Code / SKU cannot contain control characters")
    return clean


ItemName = Annotated[str, BeforeValidator(_clean_required), Field(max_length=160)]
CategoryName = Annotated[str, BeforeValidator(_clean_required), Field(max_length=96)]
BrandName = Annotated[str, BeforeValidator(_clean_required), Field(max_length=128)]
OptionalItemName = Annotated[
    Annotated[str, Field(max_length=160)] | None, BeforeValidator(_clean_optional)
]
# Prices, costs and stock thresholds: numeric(14, 4).
Price = Annotated[Decimal, Field(ge=0), AfterValidator(_round_price)]
CategoryNameBn = Annotated[
    Annotated[str, Field(max_length=96)] | None, BeforeValidator(_clean_optional)
]
HsCode = Annotated[str | None, BeforeValidator(_clean_hs_code)]
VatRate = Annotated[Decimal, Field(ge=0, le=100, max_digits=7, decimal_places=4)]
ScaleCode = Annotated[int, Field(ge=1, le=MAX_SCALE_CODE)]
Sku = Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_clean_sku)]


class CategoryCreateRequest(CatalogueRequest):
    name: CategoryName
    name_bn: CategoryNameBn = None
    slug: str | None = Field(default=None, max_length=96)
    parent_id: uuid.UUID | None = None


class CategoryUpdateRequest(CatalogueRequest):
    name: CategoryName | None = None
    # Sending null clears the Bangla name / makes the category top-level; leaving out keeps it.
    name_bn: CategoryNameBn = None
    parent_id: uuid.UUID | None = None
    is_active: bool | None = None


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    name_bn: str | None = None
    slug: str
    parent_id: uuid.UUID | None
    is_active: bool
    created_at: datetime


class BrandCreateRequest(CatalogueRequest):
    name: BrandName


class BrandUpdateRequest(CatalogueRequest):
    name: BrandName | None = None
    is_active: bool | None = None


class BrandOut(BaseModel):
    id: uuid.UUID
    name: str
    is_active: bool
    item_count: int = 0


class LocationCreateRequest(CatalogueRequest):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=128)
    location_type: LocationType = LocationType.WAREHOUSE
    parent_id: uuid.UUID | None = None
    # Omitted: inherit the parent's branch, or the active branch for a top-level location.
    branch_id: uuid.UUID | None = None
    inventory_account_id: uuid.UUID | None = None
    description: str | None = None


class LocationUpdateRequest(CatalogueRequest):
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


class ItemBomLineInput(CatalogueRequest):
    child_item_id: uuid.UUID
    quantity_per_unit: Decimal = Field(gt=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class ItemCreateRequest(CatalogueRequest):
    sku: Sku
    name: ItemName
    name_bn: OptionalItemName = None
    item_type: ItemType = ItemType.GOODS
    category_id: uuid.UUID | None = None
    inventory_account_id: uuid.UUID | None = None
    sales_account_id: uuid.UUID | None = None
    cogs_account_id: uuid.UUID | None = None
    expense_account_id: uuid.UUID | None = None
    description: str | None = None
    brand_id: uuid.UUID | None = None
    # Legacy brand name; prefer brand_id. Must agree with brand_id when both are sent.
    brand: str | None = Field(default=None, max_length=128)
    hs_code: HsCode = None
    vat_rate: VatRate = Decimal("0")
    supplier: str | None = Field(default=None, max_length=128)
    part_number: str | None = Field(default=None, max_length=128)
    unit_of_measure: str = Field(default="pcs", min_length=1, max_length=24)
    # Left out: true for pcs, false for other units.
    whole_units_only: bool | None = None
    scale_code: ScaleCode | None = None
    min_stock_threshold: Price = Decimal("0")
    unit_cost: Price = Decimal("0")
    selling_price: Price | None = None
    is_serialized: bool | None = None
    # Only goods without serial numbers. Later: PUT /items/{id}/batch-tracking.
    track_batch: bool = False
    track_expiry: bool = False
    is_recurring: bool = False
    billing_period_months: int | None = Field(default=None, ge=1, le=120)
    attributes: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None
    bom_lines: list[ItemBomLineInput] = Field(default_factory=list)
    bom_notes: str | None = Field(default=None, max_length=1000)


class ItemUpdateRequest(CatalogueRequest):
    name: ItemName | None = None
    name_bn: OptionalItemName = None
    category_id: uuid.UUID | None = None
    inventory_account_id: uuid.UUID | None = None
    sales_account_id: uuid.UUID | None = None
    cogs_account_id: uuid.UUID | None = None
    expense_account_id: uuid.UUID | None = None
    description: str | None = None
    # brand_id: null clears the brand; the legacy "brand" name ignores null.
    brand_id: uuid.UUID | None = None
    brand: str | None = Field(default=None, max_length=128)
    hs_code: HsCode = None
    vat_rate: VatRate | None = None
    supplier: str | None = Field(default=None, max_length=128)
    part_number: str | None = Field(default=None, max_length=128)
    unit_of_measure: str | None = Field(default=None, min_length=1, max_length=24)
    whole_units_only: bool | None = None
    # null clears it; leaving it out keeps it.
    scale_code: ScaleCode | None = None
    min_stock_threshold: Price | None = None
    unit_cost: Price | None = None
    selling_price: Price | None = None
    is_serialized: bool | None = None
    is_recurring: bool | None = None
    billing_period_months: int | None = Field(default=None, ge=1, le=120)
    attributes: dict[str, Any] | None = None
    status: ItemStatus | None = None
    # Legacy flag; must agree with status when both are sent.
    is_archived: bool | None = None
    notes: str | None = None


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sku: str
    name: str
    name_bn: str | None = None
    item_type: ItemType
    category_id: uuid.UUID | None
    category_name: str | None = None
    parent_category_name: str | None = None
    inventory_account_id: uuid.UUID | None = None
    sales_account_id: uuid.UUID | None = None
    cogs_account_id: uuid.UUID | None = None
    expense_account_id: uuid.UUID | None = None
    description: str | None
    brand_id: uuid.UUID | None = None
    brand: str | None
    hs_code: str | None = None
    vat_rate: Decimal = Decimal("0")
    supplier: str | None
    part_number: str | None
    unit_of_measure: str
    whole_units_only: bool = True
    # Number of the item in the weighing scale.
    scale_code: int | None = None
    # Pack units (the base unit is not listed), including switched-off ones.
    units: list[ItemUnitOut] = Field(default_factory=list)
    # Company default; a branch can have its own (see ItemWithStockOut).
    min_stock_threshold: Decimal
    negative_stock_policy: NegativeStockPolicy = NegativeStockPolicy.INHERIT
    unit_cost: Decimal | None
    # Today's head-office retail price per base unit, VAT-inclusive.
    selling_price: Decimal | None = None
    # Head office only: branches cannot set their own prices for this item.
    price_locked: bool = False
    is_serialized: bool
    # Batch number / expiry date are asked for at every receipt.
    track_batch: bool = False
    track_expiry: bool = False
    is_recurring: bool = False
    billing_period_months: int | None = None
    attributes: dict[str, Any]
    status: ItemStatus = ItemStatus.ACTIVE
    is_archived: bool
    image_url: str | None = None
    thumb_url: str | None = None
    variant_group_id: uuid.UUID | None = None
    variant_attributes: dict[str, str] | None = None
    notes: str | None
    created_at: datetime
    updated_at: datetime


class ItemWithStockOut(ItemOut):
    total_on_hand: Decimal = Decimal("0")
    total_reserved: Decimal = Decimal("0")
    # Past the expiry date: part of on hand, not of available.
    total_expired: Decimal = Decimal("0")
    total_available: Decimal = Decimal("0")
    total_on_order: Decimal = Decimal("0")
    total_quarantined: Decimal = Decimal("0")
    total_stock_value: Decimal | None = Decimal("0")
    stock_status: str = "in_stock"
    # Level that counts in the active branch (0 = no alert); null under "All branches".
    effective_reorder_level: Decimal | None = None
    # Branches at or below their reorder level.
    low_branch_count: int = 0
    # Locations with stock below zero.
    negative_location_count: int = 0
    # A sale may take the item below zero (company setting and item policy together).
    negative_stock_allowed: bool = False


class ItemSuggestionsOut(BaseModel):
    brands: list[str]
    suppliers: list[str]


# --------------------------------------------------------------------------------- variants

VariantValue = Annotated[str, BeforeValidator(_clean_required), Field(max_length=40)]
VariantAttributes = Annotated[dict[VariantAxis, VariantValue], Field(min_length=1)]
MAX_NEW_VARIANTS = 100


class VariantAxisInput(CatalogueRequest):
    key: VariantAxis
    values: list[VariantValue] = Field(min_length=1, max_length=20)


class VariantPreviewRequest(CatalogueRequest):
    sku_prefix: Annotated[str, Field(max_length=64)] | None = None
    axes: list[VariantAxisInput] = Field(min_length=1, max_length=len(VariantAxis))
    # Set when the source item itself is one of the variants.
    source_attributes: VariantAttributes | None = None


class VariantPreviewRow(BaseModel):
    attributes: dict[VariantAxis, str]
    sku: str
    name: str
    exists: bool
    existing_item_id: uuid.UUID | None = None


class VariantPreviewOut(BaseModel):
    rows: list[VariantPreviewRow]
    new_count: int


class VariantRowInput(CatalogueRequest):
    attributes: VariantAttributes
    sku: Sku
    name: ItemName
    name_bn: OptionalItemName = None
    # Left out: the source item's price is copied.
    selling_price: Price | None = None
    unit_cost: Price | None = None


class VariantGenerateRequest(CatalogueRequest):
    group_name: OptionalItemName = None
    group_name_bn: OptionalItemName = None
    axes: list[VariantAxisInput] = Field(min_length=1, max_length=len(VariantAxis))
    source_attributes: VariantAttributes | None = None
    variants: list[VariantRowInput] = Field(min_length=1, max_length=MAX_NEW_VARIANTS)


class VariantGroupAxis(BaseModel):
    key: VariantAxis
    values: list[str]


class VariantGroupOut(BaseModel):
    id: uuid.UUID
    name: str
    name_bn: str | None
    attributes: list[VariantGroupAxis]
    members: list[ItemOut] = Field(default_factory=list)


class VariantGenerateOut(BaseModel):
    group: VariantGroupOut
    created: list[ItemOut]


class VariantGroupUpdateRequest(CatalogueRequest):
    name: ItemName | None = None
    name_bn: OptionalItemName = None


class VariantMemberRequest(CatalogueRequest):
    attributes: VariantAttributes
