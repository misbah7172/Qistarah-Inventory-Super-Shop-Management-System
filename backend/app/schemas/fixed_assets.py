"""Schemas for ERP Phase 5c fixed assets and depreciation."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from app.domain.enums import (
    DepreciationRunStatus,
    FixedAssetAcquisitionMode,
    FixedAssetStatus,
)

Money = Decimal


class FixedAssetCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, max_length=80)
    tag_number: str | None = Field(default=None, max_length=80)
    location_id: uuid.UUID | None = None
    vendor_id: uuid.UUID | None = None
    asset_account_id: uuid.UUID | None = None
    accumulated_depreciation_account_id: uuid.UUID | None = None
    depreciation_expense_account_id: uuid.UUID | None = None
    acquisition_date: date
    in_service_date: date | None = None
    cost: Money = Field(gt=Decimal("0"), max_digits=14, decimal_places=4)
    salvage_value: Money = Field(default=Decimal("0"), ge=Decimal("0"), max_digits=14)
    useful_life_months: int = Field(gt=0, le=1200)
    # post_journal: Dr asset / Cr offset (bank, opening equity...) now.
    # already_recorded: the cost is already in the GL (e.g. via a vendor bill line).
    acquisition_mode: FixedAssetAcquisitionMode = FixedAssetAcquisitionMode.POST_JOURNAL
    acquisition_offset_account_id: uuid.UUID | None = None
    # Imported assets: depreciation booked before this system and the month it covers.
    opening_accumulated_depreciation: Money = Field(default=Decimal("0"), ge=Decimal("0"))
    opening_depreciated_through: date | None = None


class FixedAssetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    category: str | None = Field(default=None, max_length=80)
    tag_number: str | None = Field(default=None, max_length=80)
    location_id: uuid.UUID | None = None


class FixedAssetDisposeRequest(BaseModel):
    disposal_date: date
    proceeds: Money = Field(default=Decimal("0"), ge=Decimal("0"), max_digits=14)
    proceeds_account_id: uuid.UUID | None = None
    gain_loss_account_id: uuid.UUID | None = None
    notes: str | None = Field(default=None, max_length=500)


class FixedAssetVoidRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class DepreciationRunRequest(BaseModel):
    period_end: date


class DepreciationRunReverseRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class DepreciationEntryOut(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    run_number: str
    asset_id: uuid.UUID
    asset_number: str
    asset_name: str
    period_end: date
    amount: Decimal
    is_reversed: bool


class ScheduleLineOut(BaseModel):
    period_end: date
    amount: Decimal
    accumulated: Decimal
    book_value: Decimal
    status: str  # "opening" | "posted" | "projected"


class FixedAssetOut(BaseModel):
    id: uuid.UUID
    # Branch of the asset (Phase 1); legacy assets without one count as head office.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    asset_number: str
    name: str
    description: str | None = None
    category: str | None = None
    tag_number: str | None = None
    location_id: uuid.UUID | None = None
    location_name: str | None = None
    vendor_id: uuid.UUID | None = None
    vendor_name: str | None = None
    asset_account_id: uuid.UUID
    asset_account_name: str
    accumulated_depreciation_account_id: uuid.UUID
    accumulated_depreciation_account_name: str
    depreciation_expense_account_id: uuid.UUID
    depreciation_expense_account_name: str
    acquisition_date: date
    in_service_date: date
    cost: Decimal
    salvage_value: Decimal
    useful_life_months: int
    method: str
    monthly_depreciation: Decimal
    opening_accumulated_depreciation: Decimal
    opening_depreciated_through: date | None = None
    accumulated_depreciation: Decimal
    book_value: Decimal
    depreciated_through: date | None = None
    status: FixedAssetStatus | str
    acquisition_mode: FixedAssetAcquisitionMode | str
    acquisition_journal_entry_id: uuid.UUID | None = None
    disposal_date: date | None = None
    disposal_proceeds: Decimal | None = None
    disposal_gain_loss: Decimal | None = None
    disposal_journal_entry_id: uuid.UUID | None = None
    disposal_notes: str | None = None
    void_reason: str | None = None
    created_at: datetime
    entries: list[DepreciationEntryOut] = Field(default_factory=list)


class DepreciationRunOut(BaseModel):
    id: uuid.UUID
    run_number: str
    period_end: date
    total_amount: Decimal
    asset_count: int
    status: DepreciationRunStatus | str
    journal_entry_id: uuid.UUID
    reversal_journal_entry_id: uuid.UUID | None = None
    reversal_reason: str | None = None
    created_by_username: str | None = None
    created_at: datetime
    entries: list[DepreciationEntryOut] = Field(default_factory=list)


class DepreciationPreviewLine(BaseModel):
    asset_id: uuid.UUID
    asset_number: str
    asset_name: str
    period_end: date
    amount: Decimal


class DepreciationPreviewOut(BaseModel):
    period_end: date
    total_amount: Decimal
    lines: list[DepreciationPreviewLine]
