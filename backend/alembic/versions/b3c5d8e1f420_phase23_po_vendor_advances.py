"""Phase 23: vendor advances (prepayments) against purchase orders."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b3c5d8e1f420"
down_revision: str | Sequence[str] | None = "a9b4c7d6e380"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def _fk(table: str) -> sa.ForeignKey:
    return sa.ForeignKey(f"{table}.id", ondelete="RESTRICT")


def upgrade() -> None:
    op.create_table(
        "vendor_advances",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("advance_number", sa.String(48), nullable=False),
        sa.Column("vendor_id", UUID, _fk("recipients"), nullable=False),
        sa.Column("purchase_order_id", UUID, _fk("purchase_orders"), nullable=False),
        sa.Column("advance_date", sa.Date(), nullable=False),
        sa.Column("payment_account_id", UUID, _fk("accounts"), nullable=False),
        sa.Column("advance_account_id", UUID, _fk("accounts"), nullable=False),
        sa.Column("payment_method", sa.String(32), nullable=False),
        sa.Column("reference_number", sa.String(128), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("amount_applied", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("amount_refunded", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("status", sa.String(24), nullable=False, server_default="open"),
        sa.Column("journal_entry_id", UUID, _fk("journal_entries"), nullable=False),
        sa.Column("refund_date", sa.Date(), nullable=True),
        sa.Column("refund_account_id", UUID, _fk("accounts"), nullable=True),
        sa.Column("refund_journal_entry_id", UUID, _fk("journal_entries"), nullable=True),
        sa.Column("refund_reference", sa.String(128), nullable=True),
        sa.Column("refunded_by", UUID, _fk("users"), nullable=True),
        sa.Column("reversal_journal_entry_id", UUID, _fk("journal_entries"), nullable=True),
        sa.Column("reversal_reason", sa.String(500), nullable=True),
        sa.Column("reversed_by", UUID, _fk("users"), nullable=True),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", UUID, _fk("users"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("advance_number", name="uq_vendor_advances_advance_number"),
        sa.CheckConstraint("amount > 0", name="ck_vendor_advances_positive_vendor_advance_amount"),
        sa.CheckConstraint(
            "amount_applied >= 0", name="ck_vendor_advances_non_negative_vendor_advance_applied"
        ),
        sa.CheckConstraint(
            "amount_refunded >= 0", name="ck_vendor_advances_non_negative_vendor_advance_refunded"
        ),
        sa.CheckConstraint(
            "amount_applied + amount_refunded <= amount",
            name="ck_vendor_advances_vendor_advance_used_within_amount",
        ),
    )
    op.create_index("ix_vendor_advances_po", "vendor_advances", ["purchase_order_id"])
    op.create_index("ix_vendor_advances_vendor", "vendor_advances", ["vendor_id"])

    op.create_table(
        "vendor_advance_applications",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("advance_id", UUID, _fk("vendor_advances"), nullable=False),
        sa.Column("bill_id", UUID, _fk("vendor_bills"), nullable=False),
        sa.Column("application_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("journal_entry_id", UUID, _fk("journal_entries"), nullable=False),
        sa.Column("is_reversed", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("reversal_journal_entry_id", UUID, _fk("journal_entries"), nullable=True),
        sa.Column("reversed_by", UUID, _fk("users"), nullable=True),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", UUID, _fk("users"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "amount > 0", name="ck_vendor_advance_applications_positive_application_amount"
        ),
    )
    op.create_index(
        "ix_vendor_advance_applications_advance", "vendor_advance_applications", ["advance_id"]
    )
    op.create_index(
        "ix_vendor_advance_applications_bill", "vendor_advance_applications", ["bill_id"]
    )


def downgrade() -> None:
    op.drop_table("vendor_advance_applications")
    op.drop_table("vendor_advances")
