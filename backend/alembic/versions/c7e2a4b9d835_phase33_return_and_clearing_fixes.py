"""phase 33 fixes: value released from Unbilled Clearing, returns with a typed price

- ``vendor_bill_lines.clearing_released_value``: what reversing the bill took out of Unbilled
  Clearing. It can differ from ``unreceived_excess_value`` when goods were received in between.
  Old reversals always released the full value.
- ``price_typed`` on return lines: the credit is not the returned share of the invoice or bill
  line. For old returns it is taken from the amounts, allowing for a price rounded to 4 decimals.

- Serialized items take whole units only, whatever their base unit.

The downgrade refuses when a reversal released another value than was billed, because the older
code would then compute a wrong Unbilled Clearing balance.

Revision ID: c7e2a4b9d835
Revises: b6f1d8a3c724
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7e2a4b9d835"
down_revision: str | None = "b6f1d8a3c724"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# return lines -> (source lines, link column)
RETURN_LINES = {
    "purchase_return_lines": ("vendor_bill_lines", "vendor_bill_line_id"),
    "sales_return_lines": ("sales_invoice_lines", "sales_invoice_line_id"),
}


def upgrade() -> None:
    op.add_column(
        "vendor_bill_lines",
        sa.Column(
            "clearing_released_value", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
    )
    op.execute(
        """
        UPDATE vendor_bill_lines l SET clearing_released_value = l.unreceived_excess_value
        FROM vendor_bills b WHERE b.id = l.bill_id AND b.status = 'reversed'
        """
    )
    for table, (source, link) in RETURN_LINES.items():
        op.add_column(
            table, sa.Column("price_typed", sa.Boolean(), nullable=False, server_default="false")
        )
        op.execute(
            f"""
            UPDATE {table} t SET price_typed = true FROM {source} s
            WHERE s.id = t.{link} AND s.quantity > 0
              AND abs(t.line_total - s.line_total * t.quantity / s.quantity)
                  > 0.00005 * t.quantity + 0.0001
            """
        )
    op.execute(
        "UPDATE inventory_items SET whole_units_only = true "
        "WHERE is_serialized AND NOT whole_units_only"
    )


def downgrade() -> None:
    changed = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM vendor_bill_lines l JOIN vendor_bills b ON b.id = l.bill_id "
            "WHERE b.status = 'reversed' "
            "AND l.clearing_released_value <> l.unreceived_excess_value"
        )
    )
    if changed:
        raise RuntimeError(
            f"{changed} reversed bill lines released another value from Unbilled Clearing than "
            "was billed; the older version cannot represent that"
        )
    for table in RETURN_LINES:
        op.drop_column(table, "price_typed")
    op.drop_column("vendor_bill_lines", "clearing_released_value")
