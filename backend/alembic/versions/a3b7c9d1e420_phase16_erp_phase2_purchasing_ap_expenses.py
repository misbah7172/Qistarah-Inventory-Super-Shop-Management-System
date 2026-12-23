"""Phase 16: ERP Phase 2 — PO Receiving GL, Payables, Vendor Bills, Payments, Expenses, Returns."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a3b7c9d1e420"
down_revision: str | Sequence[str] | None = "f2a9d3c4b510"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Extend recipients (vendors/customers)
    op.add_column("recipients", sa.Column("tax_number", sa.String(length=64), nullable=True))
    op.add_column(
        "recipients",
        sa.Column(
            "payment_terms_days", sa.Integer(), nullable=False, server_default="30"
        ),
    )
    op.add_column(
        "recipients",
        sa.Column("credit_limit", sa.Numeric(14, 4), nullable=True),
    )
    op.add_column(
        "recipients",
        sa.Column(
            "default_currency",
            sa.String(length=8),
            nullable=False,
            server_default="USD",
        ),
    )

    # 2. Extend purchase order items, receipts, and receipt lines
    op.add_column(
        "purchase_order_items",
        sa.Column(
            "quantity_billed", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "purchase_order_items",
        sa.Column(
            "quantity_returned", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
    )
    op.create_check_constraint(
        "non_negative_po_qty_billed", "purchase_order_items", "quantity_billed >= 0"
    )
    op.create_check_constraint(
        "non_negative_po_qty_returned", "purchase_order_items", "quantity_returned >= 0"
    )

    op.add_column(
        "purchase_order_receipts",
        sa.Column(
            "receipt_date",
            sa.Date(),
            nullable=False,
            server_default=sa.text("CURRENT_DATE"),
        ),
    )
    op.add_column(
        "purchase_order_receipts",
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "purchase_order_receipts",
        sa.Column(
            "over_received_approved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "purchase_order_receipts",
        sa.Column("over_receive_reason", sa.String(length=500), nullable=True),
    )

    op.add_column(
        "purchase_order_receipt_lines",
        sa.Column(
            "quantity_billed", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "purchase_order_receipt_lines",
        sa.Column(
            "quantity_returned", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
    )
    op.create_check_constraint(
        "non_negative_po_receipt_qty_billed",
        "purchase_order_receipt_lines",
        "quantity_billed >= 0",
    )
    op.create_check_constraint(
        "non_negative_po_receipt_qty_returned",
        "purchase_order_receipt_lines",
        "quantity_returned >= 0",
    )

    # 3. Extend system_settings with Phase 2 prefixes and default accounts
    op.add_column(
        "system_settings",
        sa.Column(
            "bill_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-BILL",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "bill_payment_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-PAY",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "expense_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-EXP",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "purchase_return_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-PRET",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "default_ppv_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "default_unbilled_clearing_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    # 4. Vendor bills & lines
    op.create_table(
        "vendor_bills",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("bill_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "vendor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "purchase_order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("purchase_orders.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("vendor_invoice_number", sa.String(length=128), nullable=True),
        sa.Column("bill_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"),
        sa.Column("subtotal", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("total", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("amount_paid", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column(
            "amount_credited", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column(
            "has_discrepancy",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("discrepancy_notes", sa.Text(), nullable=True),
        sa.Column(
            "discrepancy_approved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("discrepancy_override_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "reversal_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "reversed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversal_reason", sa.String(length=500), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("subtotal >= 0", name="non_negative_bill_subtotal"),
        sa.CheckConstraint("total >= 0", name="non_negative_bill_total"),
        sa.CheckConstraint("amount_paid >= 0", name="non_negative_bill_amount_paid"),
        sa.CheckConstraint(
            "amount_credited >= 0", name="non_negative_bill_amount_credited"
        ),
        sa.CheckConstraint(
            "amount_paid + amount_credited <= total", name="bill_paid_within_total"
        ),
    )
    op.create_index("ix_vendor_bills_bill_number", "vendor_bills", ["bill_number"])
    op.create_index("ix_vendor_bills_vendor", "vendor_bills", ["vendor_id"])
    op.create_index("ix_vendor_bills_status", "vendor_bills", ["status"])
    op.create_index("ix_vendor_bills_po", "vendor_bills", ["purchase_order_id"])
    op.create_index("ix_vendor_bills_due_date", "vendor_bills", ["due_date"])

    op.create_table(
        "vendor_bill_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "bill_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("vendor_bills.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column(
            "po_receipt_line_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("purchase_order_receipt_lines.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "po_item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("purchase_order_items.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column("unit_price", sa.Numeric(14, 4), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "matched_receipt_qty",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "unreceived_excess_qty",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "qty_discrepancy",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "price_discrepancy",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("expected_unit_cost", sa.Numeric(14, 4), nullable=True),
        sa.Column(
            "price_variance_amount",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "inventory_reval_amount",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "ppv_amount", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.UniqueConstraint("bill_id", "line_no", name="uq_vendor_bill_lines_line_no"),
        sa.CheckConstraint("quantity > 0", name="positive_bill_line_qty"),
        sa.CheckConstraint("unit_price >= 0", name="non_negative_bill_line_price"),
        sa.CheckConstraint("line_total >= 0", name="non_negative_bill_line_total"),
    )
    op.create_index(
        "ix_vendor_bill_lines_receipt_line",
        "vendor_bill_lines",
        ["po_receipt_line_id"],
    )

    # 5. Vendor payments & allocations
    op.create_table(
        "vendor_payments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("payment_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "vendor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column(
            "payment_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "payment_method",
            sa.String(length=24),
            nullable=False,
            server_default="bank_transfer",
        ),
        sa.Column("reference_number", sa.String(length=128), nullable=True),
        sa.Column("total_amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="posted"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "reversal_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "reversed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversal_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_by",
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
        sa.CheckConstraint("total_amount > 0", name="positive_vendor_payment_amount"),
    )
    op.create_index(
        "ix_vendor_payments_payment_number", "vendor_payments", ["payment_number"]
    )
    op.create_index("ix_vendor_payments_vendor", "vendor_payments", ["vendor_id"])
    op.create_index("ix_vendor_payments_date", "vendor_payments", ["payment_date"])

    op.create_table(
        "vendor_payment_allocations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "payment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("vendor_payments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "bill_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("vendor_bills.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("amount_applied", sa.Numeric(14, 4), nullable=False),
        sa.UniqueConstraint("payment_id", "bill_id", name="uq_vendor_payment_bill"),
        sa.CheckConstraint("amount_applied > 0", name="positive_payment_allocation_amount"),
    )

    # 6. Immediate Expenses & lines
    op.create_table(
        "expenses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("expense_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "vendor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("payee_name", sa.String(length=160), nullable=False),
        sa.Column("expense_date", sa.Date(), nullable=False),
        sa.Column(
            "payment_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "payment_method",
            sa.String(length=24),
            nullable=False,
            server_default="bank_transfer",
        ),
        sa.Column("reference_number", sa.String(length=128), nullable=True),
        sa.Column("total_amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="posted"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "reversal_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "reversed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversal_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_by",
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
        sa.CheckConstraint("total_amount > 0", name="positive_expense_total"),
    )
    op.create_index("ix_expenses_expense_number", "expenses", ["expense_number"])
    op.create_index("ix_expenses_vendor", "expenses", ["vendor_id"])
    op.create_index("ix_expenses_date", "expenses", ["expense_date"])
    op.create_index("ix_expenses_status", "expenses", ["status"])

    op.create_table(
        "expense_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "expense_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("expenses.id", ondelete="CASCADE"),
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
            "location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.UniqueConstraint("expense_id", "line_no", name="uq_expense_lines_line_no"),
        sa.CheckConstraint("amount > 0", name="positive_expense_line_amount"),
    )

    # 7. Purchase Returns & lines
    op.create_table(
        "purchase_returns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("return_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "vendor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "purchase_order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("purchase_orders.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "vendor_bill_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("vendor_bills.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("return_date", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="posted"),
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "reversal_journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "reversed_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversal_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_by",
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
        sa.CheckConstraint("total_amount >= 0", name="non_negative_purchase_return_total"),
    )
    op.create_index(
        "ix_purchase_returns_return_number", "purchase_returns", ["return_number"]
    )
    op.create_index("ix_purchase_returns_vendor", "purchase_returns", ["vendor_id"])
    op.create_index("ix_purchase_returns_po", "purchase_returns", ["purchase_order_id"])
    op.create_index("ix_purchase_returns_bill", "purchase_returns", ["vendor_bill_id"])

    op.create_table(
        "purchase_return_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "purchase_return_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("purchase_returns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "po_receipt_line_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("purchase_order_receipt_lines.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "stock_movement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_movements.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column("return_unit_cost", sa.Numeric(14, 4), nullable=False),
        sa.Column("inventory_unit_cost", sa.Numeric(14, 4), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "credit_target",
            sa.String(length=16),
            nullable=False,
            server_default="ap",
        ),
        sa.Column(
            "serial_numbers",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.UniqueConstraint(
            "purchase_return_id", "line_no", name="uq_purchase_return_lines_no"
        ),
        sa.CheckConstraint("quantity > 0", name="positive_purchase_return_qty"),
        sa.CheckConstraint(
            "return_unit_cost >= 0", name="non_negative_purchase_return_cost"
        ),
    )


def downgrade() -> None:
    op.drop_table("purchase_return_lines")
    op.drop_index("ix_purchase_returns_bill", table_name="purchase_returns")
    op.drop_index("ix_purchase_returns_po", table_name="purchase_returns")
    op.drop_index("ix_purchase_returns_vendor", table_name="purchase_returns")
    op.drop_index("ix_purchase_returns_return_number", table_name="purchase_returns")
    op.drop_table("purchase_returns")

    op.drop_table("expense_lines")
    op.drop_index("ix_expenses_status", table_name="expenses")
    op.drop_index("ix_expenses_date", table_name="expenses")
    op.drop_index("ix_expenses_vendor", table_name="expenses")
    op.drop_index("ix_expenses_expense_number", table_name="expenses")
    op.drop_table("expenses")

    op.drop_table("vendor_payment_allocations")
    op.drop_index("ix_vendor_payments_date", table_name="vendor_payments")
    op.drop_index("ix_vendor_payments_vendor", table_name="vendor_payments")
    op.drop_index("ix_vendor_payments_payment_number", table_name="vendor_payments")
    op.drop_table("vendor_payments")

    op.drop_index("ix_vendor_bill_lines_receipt_line", table_name="vendor_bill_lines")
    op.drop_table("vendor_bill_lines")
    op.drop_index("ix_vendor_bills_due_date", table_name="vendor_bills")
    op.drop_index("ix_vendor_bills_po", table_name="vendor_bills")
    op.drop_index("ix_vendor_bills_status", table_name="vendor_bills")
    op.drop_index("ix_vendor_bills_vendor", table_name="vendor_bills")
    op.drop_index("ix_vendor_bills_bill_number", table_name="vendor_bills")
    op.drop_table("vendor_bills")

    op.drop_column("system_settings", "default_unbilled_clearing_account_id")
    op.drop_column("system_settings", "default_ppv_account_id")
    op.drop_column("system_settings", "purchase_return_prefix")
    op.drop_column("system_settings", "expense_prefix")
    op.drop_column("system_settings", "bill_payment_prefix")
    op.drop_column("system_settings", "bill_prefix")

    op.drop_constraint(
        "non_negative_po_receipt_qty_returned",
        "purchase_order_receipt_lines",
        type_="check",
    )
    op.drop_constraint(
        "non_negative_po_receipt_qty_billed",
        "purchase_order_receipt_lines",
        type_="check",
    )
    op.drop_column("purchase_order_receipt_lines", "quantity_returned")
    op.drop_column("purchase_order_receipt_lines", "quantity_billed")

    op.drop_column("purchase_order_receipts", "over_receive_reason")
    op.drop_column("purchase_order_receipts", "over_received_approved_by")
    op.drop_column("purchase_order_receipts", "journal_entry_id")
    op.drop_column("purchase_order_receipts", "receipt_date")

    op.drop_constraint(
        "non_negative_po_qty_returned", "purchase_order_items", type_="check"
    )
    op.drop_constraint(
        "non_negative_po_qty_billed", "purchase_order_items", type_="check"
    )
    op.drop_column("purchase_order_items", "quantity_returned")
    op.drop_column("purchase_order_items", "quantity_billed")

    op.drop_column("recipients", "default_currency")
    op.drop_column("recipients", "credit_limit")
    op.drop_column("recipients", "payment_terms_days")
    op.drop_column("recipients", "tax_number")
