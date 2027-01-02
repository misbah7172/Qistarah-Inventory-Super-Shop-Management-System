"""phase 43: indexes for columns that lists, reports and checks look up

Foreign keys have no index of their own in PostgreSQL, so "the payments of this invoice" or "the
sales of this item" read the whole table. Nothing else changes.

Revision ID: c4a8d2f6b317
Revises: b3f7a1c9e264
Create Date: 2027-01-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4a8d2f6b317"
down_revision: str | Sequence[str] | None = "b3f7a1c9e264"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES: list[tuple[str, str]] = [
    ("stock_movements", "location_id"),
    ("stock_movements", "created_at"),
    ("stock_movements", "journal_entry_id"),
    ("stock_movements", "reversed_movement_id"),
    ("sales_invoice_lines", "item_id"),
    ("sales_return_lines", "sales_invoice_line_id"),
    ("sales_return_lines", "item_id"),
    ("customer_payment_allocations", "invoice_id"),
    ("vendor_payment_allocations", "bill_id"),
    ("vendor_bill_lines", "po_item_id"),
    ("purchase_order_items", "item_id"),
    ("purchase_order_receipt_lines", "receipt_id"),
    ("purchase_order_receipt_lines", "po_item_id"),
    ("purchase_return_lines", "item_id"),
    ("stock_transfer_receipt_lines", "transfer_line_id"),
    ("journal_entries", "reversed_entry_id"),
]


def upgrade() -> None:
    for table, column in INDEXES:
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column])


def downgrade() -> None:
    for table, column in reversed(INDEXES):
        op.drop_index(op.f(f"ix_{table}_{column}"), table_name=table)
