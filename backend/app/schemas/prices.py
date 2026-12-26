"""Price list schemas. All prices are per unit, VAT-inclusive, in the system currency."""

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from app.schemas.catalogue import CatalogueRequest, Price, _clean_optional, _clean_required
from app.schemas.units import UnitCode

MAX_BULK_ROWS = 500
MAX_IMPORT_ROWS = 5000
MAX_IMPORT_BYTES = 2_000_000

TierName = Annotated[str, BeforeValidator(_clean_required), Field(max_length=64)]
OptionalTierName = Annotated[
    Annotated[str, Field(max_length=64)] | None, BeforeValidator(_clean_optional)
]


def _clean_tier_code(value: str) -> str:
    code = value.strip().lower()
    if re.fullmatch(r"[a-z0-9_]{1,32}", code) is None:
        raise ValueError("Use only letters, digits and _ (up to 32)")
    return code


class PriceTierCreateRequest(CatalogueRequest):
    model_config = ConfigDict(extra="forbid")

    code: Annotated[str, AfterValidator(_clean_tier_code)]
    name: TierName
    name_bn: OptionalTierName = None
    sort_order: int = Field(default=100, ge=0, le=10000)


class PriceTierUpdateRequest(CatalogueRequest):
    model_config = ConfigDict(extra="forbid")

    name: TierName | None = None
    name_bn: OptionalTierName = None
    sort_order: int | None = Field(default=None, ge=0, le=10000)
    is_active: bool | None = None


class PriceTierOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    name_bn: str | None
    is_system: bool
    is_active: bool
    sort_order: int


class PriceRowInput(CatalogueRequest):
    """New price of one key. ``price`` null ends the price: a branch goes back to the
    head-office price. ``expected_*`` is what the user saw on that start date; when somebody
    changed it since, the request is refused with 409."""

    model_config = ConfigDict(extra="forbid")

    item_id: uuid.UUID
    # Null (or the base unit's name) = base unit.
    unit_code: UnitCode | None = None
    tier_id: uuid.UUID
    # Null = head-office price.
    branch_id: uuid.UUID | None = None
    price: Price | None
    min_price: Price | None = None
    # Left out: today.
    effective_from: date | None = None
    expected_price: Decimal | None
    expected_min_price: Decimal | None
    # Pack size the user saw: a price for 12 must not become one for 120.
    expected_unit_factor: Decimal | None = None


class PriceBulkRequest(CatalogueRequest):
    model_config = ConfigDict(extra="forbid")

    rows: list[PriceRowInput] = Field(min_length=1, max_length=MAX_BULK_ROWS)


class PriceConflictOut(BaseModel):
    """A branch price below the head-office minimum: sales there stop until it is changed."""

    branch_code: str
    sku: str
    unit_code: str
    tier_code: str
    price: Decimal
    central_min_price: Decimal | None


class PriceConflictsOut(BaseModel):
    conflicts: list[PriceConflictOut] = Field(default_factory=list)
    # Conflicts in branches the user cannot open.
    other_conflicts: int = 0


class PriceSaveOut(PriceConflictsOut):
    changed: int
    unchanged: int


class PriceImportRequest(CatalogueRequest):
    model_config = ConfigDict(extra="forbid")

    csv_content: str = Field(min_length=1)
    file_name: str | None = Field(default=None, max_length=255)


class PriceImportError(BaseModel):
    row: int
    sku: str
    message: str


class PriceImportChange(BaseModel):
    row: int
    sku: str
    unit_code: str
    # Pack size; null = base unit.
    unit_factor: Decimal | None
    base_unit: str
    tier_code: str
    branch_code: str | None
    effective_from: date
    old_price: Decimal | None
    price: Decimal | None
    old_min_price: Decimal | None
    min_price: Decimal | None


class PriceImportOut(PriceSaveOut):
    rows: int
    errors: list[PriceImportError] = Field(default_factory=list)
    # The first 200.
    changes: list[PriceImportChange] = Field(default_factory=list)


class PriceCellOut(BaseModel):
    """One unit of an item in the price grid, for the chosen tier, branch and day."""

    unit_code: str
    is_base_unit: bool
    unit_factor: Decimal
    is_active: bool
    # Stored for exactly this tier, branch and unit.
    own_price: Decimal | None
    min_price: Decimal | None
    effective_from: date | None
    next_price: Decimal | None
    next_from: date | None
    # What a sale would use, and where it comes from.
    price: Decimal | None
    calculated: bool
    source: Literal["branch", "head_office"] | None
    source_tier_id: uuid.UUID | None
    # What head office charges (branch view).
    central_price: Decimal | None
    # The minimum a sale must reach: the stored one, or the one a blank minimum inherits.
    effective_min_price: Decimal | None


class PriceItemOut(BaseModel):
    item_id: uuid.UUID
    sku: str
    name: str
    name_bn: str | None
    unit_of_measure: str
    price_locked: bool
    # Head office locked this item or the chosen branch.
    branch_prices_locked: bool
    units: list[PriceCellOut]


class PriceHistoryOut(BaseModel):
    id: uuid.UUID
    unit_code: str
    # Pack size the price was made for; null = base unit.
    unit_factor: Decimal | None
    tier_id: uuid.UUID
    tier_name: str
    branch_id: uuid.UUID | None
    branch_code: str | None
    price: Decimal | None
    min_price: Decimal | None
    effective_from: date
    created_by_username: str | None
    updated_at: datetime


class PriceLockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    price_locked: bool


class PriceLockOut(PriceConflictsOut):
    """After unlocking: branch prices that are below the head-office minimum now."""

    item_id: uuid.UUID
    price_locked: bool


class PriceResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)
    # Null = walk-in (retail).
    customer_id: uuid.UUID | None = None
    # Date of the document; left out: today.
    on_date: date | None = None


class ResolvedPriceOut(BaseModel):
    """Price of one unit of an item; ``price`` null = no selling price, the user types one."""

    item_id: uuid.UUID
    unit_code: str
    is_base_unit: bool
    unit_factor: Decimal
    price: Decimal | None
    calculated: bool
    source: Literal["branch", "head_office"] | None
    # Today's minimum (null without costs:read), for whole packs.
    min_price: Decimal | None
    # Packs only: the rate for the part of a pack in a quantity like 1.5.
    min_price_part: Decimal | None
