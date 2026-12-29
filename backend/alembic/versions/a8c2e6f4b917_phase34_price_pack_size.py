"""phase34 price pack size: every price of a pack remembers how many base units it was made for

Existing prices take the current size of their unit: a pack with a price in effect could not
change its size before this migration either.

Revision ID: a8c2e6f4b917
Revises: f3a9c5d7e214
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a8c2e6f4b917"
down_revision: str | Sequence[str] | None = "f3a9c5d7e214"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("LOCK TABLE item_units, item_prices IN SHARE ROW EXCLUSIVE MODE")
    op.add_column("item_prices", sa.Column("unit_factor", sa.Numeric(14, 6), nullable=True))
    op.execute(
        "UPDATE item_prices p SET unit_factor = u.factor_to_base "
        "FROM item_units u WHERE u.id = p.item_unit_id"
    )
    op.create_check_constraint(
        op.f("ck_item_prices_unit_factor"),
        "item_prices",
        "(item_unit_id IS NULL) = (unit_factor IS NULL) "
        "AND (unit_factor IS NULL OR unit_factor > 0)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_item_prices_unit_factor"), "item_prices")
    op.drop_column("item_prices", "unit_factor")
