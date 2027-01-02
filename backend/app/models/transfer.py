"""Inter-warehouse stock transfer models (Dispatch -> In-Transit -> Receive / Shortfall)."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.domain.enums import StockTransferStatus
from app.models.unit_entry import EnteredQuantity, entry_checks


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class StockTransfer(Base):
    """Inter-warehouse stock transfer order tracking Dispatch -> In-Transit -> Receive."""

    __tablename__ = "stock_transfers"
    __table_args__ = (
        CheckConstraint(
            "source_location_id <> dest_location_id",
            name="ck_stock_transfers_diff_locations",
        ),
        Index("ix_stock_transfers_status", "status"),
        Index("ix_stock_transfers_source", "source_location_id"),
        Index("ix_stock_transfers_dest", "dest_location_id"),
        Index("ix_stock_transfers_source_branch_date", "source_branch_id", "transfer_date"),
        Index("ix_stock_transfers_dest_branch_date", "dest_branch_id", "transfer_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    transfer_number: Mapped[str] = mapped_column(
        String(48), nullable=False, unique=True, index=True
    )
    source_location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("locations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    dest_location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("locations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # Branches of the two locations (denormalized at creation; inter-branch when they differ).
    source_branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    dest_branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=StockTransferStatus.DRAFT.value
    )
    transfer_date: Mapped[date] = mapped_column(
        Date, nullable=False, default=lambda: utcnow().date()
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    shortfall_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_dispatched_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    total_received_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    total_shortfall_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    dispatch_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    shortfall_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    cancel_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    dispatched_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    shortfall_closed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    shortfall_closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancelled_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    lines: Mapped[list["StockTransferLine"]] = relationship(
        back_populates="transfer", cascade="all, delete-orphan"
    )
    receipts: Mapped[list["StockTransferReceipt"]] = relationship(
        back_populates="transfer", cascade="all, delete-orphan"
    )


class StockTransferLine(EnteredQuantity, Base):
    """Line item within an inter-warehouse stock transfer."""

    __tablename__ = "stock_transfer_lines"
    __table_args__ = (
        CheckConstraint("quantity_requested > 0", name="ck_stock_transfer_lines_qty_pos"),
        CheckConstraint("quantity_dispatched >= 0", name="ck_stock_transfer_lines_disp_nn"),
        CheckConstraint("quantity_received >= 0", name="ck_stock_transfer_lines_recv_nn"),
        CheckConstraint("quantity_shortfall >= 0", name="ck_stock_transfer_lines_short_nn"),
        Index("ix_stock_transfer_lines_transfer", "transfer_id"),
        *entry_checks("quantity_requested"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    transfer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_transfers.id", ondelete="CASCADE"),
        nullable=False,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    quantity_requested: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    quantity_dispatched: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    quantity_received: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    quantity_shortfall: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    requested_serials: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    # Batches chosen for the dispatch, as on ``sales_invoice_lines``.
    batch_choices: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    dispatched_serials: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    received_serials: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    shortfall_serials: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    dispatch_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_movements.id", ondelete="SET NULL"),
        nullable=True,
    )

    transfer: Mapped["StockTransfer"] = relationship(back_populates="lines")


class StockTransferReceipt(Base):
    """Receipt event header when receiving partial or full quantities at destination."""

    __tablename__ = "stock_transfer_receipts"
    __table_args__ = (
        Index("ix_stock_transfer_receipts_transfer", "transfer_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    transfer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_transfers.id", ondelete="CASCADE"),
        nullable=False,
    )
    receipt_number: Mapped[str] = mapped_column(
        String(48), nullable=False, unique=True, index=True
    )
    received_date: Mapped[date] = mapped_column(
        Date, nullable=False, default=lambda: utcnow().date()
    )
    received_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("journal_entries.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )

    transfer: Mapped["StockTransfer"] = relationship(back_populates="receipts")
    lines: Mapped[list["StockTransferReceiptLine"]] = relationship(
        back_populates="receipt", cascade="all, delete-orphan"
    )


class StockTransferReceiptLine(EnteredQuantity, Base):
    """Line item recorded on an inter-warehouse transfer receipt."""

    __tablename__ = "stock_transfer_receipt_lines"
    __table_args__ = (
        CheckConstraint("quantity_received > 0", name="ck_transfer_receipt_lines_qty_pos"),
        Index("ix_transfer_receipt_lines_receipt", "receipt_id"),
        *entry_checks("quantity_received"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    receipt_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_transfer_receipts.id", ondelete="CASCADE"),
        nullable=False,
    )
    transfer_line_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_transfer_lines.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="RESTRICT"),
        nullable=False,
    )
    quantity_received: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    received_serials: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    stock_movement_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("stock_movements.id", ondelete="SET NULL"),
        nullable=True,
    )

    receipt: Mapped["StockTransferReceipt"] = relationship(back_populates="lines")
