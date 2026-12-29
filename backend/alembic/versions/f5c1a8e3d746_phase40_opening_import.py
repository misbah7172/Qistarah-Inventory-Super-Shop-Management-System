"""phase 40: opening import, branch and undo

``opening_import_batches`` gets:

- ``branch_id``: NULL = the whole company (products, barcodes) or stock of several branches.
  Backfilled for stock from the movements of the import, for account balances (and for stock whose
  movements are gone) from the journal.
- ``undone_at``, ``undone_by``, ``undo_reason``, ``undo_journal_entry_id``: an opening stock import
  that was taken back.

The downgrade refuses while an import was undone, because the older version would show it as valid;
``alembic -x drop_undo=yes downgrade ...`` drops the marks. The reversal movements and journals do
not depend on them and stay correct.

Revision ID: f5c1a8e3d746
Revises: e2b7d4f1a693
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "f5c1a8e3d746"
down_revision: str | Sequence[str] | None = "e2b7d4f1a693"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
TABLE = "opening_import_batches"
CHECK = "ck_opening_import_batches_undone_together"
_LINKS = (("branch_id", "branches"), ("undone_by", "users"),
          ("undo_journal_entry_id", "journal_entries"))


def _foreign_key(column: str, target: str) -> str:
    return f"fk_{TABLE}_{column}_{target}"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("branch_id", UUID, nullable=True))
    op.add_column(TABLE, sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(TABLE, sa.Column("undone_by", UUID, nullable=True))
    op.add_column(TABLE, sa.Column("undo_reason", sa.Text(), nullable=True))
    op.add_column(TABLE, sa.Column("undo_journal_entry_id", UUID, nullable=True))
    for column, target in _LINKS:
        op.create_foreign_key(
            op.f(_foreign_key(column, target)), TABLE, target, [column], ["id"],
            ondelete="RESTRICT",
        )
    op.create_check_constraint(
        op.f(CHECK),
        TABLE,
        "(undone_at IS NULL) = (undone_by IS NULL) AND (undone_at IS NULL) = "
        "(undo_reason IS NULL) AND (undo_journal_entry_id IS NULL OR undone_at IS NOT NULL)",
    )
    op.execute(
        """
        WITH stock AS (
            SELECT reference_id, min(branch_id::text)::uuid AS branch_id,
                   count(DISTINCT branch_id) AS branches
            FROM stock_movements
            WHERE reference_type = 'opening' AND movement_type = 'opening_balance'
            GROUP BY reference_id
        ), found AS (
            SELECT b.id, CASE WHEN s.reference_id IS NULL THEN j.branch_id
                              WHEN s.branches = 1 THEN s.branch_id END AS branch_id
            FROM opening_import_batches b
            LEFT JOIN stock s ON s.reference_id = b.batch_code AND b.import_type = 'opening_stock'
            LEFT JOIN journal_entries j ON j.id = b.journal_entry_id
        )
        UPDATE opening_import_batches b SET branch_id = found.branch_id
        FROM found WHERE found.id = b.id AND found.branch_id IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    if context.get_x_argument(as_dictionary=True).get("drop_undo") != "yes":
        undone = op.get_bind().scalar(
            sa.text(f"SELECT count(*) FROM {TABLE} WHERE undone_at IS NOT NULL")
        )
        if undone:
            raise RuntimeError(
                f"The downgrade would show {undone} undone imports as valid. Use "
                "'alembic -x drop_undo=yes downgrade ...' to do it anyway"
            )
    op.drop_constraint(op.f(CHECK), TABLE, type_="check")
    for column, target in _LINKS:
        op.drop_constraint(op.f(_foreign_key(column, target)), TABLE, type_="foreignkey")
    for column in (
        "undo_journal_entry_id", "undo_reason", "undone_by", "undone_at", "branch_id"
    ):
        op.drop_column(TABLE, column)
