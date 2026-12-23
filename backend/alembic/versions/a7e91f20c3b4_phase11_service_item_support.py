"""phase11_service_item_support

Revision ID: a7e91f20c3b4
Revises: 3f5294fababf
Create Date: 2026-12-20 14:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7e91f20c3b4"
down_revision: str | Sequence[str] | None = "3f5294fababf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "purchase_order_receipt_lines",
        "stock_movement_id",
        existing_type=sa.UUID(),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "purchase_order_receipt_lines",
        "stock_movement_id",
        existing_type=sa.UUID(),
        nullable=False,
    )
