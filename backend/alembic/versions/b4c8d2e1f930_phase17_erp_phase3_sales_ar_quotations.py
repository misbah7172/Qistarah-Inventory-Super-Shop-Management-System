"""Phase 17: ERP Phase 3 — Customers AR, Quotations, Sales Invoices, Customer Payments, Sales Returns."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b4c8d2e1f930"
down_revision: str | Sequence[str] | None = "a3b7c9d1e420"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Extend system_settings with Phase 3 prefixes and default accounts
    op.add_column(
        "system_settings",
        sa.Column(
            "quotation_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-QT",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "invoice_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-INV",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "customer_payment_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-RCPT",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "sales_return_prefix",
            sa.String(length=24),
            nullable=False,
            server_default="QST-SRET",
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "default_sni_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "default_sales_returns_account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    # 2. Extend shipments with GL journal & invoice link
    op.add_column(
        "shipments",
        sa.Column(
            "journal_entry_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("journal_entries.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "shipments",
        sa.Column("invoice_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    # 3. Quotations & lines
    op.create_table(
        "quotations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("quotation_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("quote_date", sa.Date(), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"),
        sa.Column("subtotal", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("discount_total", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("total", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column(
            "converted_invoice_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
            unique=True,
        ),
        sa.Column("terms", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("subtotal >= 0", name="non_negative_quote_subtotal"),
        sa.CheckConstraint("discount_total >= 0", name="non_negative_quote_discount"),
        sa.CheckConstraint("total >= 0", name="non_negative_quote_total"),
    )
    op.create_index("ix_quotations_quotation_number", "quotations", ["quotation_number"])
    op.create_index("ix_quotations_customer", "quotations", ["customer_id"])
    op.create_index("ix_quotations_status", "quotations", ["status"])
    op.create_index("ix_quotations_quote_date", "quotations", ["quote_date"])

    op.create_table(
        "quotation_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "quotation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("quotations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column(
            "item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("inventory_items.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column("unit_price", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "discount_percent", sa.Numeric(7, 4), nullable=False, server_default="0"
        ),
        sa.Column(
            "discount_amount", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column("line_subtotal", sa.Numeric(14, 4), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 4), nullable=False),
        sa.UniqueConstraint("quotation_id", "line_no", name="uq_quotation_lines_no"),
        sa.CheckConstraint("quantity > 0", name="positive_quote_line_qty"),
        sa.CheckConstraint("unit_price >= 0", name="non_negative_quote_line_price"),
        sa.CheckConstraint(
            "discount_percent >= 0 AND discount_percent <= 100",
            name="valid_quote_line_disc_pct",
        ),
        sa.CheckConstraint(
            "discount_amount >= 0", name="non_negative_quote_line_disc_amt"
        ),
        sa.CheckConstraint("line_total >= 0", name="non_negative_quote_line_total"),
    )

    # 4. Sales Invoices & lines
    op.create_table(
        "sales_invoices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("invoice_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "quotation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("quotations.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "shipment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("shipments.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "location_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("locations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"),
        sa.Column("subtotal", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("discount_total", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("total", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("amount_paid", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("amount_credited", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("total_cogs", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column(
            "credit_limit_overridden",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "credit_limit_approved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("credit_limit_override_reason", sa.String(length=500), nullable=True),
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
        sa.CheckConstraint("subtotal >= 0", name="non_negative_inv_subtotal"),
        sa.CheckConstraint("discount_total >= 0", name="non_negative_inv_discount"),
        sa.CheckConstraint("total >= 0", name="non_negative_inv_total"),
        sa.CheckConstraint("amount_paid >= 0", name="non_negative_inv_amount_paid"),
        sa.CheckConstraint(
            "amount_credited >= 0", name="non_negative_inv_amount_credited"
        ),
        sa.CheckConstraint(
            "amount_paid + amount_credited <= total", name="inv_paid_within_total"
        ),
    )
    op.create_index(
        "ix_sales_invoices_invoice_number", "sales_invoices", ["invoice_number"]
    )
    op.create_index("ix_sales_invoices_customer", "sales_invoices", ["customer_id"])
    op.create_index("ix_sales_invoices_status", "sales_invoices", ["status"])
    op.create_index("ix_sales_invoices_due_date", "sales_invoices", ["due_date"])
    op.create_index("ix_sales_invoices_date", "sales_invoices", ["invoice_date"])
    op.create_index(
        "uq_sales_invoices_active_quotation",
        "sales_invoices",
        ["quotation_id"],
        unique=True,
        postgresql_where=sa.text("quotation_id IS NOT NULL AND status <> 'reversed'"),
    )
    op.create_index(
        "uq_sales_invoices_active_shipment",
        "sales_invoices",
        ["shipment_id"],
        unique=True,
        postgresql_where=sa.text("shipment_id IS NOT NULL AND status <> 'reversed'"),
    )

    op.create_table(
        "sales_invoice_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "invoice_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sales_invoices.id", ondelete="CASCADE"),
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
            "shipment_item_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("shipment_items.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "stock_movement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_movements.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "quantity_returned", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column("unit_price", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "discount_percent", sa.Numeric(7, 4), nullable=False, server_default="0"
        ),
        sa.Column(
            "discount_amount", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column("line_subtotal", sa.Numeric(14, 4), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "cogs_unit_cost", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column("cogs_total", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column(
            "serial_numbers",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.UniqueConstraint("invoice_id", "line_no", name="uq_sales_invoice_lines_no"),
        sa.CheckConstraint("quantity > 0", name="positive_inv_line_qty"),
        sa.CheckConstraint("unit_price >= 0", name="non_negative_inv_line_price"),
        sa.CheckConstraint(
            "discount_percent >= 0 AND discount_percent <= 100",
            name="valid_inv_line_disc_pct",
        ),
        sa.CheckConstraint(
            "discount_amount >= 0", name="non_negative_inv_line_disc_amt"
        ),
        sa.CheckConstraint("line_total >= 0", name="non_negative_inv_line_total"),
        sa.CheckConstraint(
            "quantity_returned >= 0", name="non_negative_inv_line_qty_returned"
        ),
    )

    # 5. Customer Payments & allocations
    op.create_table(
        "customer_payments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("payment_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column(
            "deposit_account_id",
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
        sa.CheckConstraint("total_amount > 0", name="positive_customer_payment_amount"),
    )
    op.create_index(
        "ix_customer_payments_payment_number", "customer_payments", ["payment_number"]
    )
    op.create_index(
        "ix_customer_payments_customer", "customer_payments", ["customer_id"]
    )
    op.create_index("ix_customer_payments_date", "customer_payments", ["payment_date"])

    op.create_table(
        "customer_payment_allocations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "payment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customer_payments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "invoice_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("amount_applied", sa.Numeric(14, 4), nullable=False),
        sa.UniqueConstraint(
            "payment_id", "invoice_id", name="uq_customer_payment_invoice"
        ),
        sa.CheckConstraint("amount_applied > 0", name="positive_cust_alloc_amount"),
    )

    # 6. Sales Returns & lines
    op.create_table(
        "sales_returns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("return_number", sa.String(length=48), nullable=False, unique=True),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("recipients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "sales_invoice_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sales_invoices.id", ondelete="RESTRICT"),
            nullable=False,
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
        sa.Column(
            "total_cogs_restored", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column(
            "total_shrinkage_loss", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="posted"),
        sa.Column(
            "credit_applied_to_invoice",
            sa.Numeric(14, 4),
            nullable=False,
            server_default="0",
        ),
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
        sa.CheckConstraint("total_amount >= 0", name="non_negative_sales_return_total"),
    )
    op.create_index("ix_sales_returns_return_number", "sales_returns", ["return_number"])
    op.create_index("ix_sales_returns_customer", "sales_returns", ["customer_id"])
    op.create_index("ix_sales_returns_invoice", "sales_returns", ["sales_invoice_id"])

    op.create_table(
        "sales_return_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "sales_return_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sales_returns.id", ondelete="CASCADE"),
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
            "sales_invoice_line_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sales_invoice_lines.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "stock_movement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_movements.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "condition",
            sa.String(length=24),
            nullable=False,
            server_default="good_condition",
        ),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column("return_unit_price", sa.Numeric(14, 4), nullable=False),
        sa.Column("line_total", sa.Numeric(14, 4), nullable=False),
        sa.Column("cogs_unit_cost", sa.Numeric(14, 4), nullable=False),
        sa.Column("cogs_total", sa.Numeric(14, 4), nullable=False),
        sa.Column(
            "serial_numbers",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.UniqueConstraint("sales_return_id", "line_no", name="uq_sales_return_lines_no"),
        sa.CheckConstraint("quantity > 0", name="positive_sales_return_qty"),
        sa.CheckConstraint(
            "return_unit_price >= 0", name="non_negative_sales_return_price"
        ),
    )


def downgrade() -> None:
    op.drop_table("sales_return_lines")
    op.drop_index("ix_sales_returns_invoice", table_name="sales_returns")
    op.drop_index("ix_sales_returns_customer", table_name="sales_returns")
    op.drop_index("ix_sales_returns_return_number", table_name="sales_returns")
    op.drop_table("sales_returns")

    op.drop_table("customer_payment_allocations")
    op.drop_index("ix_customer_payments_date", table_name="customer_payments")
    op.drop_index("ix_customer_payments_customer", table_name="customer_payments")
    op.drop_index("ix_customer_payments_payment_number", table_name="customer_payments")
    op.drop_table("customer_payments")

    op.drop_table("sales_invoice_lines")
    op.drop_index("uq_sales_invoices_active_shipment", table_name="sales_invoices")
    op.drop_index("uq_sales_invoices_active_quotation", table_name="sales_invoices")
    op.drop_index("ix_sales_invoices_date", table_name="sales_invoices")
    op.drop_index("ix_sales_invoices_due_date", table_name="sales_invoices")
    op.drop_index("ix_sales_invoices_status", table_name="sales_invoices")
    op.drop_index("ix_sales_invoices_customer", table_name="sales_invoices")
    op.drop_index("ix_sales_invoices_invoice_number", table_name="sales_invoices")
    op.drop_table("sales_invoices")

    op.drop_table("quotation_lines")
    op.drop_index("ix_quotations_quote_date", table_name="quotations")
    op.drop_index("ix_quotations_status", table_name="quotations")
    op.drop_index("ix_quotations_customer", table_name="quotations")
    op.drop_index("ix_quotations_quotation_number", table_name="quotations")
    op.drop_table("quotations")

    op.drop_column("shipments", "invoice_id")
    op.drop_column("shipments", "journal_entry_id")

    op.drop_column("system_settings", "default_sales_returns_account_id")
    op.drop_column("system_settings", "default_sni_account_id")
    op.drop_column("system_settings", "sales_return_prefix")
    op.drop_column("system_settings", "customer_payment_prefix")
    op.drop_column("system_settings", "invoice_prefix")
    op.drop_column("system_settings", "quotation_prefix")
