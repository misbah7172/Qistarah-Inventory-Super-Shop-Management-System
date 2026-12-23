"""Phase 21: ERP Phase 5b - recurring transaction templates generating drafts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f8a3b6c5d270"
down_revision: str | Sequence[str] | None = "e7f2a5b4c160"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "recurring_templates",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("template_type", sa.String(32), nullable=False),
        sa.Column("frequency", sa.String(16), nullable=False),
        sa.Column("interval_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("max_occurrences", sa.Integer(), nullable=True),
        sa.Column("due_in_days", sa.Integer(), nullable=True),
        sa.Column("next_run_date", sa.Date(), nullable=True),
        sa.Column("occurrences_generated", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_by", UUID, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("name", name="uq_recurring_templates_name"),
        sa.CheckConstraint(
            "interval_count >= 1", name="ck_recurring_templates_positive_recurring_interval"
        ),
        sa.CheckConstraint(
            "occurrences_generated >= 0",
            name="ck_recurring_templates_non_negative_recurring_count",
        ),
    )
    op.create_index(
        "ix_recurring_templates_status_next",
        "recurring_templates",
        ["status", "next_run_date"],
    )
    op.create_table(
        "recurring_runs",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "template_id",
            UUID,
            sa.ForeignKey("recurring_templates.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("document_type", sa.String(32), nullable=False),
        sa.Column("document_id", UUID, nullable=False),
        sa.Column("document_number", sa.String(64), nullable=False),
        sa.Column(
            "created_by", UUID, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "template_id", "scheduled_date", name="uq_recurring_runs_template_date"
        ),
    )
    op.create_index(
        "ix_recurring_runs_document", "recurring_runs", ["document_type", "document_id"]
    )


def downgrade() -> None:
    op.drop_table("recurring_runs")
    op.drop_table("recurring_templates")
