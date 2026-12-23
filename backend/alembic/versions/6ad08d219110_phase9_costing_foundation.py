"""phase9_costing_foundation

Revision ID: 6ad08d219110
Revises: 5894f2133a95
Create Date: 2026-12-20 11:04:57.557386
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '6ad08d219110'
down_revision: str | Sequence[str] | None = '5894f2133a95'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "assembly_batches",
        sa.Column("unit_cost", sa.Numeric(precision=14, scale=4), nullable=True),
    )
    op.add_column(
        "assembly_batches",
        sa.Column("total_cost", sa.Numeric(precision=14, scale=4), nullable=True),
    )
    op.add_column(
        "inventory_items",
        sa.Column(
            "unit_cost",
            sa.Numeric(precision=14, scale=4),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "inventory_items",
        sa.Column("selling_price", sa.Numeric(precision=14, scale=4), nullable=True),
    )
    op.create_check_constraint(
        "non_negative_unit_cost",
        "inventory_items",
        "unit_cost >= 0",
    )
    op.add_column(
        "shipment_items",
        sa.Column("unit_cost", sa.Numeric(precision=14, scale=4), nullable=True),
    )
    op.add_column(
        "shipment_items",
        sa.Column("unit_price", sa.Numeric(precision=14, scale=4), nullable=True),
    )
    op.add_column(
        "stock_movements",
        sa.Column("unit_cost", sa.Numeric(precision=14, scale=4), nullable=True),
    )
    op.add_column(
        "stock_movements",
        sa.Column("total_cost", sa.Numeric(precision=14, scale=4), nullable=True),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "currency_code",
            sa.String(length=8),
            server_default="USD",
            nullable=False,
        ),
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "currency_symbol",
            sa.String(length=8),
            server_default="$",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("system_settings", "currency_symbol")
    op.drop_column("system_settings", "currency_code")
    op.drop_column("stock_movements", "total_cost")
    op.drop_column("stock_movements", "unit_cost")
    op.drop_column("shipment_items", "unit_price")
    op.drop_column("shipment_items", "unit_cost")
    op.drop_constraint("non_negative_unit_cost", "inventory_items", type_="check")
    op.drop_column("inventory_items", "selling_price")
    op.drop_column("inventory_items", "unit_cost")
    op.drop_column("assembly_batches", "total_cost")
    op.drop_column("assembly_batches", "unit_cost")
