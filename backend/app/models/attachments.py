"""Uploaded documents (vendor invoice images / PDFs) linked to business documents.

Files live on disk under ``<ATTACHMENTS_DIR>/<YYYY-MM>/<vendors|clients>/<party>/``; this table
is the index. The month is the *document* date (bill / expense / invoice date), so a folder holds
the paperwork of that accounting month. Rows are soft-deleted (the file is kept) for audit.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DocumentAttachment(Base):
    __tablename__ = "document_attachments"
    __table_args__ = (
        CheckConstraint(
            "entity_type IN ('vendor_bill', 'expense', 'sales_invoice')",
            name="attachment_entity_type",
        ),
        CheckConstraint("party_type IN ('vendor', 'client')", name="attachment_party_type"),
        CheckConstraint("period ~ '^[0-9]{4}-[0-9]{2}$'", name="attachment_period_format"),
        CheckConstraint("size_bytes > 0", name="attachment_positive_size"),
        Index("ix_document_attachments_entity", "entity_type", "entity_id"),
        Index("ix_document_attachments_folder", "period", "party_type", "party_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Snapshot of the document number at upload time (for listing without joins).
    document_number: Mapped[str] = mapped_column(String(64), nullable=False)
    party_type: Mapped[str] = mapped_column(String(16), nullable=False)
    party_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="RESTRICT"), nullable=True
    )
    party_name: Mapped[str] = mapped_column(String(160), nullable=False)
    period: Mapped[str] = mapped_column(String(7), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    original_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Path relative to ATTACHMENTS_DIR, always with forward slashes.
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
