"""Phase 13: Track incoming stock_movement_id on received serial units."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d8f3a1b9c210"
down_revision: str | Sequence[str] | None = "c4d82a91b7e0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "serial_units",
        sa.Column(
            "source_movement_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("stock_movements.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_serial_units_source_movement_id",
        "serial_units",
        ["source_movement_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_serial_units_source_movement_id", table_name="serial_units")
    op.drop_column("serial_units", "source_movement_id")
