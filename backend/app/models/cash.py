"""Counters, cash drawers, payment methods and the day close of a branch (phase 41).

A counter has its own money account. A drawer session is one shift of one person on one counter;
while it is open, ``cash_guard`` lets only allowed postings of its shop day touch that account, and
closing it always brings the account back to 0 (the cash goes to the safe of the branch).
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.accounting import Account
from app.models.auth import User
from app.models.branch import Branch


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def _ref(target: str) -> ForeignKey:
    return ForeignKey(f"{target}.id", ondelete="RESTRICT")


class Counter(Base):
    """A till of a branch, with a money account of its own."""

    __tablename__ = "counters"
    __table_args__ = (
        UniqueConstraint("branch_id", "code", name="uq_counters_branch_code"),
        CheckConstraint("default_float >= 0", name="non_negative_default_float"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("branches"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(8), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    cash_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("accounts"), nullable=False, unique=True
    )
    default_float: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("users"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), _ref("users"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    branch: Mapped[Branch] = relationship()
    cash_account: Mapped[Account] = relationship()


class DrawerSession(Base):
    """One opening of a cash drawer, from counting the change money to counting the cash."""

    __tablename__ = "drawer_sessions"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'closed')", name="status_values"),
        CheckConstraint(
            "status <> 'closed' OR num_nonnulls(expected_cash, counted_cash, closed_by, "
            "closed_at) = 4",
            name="closed_is_counted",
        ),
        CheckConstraint("opening_float >= 0", name="non_negative_float"),
        CheckConstraint("counted_cash >= 0", name="non_negative_count"),
        Index(
            "uq_drawer_sessions_open_counter",
            "counter_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index(
            "uq_drawer_sessions_open_user",
            "opened_by",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_drawer_sessions_branch_date", "branch_id", "business_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    number: Mapped[str] = mapped_column(String(48), nullable=False, unique=True)
    counter_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("counters"), nullable=False
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("branches"), nullable=False
    )
    # The shop day: sales after midnight still count for it (cash_guard.shop_day).
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    opened_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("users"), nullable=False
    )
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    opening_float: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    # NULL when the drawer was opened without change money.
    opening_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), _ref("journal_entries"), nullable=True
    )
    expected_cash: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    counted_cash: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    denominations: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), _ref("users"), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # NULL when the drawer was empty and nothing was counted.
    closing_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), _ref("journal_entries"), nullable=True
    )

    counter: Mapped[Counter] = relationship()
    opener: Mapped[User] = relationship(foreign_keys=[opened_by])
    closer: Mapped[User | None] = relationship(foreign_keys=[closed_by])


class PaymentMode(Base):
    """How a customer pays. The rows are seeded by ``bootstrap_accounting_defaults``."""

    __tablename__ = "payment_modes"
    __table_args__ = (
        CheckConstraint("kind IN ('cash', 'card', 'bank', 'mfs')", name="kind_values"),
        CheckConstraint("charge_pct >= 0 AND charge_pct < 100", name="charge_range"),
        CheckConstraint(
            "kind <> 'cash' OR (settlement_account_id IS NULL AND charge_pct = 0)",
            name="cash_is_plain",
        ),
        CheckConstraint(
            "kind = 'cash' OR NOT is_active OR settlement_account_id IS NOT NULL",
            name="active_has_account",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    code: Mapped[str] = mapped_column(String(24), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(48), nullable=False)
    name_bn: Mapped[str | None] = mapped_column(String(48), nullable=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    settlement_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), _ref("accounts"), nullable=True
    )
    charge_pct: Mapped[Decimal] = mapped_column(
        Numeric(7, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    requires_reference: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    settlement_account: Mapped[Account | None] = relationship()


class BranchDayClosing(Base):
    """The day close of a branch: cash in the safe is final on and before that date."""

    __tablename__ = "branch_day_closings"
    __table_args__ = (
        UniqueConstraint("branch_id", "business_date", name="uq_branch_day_closings_day"),
        CheckConstraint("status IN ('closed', 'reopened')", name="status_values"),
        CheckConstraint(
            "status <> 'reopened' OR num_nonnulls(reopened_by, reopened_at, reopen_reason) = 3",
            name="reopened_has_reason",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("branches"), nullable=False
    )
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    safe_expected: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    safe_counted: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    totals: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), _ref("users"), nullable=False
    )
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reopened_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), _ref("users"), nullable=True
    )
    reopened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reopen_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    closer: Mapped[User] = relationship(foreign_keys=[closed_by])
    reopener: Mapped[User | None] = relationship(foreign_keys=[reopened_by])
