"""phase 26: branch on documents, journals and stock movements

Revision ID: e3b8c1d4f270
Revises: d1a5b7c3e260
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e3b8c1d4f270"
down_revision: str | None = "d1a5b7c3e260"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HO = "(SELECT id FROM branches WHERE is_head_office LIMIT 1)"

# (table, second index column or None). Every row existing at upgrade time belongs to the
# head office except where the branch can be derived from a location (see below).
_HO_TABLES: list[tuple[str, str | None]] = [
    ("sales_invoices", "invoice_date"),
    ("quotations", "quote_date"),
    ("customer_payments", "payment_date"),
    ("sales_returns", "return_date"),
    ("purchase_orders", "order_date"),
    ("purchase_order_receipts", "receipt_date"),
    ("vendor_bills", "bill_date"),
    ("vendor_payments", "payment_date"),
    ("vendor_advances", "advance_date"),
    ("expenses", "expense_date"),
    ("purchase_returns", "return_date"),
    ("bank_transactions", "transaction_date"),
    ("bank_reconciliations", "statement_date"),
    ("recurring_templates", "next_run_date"),
]
# Tables whose branch is derived from the row's location (locations.branch_id is NOT NULL).
_LOCATION_TABLES: list[tuple[str, str]] = [
    ("stock_adjustments", "requested_at"),
    ("stock_movements", "created_at"),
]
# Journals: derived from their source document (see _backfill_journal_branches).
_JOURNAL_TABLES: list[tuple[str, str]] = [
    ("journal_entries", "entry_date"),
    ("journal_lines", "account_id"),
]
_ALL_TABLES = _HO_TABLES + _LOCATION_TABLES + _JOURNAL_TABLES


def _index_name(table: str, second: str | None) -> str:
    if second is None:
        return f"ix_{table}_branch_id"
    if second == "account_id":
        return f"ix_{table}_branch_account"
    return f"ix_{table}_branch_date"


def _add_branch_column(table: str) -> None:
    op.add_column(table, sa.Column("branch_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        f"fk_{table}_branch_id_branches",
        table,
        "branches",
        ["branch_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def _backfill_journal_branches() -> None:
    """Journal header branch = its source document's branch; default head office.

    Linkage used (see the services): stock adjustment approval/reversal journals are
    referenced by stock_adjustments.journal_entry_id / reversal_journal_entry_id; transfer
    dispatch, cancel (dispatch reversal) and shortfall journals by stock_transfers.*_journal_
    entry_id (all source branch: the shortfall loss is charged to the source branch);
    transfer receipt journals by stock_transfer_receipts.journal_entry_id (destination
    branch); direct ``adjust_stock`` journals have source_type 'stock_adjustment' and
    source_id = the stock movement id. Remaining reversals follow the journal they reverse.
    Lines then follow their header.

    Inter-branch transfers received before this revision keep their original two-line
    receipt journal (no Inter-branch Clearing lines are back-posted): each journal still
    balances per branch, but the in-transit account carries an offsetting balance between
    the two branches for that history.
    """
    op.add_column(
        "journal_entries", sa.Column("branch_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.execute(f"UPDATE journal_entries SET branch_id = {_HO}")
    op.execute(
        "UPDATE journal_entries je SET branch_id = sa.branch_id FROM stock_adjustments sa "
        "WHERE je.id IN (sa.journal_entry_id, sa.reversal_journal_entry_id)"
    )
    op.execute(
        "UPDATE journal_entries je SET branch_id = st.source_branch_id FROM stock_transfers st "
        "WHERE je.id IN (st.dispatch_journal_entry_id, st.cancel_journal_entry_id, "
        "st.shortfall_journal_entry_id)"
    )
    op.execute(
        "UPDATE journal_entries je SET branch_id = st.dest_branch_id "
        "FROM stock_transfer_receipts r JOIN stock_transfers st ON st.id = r.transfer_id "
        "WHERE je.id = r.journal_entry_id"
    )
    op.execute(
        "UPDATE journal_entries je SET branch_id = sm.branch_id FROM stock_movements sm "
        "WHERE je.source_type = 'stock_adjustment' AND je.source_id = sm.id::text"
    )
    op.execute(
        "UPDATE journal_entries je SET branch_id = orig.branch_id FROM journal_entries orig "
        "WHERE je.reversed_entry_id = orig.id AND je.source_type = 'reversal' "
        "AND je.branch_id <> orig.branch_id"
    )
    op.add_column(
        "journal_lines", sa.Column("branch_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.execute(
        "UPDATE journal_lines jl SET branch_id = je.branch_id "
        "FROM journal_entries je WHERE je.id = jl.journal_entry_id"
    )
    for table, _second in _JOURNAL_TABLES:
        op.create_foreign_key(
            f"fk_{table}_branch_id_branches",
            table,
            "branches",
            ["branch_id"],
            ["id"],
            ondelete="RESTRICT",
        )


def upgrade() -> None:
    for table, _second in _HO_TABLES:
        _add_branch_column(table)
        op.execute(f"UPDATE {table} SET branch_id = {_HO}")
    for table, _second in _LOCATION_TABLES:
        _add_branch_column(table)
        op.execute(
            f"UPDATE {table} t SET branch_id = l.branch_id "
            "FROM locations l WHERE l.id = t.location_id"
        )

    # Fixed assets: nullable branch (shared assets allowed later), existing rows -> HO.
    _add_branch_column("fixed_assets")
    op.execute(f"UPDATE fixed_assets SET branch_id = {_HO}")
    op.create_index("ix_fixed_assets_branch_id", "fixed_assets", ["branch_id"])

    # Stock transfers: source and destination branch from the two locations.
    for col, loc_col in (
        ("source_branch_id", "source_location_id"),
        ("dest_branch_id", "dest_location_id"),
    ):
        op.add_column(
            "stock_transfers", sa.Column(col, postgresql.UUID(as_uuid=True), nullable=True)
        )
        op.create_foreign_key(
            f"fk_stock_transfers_{col}_branches",
            "stock_transfers",
            "branches",
            [col],
            ["id"],
            ondelete="RESTRICT",
        )
        op.execute(
            f"UPDATE stock_transfers t SET {col} = l.branch_id "
            f"FROM locations l WHERE l.id = t.{loc_col}"
        )
        op.alter_column("stock_transfers", col, nullable=False)
    op.create_index(
        "ix_stock_transfers_source_branch_date",
        "stock_transfers",
        ["source_branch_id", "transfer_date"],
    )
    op.create_index(
        "ix_stock_transfers_dest_branch_date",
        "stock_transfers",
        ["dest_branch_id", "transfer_date"],
    )

    _backfill_journal_branches()

    for table, second in _ALL_TABLES:
        op.alter_column(table, "branch_id", nullable=False)
        op.create_index(_index_name(table, second), table, ["branch_id", second])

    # Inter-branch Clearing control account setting (the 1495 account itself is seeded by
    # bootstrap_accounting_defaults at startup, like the rest of the default chart).
    op.add_column(
        "system_settings",
        sa.Column(
            "default_interbranch_clearing_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "accounts.id",
                ondelete="SET NULL",
                name="fk_system_settings_interbranch_clearing_accounts",
            ),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("system_settings", "default_interbranch_clearing_account_id")

    op.drop_index("ix_stock_transfers_dest_branch_date", table_name="stock_transfers")
    op.drop_index("ix_stock_transfers_source_branch_date", table_name="stock_transfers")
    for col in ("dest_branch_id", "source_branch_id"):
        op.drop_constraint(
            f"fk_stock_transfers_{col}_branches", "stock_transfers", type_="foreignkey"
        )
        op.drop_column("stock_transfers", col)

    op.drop_index("ix_fixed_assets_branch_id", table_name="fixed_assets")
    op.drop_constraint("fk_fixed_assets_branch_id_branches", "fixed_assets", type_="foreignkey")
    op.drop_column("fixed_assets", "branch_id")

    for table, second in reversed(_ALL_TABLES):
        op.drop_index(_index_name(table, second), table_name=table)
        op.drop_constraint(f"fk_{table}_branch_id_branches", table, type_="foreignkey")
        op.drop_column(table, "branch_id")
