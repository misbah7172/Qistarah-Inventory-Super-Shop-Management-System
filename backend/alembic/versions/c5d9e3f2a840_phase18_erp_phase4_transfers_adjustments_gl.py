"""Phase 18: ERP Phase 4 — Inter-Warehouse Transfers (In-Transit GL) & Stock Adjustment GL."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c5d9e3f2a840"
down_revision: str | Sequence[str] | None = "b4c8d2e1f930"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Extend system_settings with Phase 4 transfer prefix & 1210 In-Transit account
    op.add_column(
        "system_settings",
        sa.Column(
            "transfer_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-XFR",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "default_inventory_in_transit_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    # 2. Extend stock_adjustments with GL offset account, posted JE links & reversal metadata
    op.add_column(
        "stock_adjustments",
        sa.Column(
            "offset_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "stock_adjustments",
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "stock_adjustments",
        sa.Column(
            "reversal_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "stock_adjustments",
        sa.Column(
            "reversed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "stock_adjustments",
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "stock_adjustments",
        sa.Column("reversal_reason", sa.Text(), nullable=True),
    )

    # 3. Create stock_transfers table
    op.create_table(
        "stock_transfers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("transfer_number", sa.String(length=48), nullable=False),
        sa.Column(
            "source_location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "dest_location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="draft",
        ),
        sa.Column("transfer_date", sa.Date(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("shortfall_reason", sa.Text(), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column(
            "total_dispatched_value",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "total_received_value",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "total_shortfall_value",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "dispatch_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "shortfall_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "cancel_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "dispatched_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "shortfall_closed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("shortfall_closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "cancelled_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "source_location_id <> dest_location_id",
            name="ck_stock_transfers_diff_locations",
        ),
    )
    op.create_index(
        "ix_stock_transfers_transfer_number",
        "stock_transfers",
        ["transfer_number"],
        unique=True,
    )
    op.create_index("ix_stock_transfers_status", "stock_transfers", ["status"])
    op.create_index("ix_stock_transfers_source", "stock_transfers", ["source_location_id"])
    op.create_index("ix_stock_transfers_dest", "stock_transfers", ["dest_location_id"])

    # 4. Create stock_transfer_lines table
    op.create_table(
        "stock_transfer_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "transfer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_transfers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("quantity_requested", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "quantity_dispatched",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "quantity_received",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "quantity_shortfall",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column("unit_cost", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column(
            "requested_serials",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "dispatched_serials",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "received_serials",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "shortfall_serials",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "dispatch_movement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_movements.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint(
            "quantity_requested > 0", name="ck_stock_transfer_lines_qty_pos"
        ),
        sa.CheckConstraint(
            "quantity_dispatched >= 0", name="ck_stock_transfer_lines_disp_nn"
        ),
        sa.CheckConstraint(
            "quantity_received >= 0", name="ck_stock_transfer_lines_recv_nn"
        ),
        sa.CheckConstraint(
            "quantity_shortfall >= 0", name="ck_stock_transfer_lines_short_nn"
        ),
    )
    op.create_index(
        "ix_stock_transfer_lines_transfer",
        "stock_transfer_lines",
        ["transfer_id"],
    )

    # 5. Create stock_transfer_receipts & lines
    op.create_table(
        "stock_transfer_receipts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "transfer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_transfers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("receipt_number", sa.String(length=48), nullable=False),
        sa.Column("received_date", sa.Date(), nullable=False),
        sa.Column(
            "received_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="SET NULL"),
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
        "ix_stock_transfer_receipts_receipt_number",
        "stock_transfer_receipts",
        ["receipt_number"],
        unique=True,
    )
    op.create_index(
        "ix_stock_transfer_receipts_transfer",
        "stock_transfer_receipts",
        ["transfer_id"],
    )

    op.create_table(
        "stock_transfer_receipt_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "receipt_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_transfer_receipts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "transfer_line_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_transfer_lines.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("quantity_received", sa.Numeric(14, 4), nullable=False),
        sa.Column("unit_cost", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "received_serials",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "stock_movement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_movements.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint(
            "quantity_received > 0", name="ck_transfer_receipt_lines_qty_pos"
        ),
    )
    op.create_index(
        "ix_transfer_receipt_lines_receipt",
        "stock_transfer_receipt_lines",
        ["receipt_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_transfer_receipt_lines_receipt", table_name="stock_transfer_receipt_lines")
    op.drop_table("stock_transfer_receipt_lines")
    op.drop_index("ix_stock_transfer_receipts_transfer", table_name="stock_transfer_receipts")
    op.drop_index("ix_stock_transfer_receipts_receipt_number", table_name="stock_transfer_receipts")
    op.drop_table("stock_transfer_receipts")
    op.drop_index("ix_stock_transfer_lines_transfer", table_name="stock_transfer_lines")
    op.drop_table("stock_transfer_lines")
    op.drop_index("ix_stock_transfers_dest", table_name="stock_transfers")
    op.drop_index("ix_stock_transfers_source", table_name="stock_transfers")
    op.drop_index("ix_stock_transfers_status", table_name="stock_transfers")
    op.drop_index("ix_stock_transfers_transfer_number", table_name="stock_transfers")
    op.drop_table("stock_transfers")

    op.drop_column("stock_adjustments", "reversal_reason")
    op.drop_column("stock_adjustments", "reversed_at")
    op.drop_column("stock_adjustments", "reversed_by")
    op.drop_column("stock_adjustments", "reversal_journal_entry_id")
    op.drop_column("stock_adjustments", "journal_entry_id")
    op.drop_column("stock_adjustments", "offset_account_id")

    op.drop_column("system_settings", "default_inventory_in_transit_account_id")
    op.drop_column("system_settings", "transfer_prefix")
