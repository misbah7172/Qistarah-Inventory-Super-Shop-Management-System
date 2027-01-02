"""Approvals at the counter (phase 42)."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.auth import User


class PosApproval(Base):
    """A manager allowed one bill of a cashier: a discount above the limit, or paying later.

    It counts for exactly the bill with this ``cart_hash``, for the person who asked, until
    ``expires_at``, and once: then ``invoice_id`` names the bill.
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

    approver: Mapped[User] = relationship(foreign_keys=[approved_by])
