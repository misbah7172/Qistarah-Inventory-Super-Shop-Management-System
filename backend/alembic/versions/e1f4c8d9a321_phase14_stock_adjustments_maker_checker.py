"""Phase 14: Add maker-checker stock_adjustments and stock_adjustment_lines tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e1f4c8d9a321"
down_revision: str | Sequence[str] | None = "d8f3a1b9c210"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "stock_adjustments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("reference_code", sa.String(length=64), nullable=False, unique=True),
        sa.Column(
            "location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("reason_category", sa.String(length=64), nullable=False),
        sa.Column("reason_notes", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column(
            "total_cost_impact",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "requested_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "approved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "rejected_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_notes", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_stock_adjustments_status_requested_at",
        "stock_adjustments",
        ["status", "requested_at"],
    )
    op.create_index("ix_stock_adjustments_location", "stock_adjustments", ["location_id"])
    op.create_index(
        "ix_stock_adjustments_requested_by", "stock_adjustments", ["requested_by"]
    )

    op.create_table(
        "stock_adjustment_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "adjustment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_adjustments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("system_qty_snapshot", sa.Numeric(14, 4), nullable=False),
        sa.Column("counted_qty", sa.Numeric(14, 4), nullable=True),
        sa.Column("direction", sa.String(length=24), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "unit_cost_snapshot",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "line_cost_impact",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "serial_numbers",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "movement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_movements.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_stock_adjustment_lines_adjustment",
        "stock_adjustment_lines",
        ["adjustment_id"],
    )
    op.create_index(
        "ix_stock_adjustment_lines_item", "stock_adjustment_lines", ["item_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_stock_adjustment_lines_item", table_name="stock_adjustment_lines")
    op.drop_index("ix_stock_adjustment_lines_adjustment", table_name="stock_adjustment_lines")
    op.drop_table("stock_adjustment_lines")
    op.drop_index("ix_stock_adjustments_requested_by", table_name="stock_adjustments")
    op.drop_index("ix_stock_adjustments_location", table_name="stock_adjustments")
    op.drop_index(
        "ix_stock_adjustments_status_requested_at", table_name="stock_adjustments"
    )
    op.drop_table("stock_adjustments")
