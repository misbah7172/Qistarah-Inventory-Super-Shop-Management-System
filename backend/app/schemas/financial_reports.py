"""ERP Phase 6 report outputs: financial statements, aging and sales/purchase analysis."""

import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class ReportBranchScope(BaseModel):
    """Which branches a report covers (Phase 1): one branch, the user's allowed set, or all."""

    mode: str  # branch | branches | all
    branch_ids: list[uuid.UUID] = Field(default_factory=list)
    branch_codes: list[str] = Field(default_factory=list)
    label: str = ""


class StatementLine(BaseModel):
    account_id: uuid.UUID | None = None
    code: str | None = None
    name: str
    account_subtype: str | None = None
    amount: Decimal


class StatementSection(BaseModel):
    key: str
    title: str
    lines: list[StatementLine] = Field(default_factory=list)
    total: Decimal


class ProfitAndLossOut(BaseModel):
    branch_scope: ReportBranchScope | None = None
    start_date: date
    end_date: date
    sections: list[StatementSection]
    total_income: Decimal
    total_cogs: Decimal
    gross_profit: Decimal
    total_expenses: Decimal
    operating_profit: Decimal
    total_other_income: Decimal
    net_income: Decimal


class BalanceSheetOut(BaseModel):
    branch_scope: ReportBranchScope | None = None
    as_of: date
    fiscal_year_start: date
    sections: list[StatementSection]
    total_assets: Decimal
    total_liabilities: Decimal
    total_equity: Decimal
    total_liabilities_and_equity: Decimal
    is_balanced: bool


class TrialBalanceLine(BaseModel):
    account_id: uuid.UUID
    code: str
    name: str
    account_type: str
    debit: Decimal
    credit: Decimal


class TrialBalanceOut(BaseModel):
    branch_scope: ReportBranchScope | None = None
    as_of: date
    lines: list[TrialBalanceLine]
    total_debit: Decimal
    total_credit: Decimal
    is_balanced: bool


class AgingDocument(BaseModel):
    document_id: uuid.UUID
    document_number: str
    document_type: str  # invoice | bill | credit
    document_date: date
    due_date: date | None
    days_past_due: int
    bucket: str
    balance: Decimal


class AgingRow(BaseModel):
    party_id: uuid.UUID
    party_name: str
    current: Decimal
    days_1_30: Decimal
    days_31_60: Decimal
    days_61_90: Decimal
    days_over_90: Decimal
    unapplied_credits: Decimal
    total: Decimal
    documents: list[AgingDocument] = Field(default_factory=list)


class AgingReportOut(BaseModel):
    branch_scope: ReportBranchScope | None = None
    kind: str  # receivables | payables
    as_of: date
    rows: list[AgingRow]
    totals: AgingRow
    control_account_balance: Decimal
    ties_to_gl: bool


class SalesByCustomerRow(BaseModel):
    customer_id: uuid.UUID
    customer_name: str
    invoice_count: int
    gross_sales: Decimal
    returns: Decimal
    net_sales: Decimal
    # None without costs:read (Phase 1 part 3b).
    cogs: Decimal | None
    gross_profit: Decimal | None
    margin_percent: Decimal | None


class SalesByItemRow(BaseModel):
    item_id: uuid.UUID
    sku: str
    item_name: str
    quantity_sold: Decimal
    quantity_returned: Decimal
    net_quantity: Decimal
    gross_sales: Decimal
    returns: Decimal
    net_sales: Decimal
    # None without costs:read (Phase 1 part 3b).
    cogs: Decimal | None
    gross_profit: Decimal | None
    margin_percent: Decimal | None


class PurchasesByVendorRow(BaseModel):
    vendor_id: uuid.UUID
    vendor_name: str
    bill_count: int
    bills_total: Decimal
    expense_count: int
    expenses_total: Decimal
    returns_total: Decimal
    net_purchases: Decimal
    paid_in_period: Decimal
    open_balance: Decimal


class LedgerLine(BaseModel):
    journal_entry_id: uuid.UUID
    entry_number: str
    entry_date: date
    source_type: str
    source_reference: str | None
    memo: str
    description: str | None
    debit: Decimal
    credit: Decimal
    balance: Decimal


class AccountLedgerOut(BaseModel):
    branch_scope: ReportBranchScope | None = None
    account_id: uuid.UUID
    code: str
    name: str
    normal_balance: str
    start_date: date
    end_date: date
    opening_balance: Decimal
    total_debit: Decimal
    total_credit: Decimal
    closing_balance: Decimal
    lines: list[LedgerLine]
