"""Phase 15: ERP Phase 1 — Chart of Accounts, GL Journals, Fiscal Periods, Opening Import, and Warehouse WAC."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2a9d3c4b510"
down_revision: str | Sequence[str] | None = "e1f4c8d9a321"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code", sa.String(length=32), nullable=False, unique=True),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("account_type", sa.String(length=24), nullable=False),
        sa.Column("account_subtype", sa.String(length=48), nullable=False),
        sa.Column("normal_balance", sa.String(length=8), nullable=False),
        sa.Column(
            "parent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "current_balance",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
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
    )
    op.create_index("ix_accounts_code", "accounts", ["code"])
    op.create_index("ix_accounts_type_active", "accounts", ["account_type", "is_active"])
    op.create_index("ix_accounts_subtype", "accounts", ["account_subtype"])

    op.create_table(
        "fiscal_years",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=64), nullable=False, unique=True),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column(
            "closed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("end_date >= start_date", name="ck_fiscal_years_fy_end_ge_start"),
    )

    op.create_table(
        "accounting_periods",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "fiscal_year_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("fiscal_years.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("period_number", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column(
            "closed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("fiscal_year_id", "period_number", name="uq_period_fy_num"),
        sa.CheckConstraint(
            "end_date >= start_date", name="ck_accounting_periods_period_end_ge_start"
        ),
    )
    op.create_index(
        "ix_accounting_periods_dates", "accounting_periods", ["start_date", "end_date"]
    )

    op.create_table(
        "journal_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("entry_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column(
            "period_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounting_periods.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"),
        sa.Column("source_type", sa.String(length=48), nullable=False),
        sa.Column("source_id", sa.String(length=128), nullable=False),
        sa.Column("source_reference", sa.String(length=128), nullable=True),
        sa.Column(
            "reversed_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("is_opening", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("memo", sa.Text(), nullable=False),
        sa.Column("total_debit", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("total_credit", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "posted_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("total_debit >= 0", name="ck_journal_entries_non_negative_je_debit"),
        sa.CheckConstraint(
            "total_credit >= 0", name="ck_journal_entries_non_negative_je_credit"
        ),
        sa.CheckConstraint(
            "status <> 'posted' OR total_debit = total_credit",
            name="ck_journal_entries_posted_je_must_balance",
        ),
    )
    op.create_index("ix_journal_entries_entry_number", "journal_entries", ["entry_number"])
    op.create_index(
        "ix_journal_entries_date_status", "journal_entries", ["entry_date", "status"]
    )
    op.create_index("ix_journal_entries_source", "journal_entries", ["source_type", "source_id"])
    op.create_index("ix_journal_entries_period", "journal_entries", ["period_id"])

    op.create_table(
        "journal_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "recipient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("debit", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("credit", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.UniqueConstraint(
            "journal_entry_id", "line_no", name="uq_journal_lines_entry_line"
        ),
        sa.CheckConstraint(
            "(debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0)",
            name="ck_journal_lines_journal_line_single_sided_positive",
        ),
    )
    op.create_index("ix_journal_lines_account", "journal_lines", ["account_id"])
    op.create_index("ix_journal_lines_recipient", "journal_lines", ["recipient_id"])

    op.create_table(
        "opening_import_batches",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("batch_code", sa.String(length=48), nullable=False, unique=True),
        sa.Column("import_type", sa.String(length=32), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=True),
        sa.Column("as_of_date", sa.Date(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_value", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "imported_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_opening_import_batches_type", "opening_import_batches", ["import_type"]
    )

    # Extend locations & inventory_items with GL account links
    op.add_column(
        "locations",
        sa.Column(
            "inventory_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    for col in (
        "inventory_account_id",
        "sales_account_id",
        "cogs_account_id",
        "expense_account_id",
    ):
        op.add_column(
            "inventory_items",
            sa.Column(
                col,
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("accounts.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )

    # Extend inventory_balances for separate per-warehouse WAC & in-transit quantities
    op.add_column(
        "inventory_balances",
        sa.Column("quantity_in_transit", sa.Numeric(14, 4), nullable=False, server_default="0"),
    )
    op.add_column(
        "inventory_balances",
        sa.Column("unit_cost", sa.Numeric(14, 4), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_inventory_balances_non_negative_in_transit",
        "inventory_balances",
        "quantity_in_transit >= 0",
    )
    op.create_check_constraint(
        "ck_inventory_balances_non_negative_balance_unit_cost",
        "inventory_balances",
        "unit_cost >= 0",
    )
    # Non-destructive backfill of per-warehouse unit_cost from existing inventory_items
    op.execute(
        """
        UPDATE inventory_balances ib
        SET unit_cost = ii.unit_cost
        FROM inventory_items ii
        WHERE ib.item_id = ii.id
        """
    )

    op.add_column(
        "stock_movements",
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    # Extend system_settings with accounting config
    op.add_column(
        "system_settings",
        sa.Column("fiscal_year_start_month", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "system_settings",
        sa.Column("accounting_go_live_date", sa.Date(), nullable=True),
    )
    for col in (
        "default_inventory_account_id",
        "default_grni_account_id",
        "default_ap_account_id",
        "default_ar_account_id",
        "default_sales_account_id",
        "default_cogs_account_id",
        "default_opening_equity_account_id",
        "default_retained_earnings_account_id",
        "default_inventory_adj_account_id",
        "default_bank_account_id",
    ):
        op.add_column(
            "system_settings",
            sa.Column(
                col,
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("accounts.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )


def downgrade() -> None:
    for col in (
        "default_bank_account_id",
        "default_inventory_adj_account_id",
        "default_retained_earnings_account_id",
        "default_opening_equity_account_id",
        "default_cogs_account_id",
        "default_sales_account_id",
        "default_ar_account_id",
        "default_ap_account_id",
        "default_grni_account_id",
        "default_inventory_account_id",
        "accounting_go_live_date",
        "fiscal_year_start_month",
    ):
        op.drop_column("system_settings", col)

    op.drop_column("stock_movements", "journal_entry_id")

    op.drop_constraint(
        "ck_inventory_balances_non_negative_balance_unit_cost",
        "inventory_balances",
        type_="check",
    )
    op.drop_constraint(
        "ck_inventory_balances_non_negative_in_transit",
        "inventory_balances",
        type_="check",
    )
    op.drop_column("inventory_balances", "unit_cost")
    op.drop_column("inventory_balances", "quantity_in_transit")

    for col in (
        "expense_account_id",
        "cogs_account_id",
        "sales_account_id",
        "inventory_account_id",
    ):
        op.drop_column("inventory_items", col)
    op.drop_column("locations", "inventory_account_id")

    op.drop_index("ix_opening_import_batches_type", table_name="opening_import_batches")
    op.drop_table("opening_import_batches")
    op.drop_index("ix_journal_lines_recipient", table_name="journal_lines")
    op.drop_index("ix_journal_lines_account", table_name="journal_lines")
    op.drop_table("journal_lines")
    op.drop_index("ix_journal_entries_period", table_name="journal_entries")
    op.drop_index("ix_journal_entries_source", table_name="journal_entries")
    op.drop_index("ix_journal_entries_date_status", table_name="journal_entries")
    op.drop_index("ix_journal_entries_entry_number", table_name="journal_entries")
    op.drop_table("journal_entries")
    op.drop_index("ix_accounting_periods_dates", table_name="accounting_periods")
    op.drop_table("accounting_periods")
    op.drop_table("fiscal_years")
    op.drop_index("ix_accounts_subtype", table_name="accounts")
    op.drop_index("ix_accounts_type_active", table_name="accounts")
    op.drop_index("ix_accounts_code", table_name="accounts")
    op.drop_table("accounts")
