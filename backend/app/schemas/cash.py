"""Counters, cash drawers, payment methods and day close."""

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.domain.enums import DayClosingStatus, DrawerSessionStatus, PaymentModeKind
from app.schemas.settings import Reason


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Control characters are not allowed")
    return value


Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=80),
    AfterValidator(_no_nul),
]
Note = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=500), AfterValidator(_no_nul)
]
CleanReason = Annotated[Reason, AfterValidator(_no_nul)]

# Notes and coins of the taka, and "other" for an amount typed as money.
NOTES = (1000, 500, 200, 100, 50, 20, 10, 5, 2, 1)
OTHER = "other"


def _check_notes(value: dict[str, Decimal]) -> dict[str, Decimal]:
    for note, count in value.items():
        if note != OTHER and note not in {str(n) for n in NOTES}:
            raise ValueError(f"Unknown note or coin: {note[:20]}")
        if note != OTHER and count != count.to_integral_value():
            raise ValueError("Count whole notes and coins")
    return value


Denominations = Annotated[
    dict[Annotated[str, Field(max_length=8)], Money],
    Field(max_length=len(NOTES) + 1),
    AfterValidator(_check_notes),
]


def notes_total(notes: dict[str, Decimal]) -> Decimal:
    return sum(
        (count * (1 if note == OTHER else int(note)) for note, count in notes.items()),
        Decimal("0"),
    )


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------------------- counters


class CounterCreateRequest(_Request):
    code: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, to_upper=True, min_length=1, max_length=8,
            pattern=r"^[A-Za-z0-9]+$",
        ),
    ]
    name: Name
    default_float: Money = Decimal("0")


class CounterUpdateRequest(_Request):
    name: Name | None = None
    default_float: Money | None = None
    is_active: bool | None = None


class SafeAccountRequest(_Request):
    account_id: uuid.UUID


class CounterOut(BaseModel):
    id: uuid.UUID
    branch_id: uuid.UUID
    branch_code: str
    code: str
    name: str
    cash_account_id: uuid.UUID
    cash_account_code: str
    default_float: Decimal
    is_active: bool
    # Who has the drawer open now.
    open_session_id: uuid.UUID | None = None
    opened_by_name: str | None = None
    opened_at: datetime | None = None
    business_date: date | None = None


class SafeOut(BaseModel):
    account_id: uuid.UUID
    code: str
    name: str


class CounterListOut(BaseModel):
    counters: list[CounterOut]
    # Only for one selected branch.
    safe: SafeOut | None = None
    # Account 1000, shown as a suggestion while no safe is chosen. Never taken by itself.
    suggested_safe: SafeOut | None = None


# ------------------------------------------------------------------------ payment methods


class PaymentModeUpdateRequest(_Request):
    name: Annotated[Name, Field(max_length=48)] | None = None
    name_bn: Annotated[Name, Field(max_length=48)] | None = None
    settlement_account_id: uuid.UUID | None = None
    charge_pct: Annotated[Decimal, Field(ge=0, lt=100, max_digits=7, decimal_places=4)] | None = (
        None
    )
    requires_reference: bool | None = None
    is_active: bool | None = None
    sort_order: Annotated[int, Field(ge=0, le=10000)] | None = None

    @model_validator(mode="after")
    def _only_some_can_be_empty(self) -> Self:
        for name in self.model_fields_set - {"name_bn", "settlement_account_id"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be empty")
        return self


class PaymentModeOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    name_bn: str | None
    kind: PaymentModeKind
    settlement_account_id: uuid.UUID | None
    settlement_account_name: str | None
    charge_pct: Decimal
    requires_reference: bool
    is_active: bool
    sort_order: int


# ------------------------------------------------------------------------ drawer sessions


class DrawerOpenRequest(_Request):
    counter_id: uuid.UUID
    opening_float: Money


class CashMoveRequest(_Request):
    direction: Annotated[str, Field(pattern=r"^(to_safe|from_safe)$")]
    amount: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    note: Note | None = None


class DrawerCloseRequest(_Request):
    counted_cash: Money
    denominations: Denominations | None = None
    note: Note | None = None

    @model_validator(mode="after")
    def _notes_match(self) -> Self:
        if (
            self.denominations is not None
            and notes_total(self.denominations) != self.counted_cash
        ):
            raise ValueError("The notes and coins do not add up to the counted cash")
        return self


class ReasonRequest(_Request):
    reason: CleanReason


class DrawerFlowOut(BaseModel):
    """One line of "where the cash came from and went", for managers."""

    kind: str
    amount: Decimal


class MethodTotalOut(BaseModel):
    payment_mode_id: uuid.UUID | None
    name: str
    count: int
    amount: Decimal
    charge: Decimal
    # Given back to customers the same way (phase 45); not taken off ``amount``.
    refunded: Decimal = Decimal("0")


class DrawerSessionOut(BaseModel):
    id: uuid.UUID
    number: str
    counter_id: uuid.UUID
    counter_code: str
    counter_name: str
    cash_account_id: uuid.UUID
    branch_id: uuid.UUID
    branch_code: str
    business_date: date
    status: DrawerSessionStatus
    opened_by: uuid.UUID
    opened_by_name: str
    opened_at: datetime
    opening_float: Decimal
    # NULL while the drawer is open, except for people who may close the day (blind count).
    expected_cash: Decimal | None
    counted_cash: Decimal | None
    # counted - expected: below 0 = short, above 0 = over.
    difference: Decimal | None
    denominations: dict[str, Any] | None
    note: str | None
    closed_by_name: str | None
    closed_at: datetime | None
    # The shop day is over: only closing, cash to the safe and reversals are possible.
    is_day_over: bool = False
    flows: list[DrawerFlowOut] | None = None
    methods: list[MethodTotalOut] | None = None


class DrawerSessionListOut(BaseModel):
    sessions: list[DrawerSessionOut]


class CurrentDrawerOut(BaseModel):
    """The open drawer of the signed-in person, wherever it is."""

    session: DrawerSessionOut | None
    # The active branch has counters, so Quick Sale needs an open drawer.
    branch_uses_drawers: bool
    shop_day: date
    shop_day_ends_at: time


class CashMoveOut(BaseModel):
    session: DrawerSessionOut
    transaction_number: str
    amount: Decimal


# ------------------------------------------------------------------------------ day close


class DayCloseRequest(_Request):
    safe_counted: Money
    note: Note | None = None


class DayClosingOut(BaseModel):
    id: uuid.UUID
    branch_id: uuid.UUID
    branch_code: str
    business_date: date
    status: DayClosingStatus
    safe_expected: Decimal
    safe_counted: Decimal
    difference: Decimal
    totals: dict[str, Any]
    note: str | None
    closed_by_name: str
    closed_at: datetime
    reopened_by_name: str | None
    reopened_at: datetime | None
    reopen_reason: str | None
    # Only the latest closed day can be reopened.
    is_latest: bool = False


class DayPreviewOut(BaseModel):
    branch_id: uuid.UUID
    branch_code: str
    business_date: date
    closing: DayClosingOut | None
    sessions: list[DrawerSessionOut]
    methods: list[MethodTotalOut]
    safe: SafeOut | None
    safe_expected: Decimal | None
    # Why the day cannot be closed yet, in plain words.
    blockers: list[str]
