"""Schemas for ERP Phase 5a banking: register, bank transactions, reconciliation."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.enums import (
    BankReconciliationStatus,
    BankTransactionStatus,
    BankTransactionType,
)


class BankAccountSummaryOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    is_active: bool
    # Set for the cash drawer of a counter: counted when it closes, never reconciled.
    counter_id: uuid.UUID | None = None
    gl_balance: Decimal
    # "company": the account's company balance ("All branches"); "branch_activity": the
    # scope's net activity on the shared account (not a bank balance; may be negative).
    balance_scope: Literal["company", "branch_activity"] = "company"
    last_reconciled_date: date | None = None
    last_reconciled_balance: Decimal | None = None
    uncleared_count: int
    in_progress_reconciliation_id: uuid.UUID | None = None


class RegisterLineOut(BaseModel):
    journal_line_id: uuid.UUID
    journal_entry_id: uuid.UUID
    entry_number: str
    entry_date: date
    source_type: str
    source_reference: str | None = None
    memo: str | None = None
    description: str | None = None
    payee: str | None = None
    deposit: Decimal
    payment: Decimal
    running_balance: Decimal
    cleared_status: str  # "uncleared" | "cleared" (in-progress rec) | "reconciled"


class BankRegisterOut(BaseModel):
    account_id: uuid.UUID
    account_code: str
    account_name: str
    date_from: date | None = None
    date_to: date | None = None
    opening_balance: Decimal
    closing_balance: Decimal
    lines: list[RegisterLineOut]


class BankTransactionCreateRequest(BaseModel):
    transaction_type: BankTransactionType
    bank_account_id: uuid.UUID
    offset_account_id: uuid.UUID | None = None
    to_bank_account_id: uuid.UUID | None = None
    recipient_id: uuid.UUID | None = None
    payee_name: str | None = Field(default=None, max_length=160)
    transaction_date: date | None = None
    amount: Decimal = Field(gt=Decimal("0"), max_digits=14, decimal_places=4)
    reference_number: str | None = Field(default=None, max_length=128)
    memo: str | None = Field(default=None, max_length=1000)


class BankTransactionReverseRequest(BaseModel):
    reversal_date: date | None = None
    reason: str = Field(min_length=3, max_length=500)


class BankTransactionOut(BaseModel):
    id: uuid.UUID
    # Branch the document belongs to (Phase 1). Defaults keep pre-branch idempotency
    # replays valid.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    transaction_number: str
    transaction_type: BankTransactionType | str
    bank_account_id: uuid.UUID
    bank_account_name: str
    offset_account_id: uuid.UUID | None = None
    offset_account_name: str | None = None
    to_bank_account_id: uuid.UUID | None = None
    to_bank_account_name: str | None = None
    recipient_id: uuid.UUID | None = None
    payee_name: str | None = None
    transaction_date: date
    amount: Decimal
    reference_number: str | None = None
    memo: str | None = None
    status: BankTransactionStatus | str
    journal_entry_id: uuid.UUID
    reversal_journal_entry_id: uuid.UUID | None = None
    reversal_reason: str | None = None
    created_by_username: str | None = None
    created_at: datetime


class ReconciliationStartRequest(BaseModel):
    bank_account_id: uuid.UUID
    statement_date: date
    statement_ending_balance: Decimal = Field(max_digits=14, decimal_places=4)
    notes: str | None = Field(default=None, max_length=1000)


class ReconciliationClearRequest(BaseModel):
    journal_line_ids: list[uuid.UUID] = Field(min_length=1, max_length=2000)
    cleared: bool = True


class ReconciliationVoidRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ReconciliationLineOut(BaseModel):
    journal_line_id: uuid.UUID
    entry_number: str
    entry_date: date
    source_type: str
    source_reference: str | None = None
    description: str | None = None
    payee: str | None = None
    deposit: Decimal
    payment: Decimal
    cleared: bool
    branch_id: uuid.UUID | None = None
    branch_code: str = ""


class ReconciliationOut(BaseModel):
    id: uuid.UUID
    # Metadata only (head office): reconciliation is company-wide in v1.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    bank_account_id: uuid.UUID
    bank_account_code: str
    bank_account_name: str
    statement_date: date
    beginning_balance: Decimal
    statement_ending_balance: Decimal
    cleared_deposits: Decimal
    cleared_payments: Decimal
    cleared_balance: Decimal
    difference: Decimal
    status: BankReconciliationStatus | str
    notes: str | None = None
    started_by_username: str | None = None
    started_at: datetime
    completed_by_username: str | None = None
    completed_at: datetime | None = None
    void_reason: str | None = None
    lines: list[ReconciliationLineOut] = Field(default_factory=list)
