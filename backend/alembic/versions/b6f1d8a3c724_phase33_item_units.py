"""phase 33: pack units (carton, dozen) and exact line money

- ``item_units``: packs of an item. The base unit stays ``inventory_items.unit_of_measure`` and
  has no row, so there is nothing to backfill.
- ``inventory_items.whole_units_only`` replaces the "unit is pcs" tests.
- Document lines remember what was typed (``entered_*``, ``unit_factor``). Every existing
  quantity, price and cost column keeps its meaning: per base unit.
- ``purchase_order_items.line_total`` and ``vendor_bill_lines.unreceived_excess_value`` store
  money that used to be rebuilt from quantity x unit price.
- ``purchase_return_lines.vendor_bill_line_id``, filled for old returns where only one bill line
  is possible.

The new columns and their backfills are checked before the migration commits.

The downgrade refuses when a line's money cannot be rebuilt from its base price (1,000.00 per
carton of 12 is 83.3333 each). Otherwise base quantities and prices stay correct. Lost: pack
units, the typed units on documents, and ``whole_units_only`` choices.

Revision ID: b6f1d8a3c724
Revises: e5c7a9d2b418
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6f1d8a3c724"
down_revision: str | None = "e5c7a9d2b418"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# table -> (base quantity column, typed price column)
ENTRY_TABLES: dict[str, tuple[str, str | None]] = {
    "purchase_order_items": ("quantity_ordered", "entered_unit_cost"),
    "purchase_order_receipt_lines": ("quantity_received", "entered_unit_cost"),
    "vendor_bill_lines": ("quantity", "entered_unit_price"),
    "purchase_return_lines": ("quantity", "entered_unit_price"),
    "quotation_lines": ("quantity", "entered_unit_price"),
    "sales_invoice_lines": ("quantity", "entered_unit_price"),
    "sales_return_lines": ("quantity", "entered_unit_price"),
    "stock_transfer_lines": ("quantity_requested", None),
    "stock_transfer_receipt_lines": ("quantity_received", None),
}

# (what, rows whose stored money is not quantity x unit price)
REBUILT_MONEY = (
    ("purchase order lines", "purchase_order_items", "line_total", "quantity_ordered * unit_cost"),
    (
        "vendor bill lines (billed before receipt)",
        "vendor_bill_lines",
        "unreceived_excess_value",
        "unreceived_excess_qty * unit_price",
    ),
)
TYPED_MONEY = (
    ("vendor bill lines", "vendor_bill_lines", "line_total", "quantity * unit_price"),
    ("quotation lines", "quotation_lines", "line_subtotal", "quantity * unit_price"),
    ("sales invoice lines", "sales_invoice_lines", "line_subtotal", "quantity * unit_price"),
    ("purchase return lines", "purchase_return_lines", "line_total", "quantity * return_unit_cost"),
    ("sales return lines", "sales_return_lines", "line_total", "quantity * return_unit_price"),
)


def _count(sql: str) -> int:
    return int(op.get_bind().scalar(sa.text(sql)) or 0)


def _check_backfill() -> None:
    for label, table, column, formula in REBUILT_MONEY:
        wrong = _count(
            f"SELECT count(*) FROM {table} WHERE {column} <> round({formula}, 4)"
        )
        difference = op.get_bind().scalar(
            sa.text(
                f"SELECT coalesce(sum({column}), 0) - coalesce(sum(round({formula}, 4)), 0) "
                f"FROM {table}"
            )
        )
        if wrong or difference:
            raise RuntimeError(f"{label}: {wrong} rows differ, total differs by {difference}")
    for table in ENTRY_TABLES:
        typed = _count(f"SELECT count(*) FROM {table} WHERE entered_unit_code IS NOT NULL")
        if typed:
            raise RuntimeError(f"{table}: {typed} old rows have a pack unit")


def upgrade() -> None:
    op.create_table(
        "item_units",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("unit_code", sa.String(24), nullable=False),
        sa.Column("factor_to_base", sa.Numeric(14, 6), nullable=False),
        sa.Column("is_purchase_default", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("is_sale_default", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("created_by", sa.UUID(), nullable=True),
        *(
            sa.Column(
                name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
            )
            for name in ("created_at", "updated_at")
        ),
        sa.CheckConstraint(
            "factor_to_base > 0 AND factor_to_base <> 1", name=op.f("ck_item_units_factor")
        ),
        sa.CheckConstraint(
            "unit_code = lower(unit_code) AND unit_code <> ''", name=op.f("ck_item_units_unit_code")
        ),
        sa.CheckConstraint(
            "is_active OR NOT (is_purchase_default OR is_sale_default)",
            name=op.f("ck_item_units_default_is_active"),
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["inventory_items.id"],
            name=op.f("fk_item_units_item_id_inventory_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_item_units_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_item_units")),
        sa.UniqueConstraint("item_id", "unit_code", name="uq_item_units_item_code"),
    )
    for flag in ("purchase", "sale"):
        op.create_index(
            f"uq_item_units_{flag}_default",
            "item_units",
            ["item_id"],
            unique=True,
            postgresql_where=sa.text(f"is_{flag}_default"),
        )

    op.add_column(
        "inventory_items",
        sa.Column("whole_units_only", sa.Boolean(), nullable=False, server_default="true"),
    )
    op.execute(
        "UPDATE inventory_items SET whole_units_only = false WHERE lower(unit_of_measure) <> 'pcs'"
    )

    for table, (_quantity, price) in ENTRY_TABLES.items():
        op.add_column(table, sa.Column("entered_unit_code", sa.String(24), nullable=True))
        op.add_column(table, sa.Column("unit_factor", sa.Numeric(14, 6), nullable=True))
        op.add_column(table, sa.Column("entered_quantity", sa.Numeric(14, 4), nullable=True))
        if price is not None:
            op.add_column(table, sa.Column(price, sa.Numeric(14, 4), nullable=True))

    op.add_column(
        "purchase_order_items", sa.Column("line_total", sa.Numeric(14, 4), nullable=True)
    )
    op.execute("UPDATE purchase_order_items SET line_total = round(quantity_ordered * unit_cost, 4)")
    op.alter_column("purchase_order_items", "line_total", nullable=False)
    op.add_column(
        "vendor_bill_lines",
        sa.Column(
            "unreceived_excess_value", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
    )
    op.execute(
        "UPDATE vendor_bill_lines SET unreceived_excess_value = "
        "round(unreceived_excess_qty * unit_price, 4) WHERE unreceived_excess_qty <> 0"
    )

    op.add_column(
        "purchase_return_lines", sa.Column("vendor_bill_line_id", sa.UUID(), nullable=True)
    )
    # The return was credited against the only line of its bill for that receipt line, or else
    # against the only line for that item.
    for match in (
        "b.po_receipt_line_id = l.po_receipt_line_id",
        "b.item_id = l.item_id",
    ):
        op.execute(
            f"""
            UPDATE purchase_return_lines t SET vendor_bill_line_id = m.bill_line_id
            FROM (
                SELECT l.id, (array_agg(b.id))[1] AS bill_line_id
                FROM purchase_return_lines l
                JOIN purchase_returns r ON r.id = l.purchase_return_id
                JOIN vendor_bill_lines b ON b.bill_id = r.vendor_bill_id AND {match}
                GROUP BY l.id
                HAVING count(*) = 1
            ) m
            WHERE m.id = t.id AND t.vendor_bill_line_id IS NULL
            """
        )

    _check_backfill()

    op.create_foreign_key(
        op.f("fk_purchase_return_lines_vendor_bill_line_id_vendor_bill_lines"),
        "purchase_return_lines",
        "vendor_bill_lines",
        ["vendor_bill_line_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_purchase_return_lines_bill_line", "purchase_return_lines", ["vendor_bill_line_id"]
    )
    op.create_check_constraint(
        op.f("ck_purchase_order_items_non_negative_po_line_total"),
        "purchase_order_items",
        "line_total >= 0",
    )
    op.create_check_constraint(
        op.f("ck_vendor_bill_lines_entry_needs_item"),
        "vendor_bill_lines",
        "entered_unit_code IS NULL OR item_id IS NOT NULL",
    )
    for table, (quantity, price) in ENTRY_TABLES.items():
        op.create_check_constraint(
            op.f(f"ck_{table}_entry_complete"),
            table,
            "num_nonnulls(entered_unit_code, unit_factor, entered_quantity) IN (0, 3)",
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_entry_matches_base"),
            table,
            f"entered_quantity IS NULL OR (unit_factor > 0 "
            f"AND {quantity} = entered_quantity * unit_factor)",
        )
        if price is not None:
            op.create_check_constraint(
                op.f(f"ck_{table}_entry_price"),
                table,
                f"({price} IS NULL) = (entered_unit_code IS NULL) AND ({price} IS NULL "
                f"OR {price} >= 0)",
            )


def downgrade() -> None:
    # Base-unit lines may differ for other reasons (discounted returns), so only typed lines count.
    for label, table, column, formula in REBUILT_MONEY + TYPED_MONEY:
        wrong = _count(
            f"SELECT count(*) FROM {table} WHERE {column} <> round({formula}, 4) "
            "AND entered_unit_code IS NOT NULL"
        )
        if wrong:
            raise RuntimeError(
                f"Cannot downgrade: {wrong} {label} hold money that quantity x unit price "
                "does not give (documents entered in pack units). Restore a backup instead."
            )

    op.drop_column("purchase_return_lines", "vendor_bill_line_id")
    op.drop_column("vendor_bill_lines", "unreceived_excess_value")
    op.drop_column("purchase_order_items", "line_total")
    for table, (_quantity, price) in ENTRY_TABLES.items():
        # Checks over several columns go away with any one of them.
        for column in ("entered_unit_code", "unit_factor", "entered_quantity", price):
            if column is not None:
                op.drop_column(table, column)
    op.drop_column("inventory_items", "whole_units_only")
    op.drop_table("item_units")
