"""Phase 20: ERP Phase 5a - bank transactions and bank statement reconciliation."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e7f2a5b4c160"
down_revision: str | Sequence[str] | None = "d6e1f4a3b950"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _fk(table: str, ondelete: str = "RESTRICT") -> sa.ForeignKey:
    return sa.ForeignKey(f"{table}.id", ondelete=ondelete)


def upgrade() -> None:
    op.create_table(
        "bank_transactions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("transaction_number", sa.String(48), nullable=False),
        sa.Column("transaction_type", sa.String(24), nullable=False),
        sa.Column("bank_account_id", UUID, _fk("accounts"), nullable=False),
        sa.Column("offset_account_id", UUID, _fk("accounts"), nullable=True),
        sa.Column("to_bank_account_id", UUID, _fk("accounts"), nullable=True),
        sa.Column("recipient_id", UUID, _fk("recipients"), nullable=True),
        sa.Column("payee_name", sa.String(160), nullable=True),
        sa.Column("transaction_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("reference_number", sa.String(128), nullable=True),
        sa.Column("memo", sa.Text(), nullable=True),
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
        sa.CheckConstraint("amount > 0", name="ck_bank_transactions_positive_bank_txn_amount"),
        sa.UniqueConstraint(
            "transaction_number", name="uq_bank_transactions_transaction_number"
        ),
    )
    op.create_index("ix_bank_transactions_account", "bank_transactions", ["bank_account_id"])
    op.create_index("ix_bank_transactions_date", "bank_transactions", ["transaction_date"])
    op.create_index(
        "ix_bank_transactions_transaction_number",
        "bank_transactions",
        ["transaction_number"],
    )

    op.create_table(
        "bank_reconciliations",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("bank_account_id", UUID, _fk("accounts"), nullable=False),
        sa.Column("statement_date", sa.Date(), nullable=False),
        sa.Column("beginning_balance", sa.Numeric(14, 4), nullable=False),
        sa.Column("statement_ending_balance", sa.Numeric(14, 4), nullable=False),
        sa.Column("cleared_deposits", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("cleared_payments", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("status", sa.String(24), nullable=False, server_default="in_progress"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("started_by", UUID, _fk("users"), nullable=False),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("completed_by", UUID, _fk("users"), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_by", UUID, _fk("users"), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("void_reason", sa.String(500), nullable=True),
    )
    op.create_index("ix_bank_recs_account", "bank_reconciliations", ["bank_account_id"])
    op.create_index(
        "uq_bank_recs_one_in_progress",
        "bank_reconciliations",
        ["bank_account_id"],
        unique=True,
        postgresql_where=sa.text("status = 'in_progress'"),
    )

    op.create_table(
        "bank_reconciliation_lines",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "reconciliation_id", UUID, _fk("bank_reconciliations", "CASCADE"), nullable=False
        ),
        sa.Column("journal_line_id", UUID, _fk("journal_lines"), nullable=False),
        sa.UniqueConstraint("journal_line_id", name="uq_bank_rec_lines_journal_line"),
    )
    op.create_index(
        "ix_bank_rec_lines_rec", "bank_reconciliation_lines", ["reconciliation_id"]
    )


def downgrade() -> None:
    op.drop_table("bank_reconciliation_lines")
    op.drop_index("uq_bank_recs_one_in_progress", table_name="bank_reconciliations")
    op.drop_table("bank_reconciliations")
    op.drop_table("bank_transactions")
