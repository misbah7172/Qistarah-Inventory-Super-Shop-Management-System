"""Phase 22: ERP Phase 5c - fixed asset register, depreciation runs and disposals."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a9b4c7d6e380"
down_revision: str | Sequence[str] | None = "f8a3b6c5d270"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _fk(table: str) -> sa.ForeignKey:
    return sa.ForeignKey(f"{table}.id", ondelete="RESTRICT")


def upgrade() -> None:
    op.create_table(
        "fixed_assets",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("asset_number", sa.String(48), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(80), nullable=True),
        sa.Column("tag_number", sa.String(80), nullable=True),
        sa.Column("location_id", UUID, _fk("locations"), nullable=True),
        sa.Column("vendor_id", UUID, _fk("recipients"), nullable=True),
        sa.Column("asset_account_id", UUID, _fk("accounts"), nullable=False),
        sa.Column("accumulated_depreciation_account_id", UUID, _fk("accounts"), nullable=False),
        sa.Column("depreciation_expense_account_id", UUID, _fk("accounts"), nullable=False),
        sa.Column("acquisition_date", sa.Date(), nullable=False),
        sa.Column("in_service_date", sa.Date(), nullable=False),
        sa.Column("cost", sa.Numeric(14, 4), nullable=False),
        sa.Column("salvage_value", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("useful_life_months", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(24), nullable=False, server_default="straight_line"),
        sa.Column(
            "opening_accumulated_depreciation",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column("opening_depreciated_through", sa.Date(), nullable=True),
        sa.Column(
            "accumulated_depreciation", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column("depreciated_through", sa.Date(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("acquisition_mode", sa.String(24), nullable=False),
        sa.Column("acquisition_offset_account_id", UUID, _fk("accounts"), nullable=True),
        sa.Column("acquisition_journal_entry_id", UUID, _fk("journal_entries"), nullable=True),
        sa.Column("disposal_date", sa.Date(), nullable=True),
        sa.Column("disposal_proceeds", sa.Numeric(14, 4), nullable=True),
        sa.Column("disposal_proceeds_account_id", UUID, _fk("accounts"), nullable=True),
        sa.Column("disposal_gain_loss_account_id", UUID, _fk("accounts"), nullable=True),
        sa.Column("disposal_gain_loss", sa.Numeric(14, 4), nullable=True),
        sa.Column("disposal_journal_entry_id", UUID, _fk("journal_entries"), nullable=True),
        sa.Column("disposal_notes", sa.String(500), nullable=True),
        sa.Column("disposed_by", UUID, _fk("users"), nullable=True),
        sa.Column("void_reason", sa.String(500), nullable=True),
        sa.Column("void_journal_entry_id", UUID, _fk("journal_entries"), nullable=True),
        sa.Column("created_by", UUID, _fk("users"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("asset_number", name="uq_fixed_assets_asset_number"),
        sa.CheckConstraint("cost > 0", name="ck_fixed_assets_positive_asset_cost"),
        sa.CheckConstraint(
            "salvage_value >= 0 AND salvage_value < cost", name="ck_fixed_assets_valid_salvage"
        ),
        sa.CheckConstraint(
            "useful_life_months > 0", name="ck_fixed_assets_positive_useful_life"
        ),
        sa.CheckConstraint(
            "accumulated_depreciation >= 0 AND accumulated_depreciation <= cost - salvage_value",
            name="ck_fixed_assets_valid_accumulated_depreciation",
        ),
    )
    op.create_index("ix_fixed_assets_status", "fixed_assets", ["status"])

    op.create_table(
        "depreciation_runs",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("run_number", sa.String(48), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("asset_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="posted"),
        sa.Column("journal_entry_id", UUID, _fk("journal_entries"), nullable=False),
        sa.Column("reversal_journal_entry_id", UUID, _fk("journal_entries"), nullable=True),
        sa.Column("reversed_by", UUID, _fk("users"), nullable=True),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversal_reason", sa.String(500), nullable=True),
        sa.Column("created_by", UUID, _fk("users"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("run_number", name="uq_depreciation_runs_run_number"),
    )
    op.create_index("ix_depreciation_runs_period", "depreciation_runs", ["period_end"])

    op.create_table(
        "depreciation_entries",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("run_id", UUID, _fk("depreciation_runs"), nullable=False),
        sa.Column("asset_id", UUID, _fk("fixed_assets"), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("is_reversed", sa.Boolean(), nullable=False, server_default="false"),
        sa.CheckConstraint(
            "amount > 0", name="ck_depreciation_entries_positive_depreciation_amount"
        ),
    )
    op.create_index("ix_depreciation_entries_run", "depreciation_entries", ["run_id"])
    op.create_index(
        "uq_depreciation_entries_asset_period_active",
        "depreciation_entries",
        ["asset_id", "period_end"],
        unique=True,
        postgresql_where=sa.text("is_reversed = false"),
    )


def downgrade() -> None:
    op.drop_table("depreciation_entries")
    op.drop_table("depreciation_runs")
    op.drop_table("fixed_assets")
