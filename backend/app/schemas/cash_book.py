"""Cash book and bank book (read only)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel

from app.schemas.financial_reports import ReportBranchScope


class BookGroup(StrEnum):
    CASH = "cash"  # drawers, safes and the seeded Cash on Hand
    WALLET = "wallet"  # bKash, Nagad, Rocket
    BANK = "bank"  # everything else that holds money


class BookFigures(BaseModel):
    opening: Decimal
    money_in: Decimal
    money_out: Decimal
    closing: Decimal


class BookAccountOut(BookFigures):
    account_id: uuid.UUID
    code: str
    name: str
    group: BookGroup
    # The branch of a cash drawer.
    drawer_branch: str | None
    is_active: bool


class BookGroupOut(BookFigures):
    """All accounts of a group together; moves between them are in neither column."""

    group: BookGroup


class CashBookOverviewOut(BaseModel):
    # The shop day of now.
    today: date
    date_from: date
    date_to: date
    accounts: list[BookAccountOut]
    groups: list[BookGroupOut]
    # False: entries of other branches are missing, so a shared bank account shows less (or more)
    # than the bank does.
    whole_company: bool
    branch_scope: ReportBranchScope


class BookEntryOut(BaseModel):
    journal_entry_id: uuid.UUID
    entry_number: str
    entry_date: date
    made_at: datetime
    made_by: str
    branch_code: str
    source_type: str
    # For a reversal: what it takes back.
    undoes: str | None
    document: str | None
    # Bills a customer payment was for.
    bills: list[str]
    party: str | None
    # Transaction id, cheque number.
    reference: str | None
    note: str | None
    money_in: Decimal
    money_out: Decimal
    balance: Decimal


class BookDayOut(BaseModel):
    day: date
    money_in: Decimal
    money_out: Decimal
    balance: Decimal


class BookKindOut(BaseModel):
    source_type: str
    money_in: Decimal
    money_out: Decimal


class CashBookOut(BookFigures):
    """One account, or a whole group."""

    account_id: uuid.UUID | None
    group: BookGroup
    code: str | None
    name: str | None
    # The shop day of now.
    today: date
    date_from: date
    date_to: date
    # Moves between the accounts of the group (and other entries that change nothing).
    left_out: int
    kinds: list[BookKindOut]
    days: list[BookDayOut]
    entries: list[BookEntryOut]
    total: int
    page: int
    page_size: int
    whole_company: bool
    branch_scope: ReportBranchScope
