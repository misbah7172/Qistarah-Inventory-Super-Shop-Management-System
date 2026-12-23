"""ERP Phase 5a: manual bank transactions and statement reconciliation."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.domain.enums import BankReconciliationStatus, BankTransactionStatus
from app.models.accounting import Account, JournalLine, utcnow
from app.models.shipment import Recipient


class BankTransaction(Base):
    """Deposit / withdrawal / inter-account transfer recorded directly on a bank account."""

    __tablename__ = "bank_transactions"
    __table_args__ = (
        Index("ix_bank_transactions_branch_date", "branch_id", "transaction_date"),
        Index("ix_bank_transactions_account", "bank_account_id"),
        Index("ix_bank_transactions_date", "transaction_date"),
        CheckConstraint("amount > 0", name="positive_bank_txn_amount"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    transaction_number: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    transaction_type: Mapped[str] = mapped_column(String(24), nullable=False)
    bank_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    # deposit/withdrawal: the income/expense/liability/equity side; transfer: NULL
    offset_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    # transfer only: destination cash/bank account
    to_bank_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    recipient_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=True
    )
    payee_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    reference_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    memo: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=BankTransactionStatus.POSTED.value,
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

    bank_account: Mapped[Account] = relationship(foreign_keys=[bank_account_id])
    offset_account: Mapped[Account | None] = relationship(foreign_keys=[offset_account_id])
    to_bank_account: Mapped[Account | None] = relationship(foreign_keys=[to_bank_account_id])
    recipient: Mapped[Recipient | None] = relationship()


class BankReconciliation(Base):
    """A statement reconciliation session for one cash/bank GL account."""

    __tablename__ = "bank_reconciliations"
    __table_args__ = (
        Index("ix_bank_reconciliations_branch_date", "branch_id", "statement_date"),
        Index("ix_bank_recs_account", "bank_account_id"),
        # At most one in-progress reconciliation per bank account (company-wide in v1).
        Index(
            "uq_bank_recs_one_in_progress",
            "bank_account_id",
            unique=True,
            postgresql_where=text("status = 'in_progress'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Metadata only: reconciliation is company-wide in v1 (needs branches:all) and the
    # session clears journal lines of every branch; the row is stamped with the head office.
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    bank_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    statement_date: Mapped[date] = mapped_column(Date, nullable=False)
    beginning_balance: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    statement_ending_balance: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    cleared_deposits: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    cleared_payments: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=BankReconciliationStatus.IN_PROGRESS.value,
        server_default="in_progress",
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    completed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    voided_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    void_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    bank_account: Mapped[Account] = relationship()
    lines: Mapped[list["BankReconciliationLine"]] = relationship(
        back_populates="reconciliation", cascade="all, delete-orphan"
    )


class BankReconciliationLine(Base):
    """A GL line on the bank account marked as cleared in a reconciliation.

    ``journal_line_id`` is globally unique: a bank line can be cleared by only one
    (non-voided) reconciliation. Voiding a reconciliation deletes its lines.
    """

    __tablename__ = "bank_reconciliation_lines"
    __table_args__ = (
        UniqueConstraint("journal_line_id", name="uq_bank_rec_lines_journal_line"),
        Index("ix_bank_rec_lines_rec", "reconciliation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    reconciliation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("bank_reconciliations.id", ondelete="CASCADE"),
        nullable=False,
    )
    journal_line_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("journal_lines.id", ondelete="RESTRICT"), nullable=False
    )

    reconciliation: Mapped[BankReconciliation] = relationship(back_populates="lines")
    journal_line: Mapped[JournalLine] = relationship()
