"""Approvals at the counter (phases 42 and 45) and bills on hold (phase 44)."""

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
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.auth import User
from app.models.shipment import Recipient


class PosApproval(Base):
    """A manager allowed one action of a cashier: a discount above the limit, paying later, taking
    goods back, or cancelling a bill.

    It counts for exactly what is in ``cart_hash``, for the person who asked, until ``expires_at``,
    and once: then ``invoice_id``, ``sales_return_id`` or ``cancelled_invoice_id`` names it.
    """

    __tablename__ = "pos_approvals"
    __table_args__ = (
        CheckConstraint("requested_by <> approved_by", name="second_person"),
        CheckConstraint("discount_amount >= 0 AND due_amount >= 0", name="non_negative_amounts"),
        Index("ix_pos_approvals_branch_created", "branch_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    requested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    cart_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # What was approved, in words: [{"kind", "message"}].
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    discount_amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    due_amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    sales_return_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_returns.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )
    cancelled_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )

    @property
    def is_used(self) -> bool:
        return any((self.invoice_id, self.sales_return_id, self.cancelled_invoice_id))

    approver: Mapped[User] = relationship(foreign_keys=[approved_by])


class PosHeldBill(Base):
    """A bill that waits while the cashier serves somebody else.

    It is no document: nothing is reserved or booked, and prices are taken again when it comes
    back. Anybody with ``pos:hold`` in the branch can take it back, once.
    """

    __tablename__ = "pos_held_bills"
    __table_args__ = (
        UniqueConstraint("branch_id", "business_date", "number", name="uq_pos_held_bills_number"),
        CheckConstraint("status IN ('held', 'recalled', 'discarded')", name="status_values"),
        CheckConstraint(
            "(status = 'held') = (closed_at IS NULL) AND (closed_at IS NULL) = (closed_by IS NULL)",
            name="closed_by_somebody",
        ),
        Index(
            "ix_pos_held_bills_waiting",
            "branch_id",
            "held_at",
            postgresql_where=text("status = 'held'"),
        ),
        Index("ix_pos_held_bills_customer_id", "customer_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("branches.id", ondelete="RESTRICT"), nullable=False
    )
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    # 1, 2, 3 ... per branch and shop day: what the cashier tells the customer.
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str | None] = mapped_column(String(80), nullable=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="SET NULL"), nullable=True
    )
    # ``HeldCart`` of schemas/pos.py.
    cart: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="held", server_default="held"
    )
    held_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    held_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    closed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    customer: Mapped[Recipient | None] = relationship()
    holder: Mapped[User] = relationship(foreign_keys=[held_by])
