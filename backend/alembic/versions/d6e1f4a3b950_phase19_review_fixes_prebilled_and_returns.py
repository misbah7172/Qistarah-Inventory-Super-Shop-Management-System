"""Phase 19: review fixes - pre-billed receipt matching and return billed-qty tracking."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d6e1f4a3b950"
down_revision: str | Sequence[str] | None = "c5d9e3f2a840"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "purchase_order_receipt_lines",
        sa.Column("prebilled_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
    )
    op.add_column(
        "purchase_order_receipt_lines",
        sa.Column("prebilled_value", sa.Numeric(14, 4), nullable=False, server_default="0"),
    )
    op.add_column(
        "purchase_return_lines",
        sa.Column(
            "billed_qty_released", sa.Numeric(14, 4), nullable=False, server_default="0"
        ),
    )


def downgrade() -> None:
    op.drop_column("purchase_return_lines", "billed_qty_released")
    op.drop_column("purchase_order_receipt_lines", "prebilled_value")
    op.drop_column("purchase_order_receipt_lines", "prebilled_qty")
