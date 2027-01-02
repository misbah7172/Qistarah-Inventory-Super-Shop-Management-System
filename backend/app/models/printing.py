"""Every print of a bill or a return (phase 47)."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DocumentPrint(Base):
    """One print. Number 1 is the original, every later one is a copy. Rows are never changed.

    ``paper`` 'unknown': a counter bill from before prints were counted, so that printing it again
    gives a copy.
    """

    __tablename__ = "document_prints"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(sales_invoice_id, sales_return_id) = 1", name="one_document"
        ),
        CheckConstraint("number > 0", name="positive_number"),
        CheckConstraint("paper IN ('receipt', 'a4', 'unknown')", name="paper_values"),
        CheckConstraint(
            "(paper = 'unknown') = (printed_by IS NULL)", name="printed_by_somebody"
        ),
        Index(
            "uq_document_prints_invoice_number", "sales_invoice_id", "number",
            unique=True, postgresql_where=text("sales_invoice_id IS NOT NULL"),
        ),
        Index(
            "uq_document_prints_return_number", "sales_return_id", "number",
            unique=True, postgresql_where=text("sales_return_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    sales_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_invoices.id", ondelete="RESTRICT"), nullable=True
    )
    sales_return_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_returns.id", ondelete="RESTRICT"), nullable=True
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    paper: Mapped[str] = mapped_column(String(16), nullable=False)
    printed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    printed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
