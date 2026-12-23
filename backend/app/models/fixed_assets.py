"""ERP Phase 5c: fixed asset register, straight-line depreciation runs and disposals."""

import uuid
from datetime import date, datetime
from decimal import Decimal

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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.domain.enums import DepreciationRunStatus, FixedAssetStatus
from app.models.accounting import Account, utcnow
from app.models.catalogue import Location
from app.models.shipment import Recipient


class FixedAsset(Base):
    """A capitalised asset depreciated monthly (straight line, full-month convention)."""

    __tablename__ = "fixed_assets"
    __table_args__ = (
        Index("ix_fixed_assets_branch_id", "branch_id"),
        Index("ix_fixed_assets_status", "status"),
        CheckConstraint("cost > 0", name="positive_asset_cost"),
        CheckConstraint("salvage_value >= 0 AND salvage_value < cost", name="valid_salvage"),
        CheckConstraint("useful_life_months > 0", name="positive_useful_life"),
        CheckConstraint(
            "accumulated_depreciation >= 0 AND accumulated_depreciation <= cost - salvage_value",
            name="valid_accumulated_depreciation",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=True,
    )
    asset_number: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tag_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="RESTRICT"), nullable=True
    )
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=True
    )
    asset_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    accumulated_depreciation_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    depreciation_expense_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    acquisition_date: Mapped[date] = mapped_column(Date, nullable=False)
    in_service_date: Mapped[date] = mapped_column(Date, nullable=False)
    cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    salvage_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    useful_life_months: Mapped[int] = mapped_column(Integer, nullable=False)
    method: Mapped[str] = mapped_column(
        String(24), nullable=False, default="straight_line", server_default="straight_line"
    )
    # Depreciation recorded before this system (imported assets); part of the running total.
    opening_accumulated_depreciation: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    opening_depreciated_through: Mapped[date | None] = mapped_column(Date, nullable=True)
    accumulated_depreciation: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    depreciated_through: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=FixedAssetStatus.ACTIVE.value,
        server_default="active",
    )
    acquisition_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    acquisition_offset_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    acquisition_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    disposal_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    disposal_proceeds: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    disposal_proceeds_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    disposal_gain_loss_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    disposal_gain_loss: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    disposal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    disposal_notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    disposed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    void_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    void_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    asset_account: Mapped[Account] = relationship(foreign_keys=[asset_account_id])
    accumulated_depreciation_account: Mapped[Account] = relationship(
        foreign_keys=[accumulated_depreciation_account_id]
    )
    depreciation_expense_account: Mapped[Account] = relationship(
        foreign_keys=[depreciation_expense_account_id]
    )
    location: Mapped[Location | None] = relationship()
    vendor: Mapped[Recipient | None] = relationship()


class DepreciationRun(Base):
    """One posted depreciation journal for one month (may cover many assets)."""

    __tablename__ = "depreciation_runs"
    __table_args__ = (Index("ix_depreciation_runs_period", "period_end"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_number: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    asset_count: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=DepreciationRunStatus.POSTED.value,
        server_default="posted",
    )
    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=False
    )
    reversal_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reversal_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    entries: Mapped[list["DepreciationEntry"]] = relationship(back_populates="run")


class DepreciationEntry(Base):
    """Depreciation of one asset for one month; unique per (asset, month) unless reversed."""

    __tablename__ = "depreciation_entries"
    __table_args__ = (
        Index(
            "uq_depreciation_entries_asset_period_active",
            "asset_id",
            "period_end",
            unique=True,
            postgresql_where=text("is_reversed = false"),
        ),
        Index("ix_depreciation_entries_run", "run_id"),
        CheckConstraint("amount > 0", name="positive_depreciation_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("depreciation_runs.id", ondelete="RESTRICT"), nullable=False
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("fixed_assets.id", ondelete="RESTRICT"), nullable=False
    )
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    is_reversed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    run: Mapped[DepreciationRun] = relationship(back_populates="entries")
    asset: Mapped[FixedAsset] = relationship()
