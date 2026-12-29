"""Schemas for Chart of Accounts, Fiscal Periods, Journal Entries, and Opening Imports."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.domain.enums import (
    AccountSubtype,
    AccountType,
    JournalSourceType,
    JournalStatus,
    NormalBalance,
    OpeningImportType,
    PeriodStatus,
)
from app.schemas.batches import Reason


class AccountCreateRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=160)
    account_type: AccountType
    account_subtype: AccountSubtype
    parent_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=500)


class AccountUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    parent_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    account_type: AccountType
    account_subtype: AccountSubtype
    normal_balance: NormalBalance
    parent_id: uuid.UUID | None
    description: str | None
    current_balance: Decimal
    is_system: bool
    is_active: bool
    # Set for the cash drawer of a counter (phase 41); filled by the account list.
    counter_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class FiscalYearCreateRequest(BaseModel):
    year: int = Field(ge=2000, le=2100)
    start_month: int = Field(default=1, ge=1, le=12)
    name: str | None = Field(default=None, max_length=64)


class AccountingPeriodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    fiscal_year_id: uuid.UUID
    period_number: int
    name: str
    start_date: date
    end_date: date
    status: PeriodStatus
    closed_by: uuid.UUID | None
    closed_at: datetime | None


class FiscalYearOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    start_date: date
    end_date: date
    status: PeriodStatus
    closed_by: uuid.UUID | None
    closed_at: datetime | None
    periods: list[AccountingPeriodOut]


class PeriodActionRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class JournalLineInput(BaseModel):
    account_id: uuid.UUID
    debit: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    credit: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    recipient_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    item_id: uuid.UUID | None = None
    # Branch dimension of the line; ``None`` = the journal header's branch.
    branch_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_single_sided(self) -> "JournalLineInput":
        if (self.debit > 0 and self.credit > 0) or (self.debit == 0 and self.credit == 0):
            raise ValueError(
                "Each journal line must have either a positive debit or a positive credit"
            )
        return self


class JournalEntryCreateRequest(BaseModel):
    entry_date: date
    memo: str = Field(min_length=3, max_length=1000)
    post_immediately: bool = True
    is_opening: bool = False
    source_reference: str | None = Field(default=None, max_length=128)
    lines: list[JournalLineInput] = Field(min_length=2, max_length=200)


class JournalEntryReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class JournalLineOut(BaseModel):
    id: uuid.UUID
    line_no: int
    account_id: uuid.UUID
    account_code: str
    account_name: str
    account_type: str
    recipient_id: uuid.UUID | None
    location_id: uuid.UUID | None
    item_id: uuid.UUID | None
    branch_id: uuid.UUID | None = None
    description: str | None
    debit: Decimal
    credit: Decimal


class JournalEntryOut(BaseModel):
    id: uuid.UUID
    entry_number: str
    entry_date: date
    branch_id: uuid.UUID | None = None
    period_id: uuid.UUID
    period_name: str
    status: JournalStatus | str
    source_type: JournalSourceType | str
    source_id: str
    source_reference: str | None
    reversed_entry_id: uuid.UUID | None
    is_opening: bool
    memo: str
    total_debit: Decimal
    total_credit: Decimal
    created_by: uuid.UUID
    created_by_username: str
    posted_by: uuid.UUID | None = None
    posted_by_username: str | None = None
    posted_at: datetime | None = None
    created_at: datetime
    # Lines of branches outside the request scope are left out (Phase 1 review S4).
    hidden_lines_count: int = 0
    hidden_total: Decimal = Decimal("0")
    lines: list[JournalLineOut]


class AccountLedgerDiscrepancy(BaseModel):
    account_id: uuid.UUID
    account_code: str
    account_name: str
    projected_balance: Decimal
    ledger_balance: Decimal
    difference: Decimal


class BranchLedgerImbalance(BaseModel):
    """A branch whose posted journal lines do not balance (debits != credits)."""

    branch_id: uuid.UUID
    branch_code: str
    total_debits: Decimal
    total_credits: Decimal
    difference: Decimal


class GlReconciliationOut(BaseModel):
    # True only when the ledger balances in total and per branch.
    is_balanced: bool
    total_posted_debits: Decimal
    total_posted_credits: Decimal
    branch_imbalances: list[BranchLedgerImbalance] = Field(default_factory=list)
    accounts_reconciled: bool
    account_discrepancies: list[AccountLedgerDiscrepancy]
    inventory_subledger_value: Decimal
    inventory_gl_balance: Decimal
    inventory_gl_variance: Decimal
    # Cash drawers whose balance is not that of their open session (0 when closed).
    drawer_discrepancies: list[AccountLedgerDiscrepancy] = Field(default_factory=list)


def _refuse_nul(value: str) -> str:
    """PostgreSQL cannot store NUL in text."""
    if "\x00" in value:
        raise ValueError("Control characters are not allowed")
    return value


StorableText = Annotated[str, AfterValidator(_refuse_nul)]
OpeningAmount = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4)]


class CsvImportRequest(BaseModel):
    csv_content: str = Field(min_length=1, max_length=5_000_000)
    file_name: StorableText | None = Field(default=None, max_length=255)


class CsvTextImportRequest(CsvImportRequest):
    # Left out: today in the shop.
    as_of_date: date | None = None
    # How dates like 31/12/2027 are written in the file; without it only 2027-12-31 is accepted.
    date_order: Literal["dmy", "mdy"] | None = None


class ImportProblem(BaseModel):
    """Something wrong (or only unusual) in an import file."""

    # Row number in the spreadsheet; null = the whole file.
    row: int | None = None
    column: str | None = None
    # Product, or account code.
    sku: str | None = None
    value: str | None = None
    message: str


class ImportWarehouseOut(BaseModel):
    warehouse_code: str
    branch_code: str
    rows: int
    value: Decimal


class ImportCheckOut(BaseModel):
    """What an import would do. Nothing was saved."""

    rows: int
    problem_count: int
    # The first 1,000 of each.
    problems: list[ImportProblem]
    warning_count: int
    warnings: list[ImportProblem]
    notes: list[str]
    # A date in the file needs ``date_order``.
    needs_date_order: bool = False
    total_value: Decimal | None = None
    warehouses: list[ImportWarehouseOut] = Field(default_factory=list)


class OpeningImportUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason


class OpeningAccountRowInput(BaseModel):
    account_code: StorableText = Field(min_length=1, max_length=32)
    debit: OpeningAmount = Decimal("0")
    credit: OpeningAmount = Decimal("0")
    description: StorableText | None = Field(default=None, max_length=500)


class OpeningAccountBalanceImportRequest(BaseModel):
    as_of_date: date
    auto_balance_opening_equity: bool = True
    file_name: StorableText | None = Field(default=None, max_length=255)
    csv_content: str | None = Field(default=None, max_length=5_000_000)
    rows: list[OpeningAccountRowInput] = Field(default_factory=list, max_length=20_000)


class OpeningImportBatchOut(BaseModel):
    id: uuid.UUID
    batch_code: str
    import_type: OpeningImportType | str
    file_name: str | None
    as_of_date: date | None
    row_count: int
    total_value: Decimal
    journal_entry_id: uuid.UUID | None
    journal_entry_number: str | None = None
    summary: dict[str, Any]
    imported_by: uuid.UUID
    imported_by_username: str
    created_at: datetime
    # Null: products and barcodes (all branches), or stock of several branches.
    branch_id: uuid.UUID | None = None
    # An opening stock import that was taken back.
    undone_at: datetime | None = None
    undone_by_username: str | None = None
    undo_reason: str | None = None
    undo_journal_entry_id: uuid.UUID | None = None
    undo_journal_entry_number: str | None = None
