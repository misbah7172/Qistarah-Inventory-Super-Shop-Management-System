"""phase 24: document attachments (monthly vendor/client folders) and expense edit links

Revision ID: c7e2a9f4d150
Revises: b3c5d8e1f420
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c7e2a9f4d150"
down_revision: str | None = "b3c5d8e1f420"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_attachments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_number", sa.String(64), nullable=False),
        sa.Column("party_type", sa.String(16), nullable=False),
        sa.Column(
            "party_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "recipients.id", ondelete="RESTRICT", name="fk_document_attachments_party_id_recipients"
            ),
            nullable=True,
        ),
        sa.Column("party_name", sa.String(160), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("original_size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("storage_path", sa.String(500), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column(
            "uploaded_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="RESTRICT", name="fk_document_attachments_uploaded_by_users"
            ),
            nullable=False,
        ),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "deleted_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="RESTRICT", name="fk_document_attachments_deleted_by_users"
            ),
            nullable=True,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_document_attachments"),
        sa.UniqueConstraint("storage_path", name="uq_document_attachments_storage_path"),
        sa.CheckConstraint(
            "entity_type IN ('vendor_bill', 'expense', 'sales_invoice')",
            name="ck_document_attachments_attachment_entity_type",
        ),
        sa.CheckConstraint(
            "party_type IN ('vendor', 'client')",
            name="ck_document_attachments_attachment_party_type",
        ),
        sa.CheckConstraint(
            "period ~ '^[0-9]{4}-[0-9]{2}$'",
            name="ck_document_attachments_attachment_period_format",
        ),
        sa.CheckConstraint(
            "size_bytes > 0", name="ck_document_attachments_attachment_positive_size"
        ),
    )
    op.create_index(
        "ix_document_attachments_entity", "document_attachments", ["entity_type", "entity_id"]
    )
    op.create_index(
        "ix_document_attachments_folder",
        "document_attachments",
        ["period", "party_type", "party_name"],
    )

    op.add_column(
        "expenses",
        sa.Column(
            "replaces_expense_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "expenses.id", ondelete="RESTRICT", name="fk_expenses_replaces_expense_id_expenses"
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "expenses",
        sa.Column(
            "replaced_by_expense_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "expenses.id", ondelete="RESTRICT", name="fk_expenses_replaced_by_expense_id_expenses"
            ),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("expenses", "replaced_by_expense_id")
    op.drop_column("expenses", "replaces_expense_id")
    op.drop_index("ix_document_attachments_folder", table_name="document_attachments")
    op.drop_index("ix_document_attachments_entity", table_name="document_attachments")
    op.drop_table("document_attachments")
