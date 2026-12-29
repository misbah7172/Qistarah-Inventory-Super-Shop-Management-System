"""phase 39: stock take

- ``stock_counts``: a count of one location; one open count per location (partial unique index).
- ``stock_count_lines``: one row per item with the counted, expected and different quantity.
- ``stock_count_entries``: who counted what and when; never changed, only voided.
- ``stock:count`` and ``stock:count_approve`` (both known since phase 27) for the seeded
  ``branch_manager`` role (owner decision), with ``role.system_grant`` audit rows (actor NULL =
  system).

Nothing is backfilled. The downgrade refuses while there are counts;
``alembic -x drop_counts=yes downgrade ...`` drops them. Adjustments, journals and batch moves of
posted counts do not depend on them and stay correct. It revokes only the grants this migration
added.

Revision ID: e2b7d4f1a693
Revises: c6d2f9a8e314
Create Date: 2026-12-29
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "e2b7d4f1a693"
down_revision: str | Sequence[str] | None = "c6d2f9a8e314"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
QTY = sa.Numeric(14, 4)
MOMENT = sa.DateTime(timezone=True)
_MIGRATION = "phase39_stock_counts"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [
    ("branch_manager", "stock:count"),
    ("branch_manager", "stock:count_approve"),
]


def _foreign_keys(table: str, *targets: tuple[str, str]) -> list[sa.ForeignKeyConstraint]:
    return [
        sa.ForeignKeyConstraint(
            [column],
            [f"{target}.id"],
            name=op.f(f"fk_{table}_{column}_{target}"),
            ondelete="RESTRICT",
        )
        for column, target in targets
    ]


def _checks(table: str, **checks: str) -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint(sql, name=op.f(f"ck_{table}_{name}")) for name, sql in checks.items()
    ]


def _flag(name: str, default: bool = False) -> sa.Column[bool]:
    return sa.Column(
        name, sa.Boolean(), server_default=sa.true() if default else sa.false(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "stock_counts",
        sa.Column("id", UUID, nullable=False),
        sa.Column("number", sa.String(64), nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("location_id", UUID, nullable=False),
        sa.Column("scope_kind", sa.String(16), nullable=False),
        sa.Column("category_ids", JSONB, nullable=True),
        _flag("is_blind", True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("created_at", MOMENT, server_default=sa.func.now(), nullable=False),
        sa.Column("submitted_by", UUID, nullable=True),
        sa.Column("submitted_at", MOMENT, nullable=True),
        sa.Column("approved_by", UUID, nullable=True),
        sa.Column("approved_at", MOMENT, nullable=True),
        sa.Column("cancelled_by", UUID, nullable=True),
        sa.Column("cancelled_at", MOMENT, nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column("decision_notes", sa.Text(), nullable=True),
        sa.Column("stock_adjustment_id", UUID, nullable=True),
        *_checks(
            "stock_counts",
            status_values="status IN ('counting', 'submitted', 'posted', 'cancelled')",
            scope_kind_values="scope_kind IN ('all', 'categories', 'chosen')",
            submitted_has_submitter=(
                "status NOT IN ('submitted', 'posted') OR submitted_by IS NOT NULL"
            ),
            posted_has_approver="status <> 'posted' OR approved_by IS NOT NULL",
        ),
        *_foreign_keys(
            "stock_counts",
            ("branch_id", "branches"),
            ("location_id", "locations"),
            ("created_by", "users"),
            ("submitted_by", "users"),
            ("approved_by", "users"),
            ("cancelled_by", "users"),
            ("stock_adjustment_id", "stock_adjustments"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_counts")),
        sa.UniqueConstraint("number", name=op.f("uq_stock_counts_number")),
        sa.UniqueConstraint(
            "stock_adjustment_id", name=op.f("uq_stock_counts_stock_adjustment_id")
        ),
    )
    op.create_index(
        "uq_stock_counts_open_location",
        "stock_counts",
        ["location_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('counting', 'submitted')"),
    )
    op.create_index("ix_stock_counts_branch_created", "stock_counts", ["branch_id", "created_at"])

    op.create_table(
        "stock_count_lines",
        sa.Column("id", UUID, nullable=False),
        sa.Column("count_id", UUID, nullable=False),
        sa.Column("item_id", UUID, nullable=False),
        _flag("is_found"),
        _flag("track_batch"),
        _flag("track_expiry"),
        sa.Column("counted_qty", QTY, nullable=True),
        sa.Column("started_at", MOMENT, nullable=True),
        sa.Column("counted_at", MOMENT, nullable=True),
        _flag("needs_recount"),
        _flag("left_out"),
        sa.Column("left_out_reason", sa.Text(), nullable=True),
        sa.Column("expected_qty", QTY, nullable=True),
        sa.Column("difference_qty", QTY, nullable=True),
        sa.Column("batch_result", JSONB, nullable=True),
        *_checks(
            "stock_count_lines",
            non_negative_counted="counted_qty >= 0",
            counted_complete="num_nonnulls(counted_qty, started_at, counted_at) IN (0, 3)",
            period_in_order="started_at <= counted_at",
            difference_complete="num_nonnulls(expected_qty, difference_qty) IN (0, 2)",
            difference_matches=(
                "difference_qty IS NULL OR (counted_qty IS NOT NULL "
                "AND difference_qty = counted_qty - expected_qty)"
            ),
        ),
        sa.ForeignKeyConstraint(
            ["count_id"],
            ["stock_counts.id"],
            name=op.f("fk_stock_count_lines_count_id_stock_counts"),
            ondelete="CASCADE",
        ),
        *_foreign_keys("stock_count_lines", ("item_id", "inventory_items")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_count_lines")),
        sa.UniqueConstraint("count_id", "item_id", name="uq_stock_count_lines_count_item"),
        sa.UniqueConstraint("id", "item_id", name="uq_stock_count_lines_id_item"),
    )
    op.create_index("ix_stock_count_lines_item", "stock_count_lines", ["item_id"])

    op.create_table(
        "stock_count_entries",
        sa.Column("id", UUID, nullable=False),
        sa.Column("line_id", UUID, nullable=False),
        sa.Column("item_id", UUID, nullable=False),
        sa.Column("quantity", QTY, nullable=False),
        sa.Column("entered_unit_code", sa.String(24), nullable=True),
        sa.Column("unit_factor", sa.Numeric(14, 6), nullable=True),
        sa.Column("entered_quantity", QTY, nullable=True),
        sa.Column("batch_id", UUID, nullable=True),
        sa.Column("batch_no", sa.String(64), nullable=True),
        sa.Column("batch_key", sa.String(64), nullable=True),
        sa.Column("mfg_date", sa.Date(), nullable=True),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("started_at", MOMENT, nullable=False),
        sa.Column("counted_at", MOMENT, nullable=False),
        sa.Column("saved_at", MOMENT, nullable=False),
        sa.Column("counted_by", UUID, nullable=False),
        sa.Column("voided_at", MOMENT, nullable=True),
        sa.Column("voided_by", UUID, nullable=True),
        sa.Column("void_reason", sa.Text(), nullable=True),
        *_checks(
            "stock_count_entries",
            non_negative_quantity="quantity >= 0",
            times_in_order="started_at <= counted_at AND counted_at <= saved_at",
            source_values="source IN ('live', 'paper')",
            batch_number_and_key="(batch_no IS NULL) = (batch_key IS NULL)",
            known_or_new_batch=(
                "batch_id IS NULL OR num_nonnulls(batch_no, mfg_date, expiry_date) = 0"
            ),
            void_complete="num_nonnulls(voided_at, voided_by, void_reason) IN (0, 3)",
            entry_complete=(
                "num_nonnulls(entered_unit_code, unit_factor, entered_quantity) IN (0, 3)"
            ),
            entry_matches_base=(
                "entered_quantity IS NULL OR (unit_factor > 0 "
                "AND quantity = entered_quantity * unit_factor)"
            ),
        ),
        sa.ForeignKeyConstraint(
            ["line_id", "item_id"],
            ["stock_count_lines.id", "stock_count_lines.item_id"],
            name="fk_stock_count_entries_line_item",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["batch_id", "item_id"],
            ["item_batches.id", "item_batches.item_id"],
            name="fk_stock_count_entries_batch_item",
            ondelete="RESTRICT",
        ),
        *_foreign_keys("stock_count_entries", ("counted_by", "users"), ("voided_by", "users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_count_entries")),
    )
    op.create_index(
        "ix_stock_count_entries_valid_line",
        "stock_count_entries",
        ["line_id"],
        postgresql_where=sa.text("voided_at IS NULL"),
    )
    op.create_index("ix_stock_count_entries_line", "stock_count_entries", ["line_id"])
    op.create_index("ix_stock_count_entries_batch", "stock_count_entries", ["batch_id"])
    _grant()


def _audit(action: str, key: str, role_id: object, role_code: str, permission: str) -> None:
    details = {
        "code": role_code,
        key: [permission],
        "permission": permission,
        "migration": _MIGRATION,
    }
    op.get_bind().execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {"action": action, "eid": str(role_id), "details": json.dumps(details)},
    )


def _grant() -> None:
    for role_code, permission in _GRANTS:
        role_id = op.get_bind().scalar(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission) "
                "SELECT id, :perm FROM roles WHERE code = :code AND is_system "
                "ON CONFLICT DO NOTHING RETURNING role_id"
            ),
            {"code": role_code, "perm": permission},
        )
        if role_id is not None:
            _audit("role.system_grant", "permissions_added", role_id, role_code, permission)


def downgrade() -> None:
    conn = op.get_bind()
    op.execute(
        "LOCK TABLE stock_counts, stock_count_lines, stock_count_entries IN ACCESS EXCLUSIVE MODE"
    )
    if context.get_x_argument(as_dictionary=True).get("drop_counts") != "yes":
        found = conn.scalar(sa.text("SELECT count(*) FROM stock_counts"))
        if found:
            raise RuntimeError(
                f"The downgrade would lose {found} stock counts. Use "
                "'alembic -x drop_counts=yes downgrade ...' to drop them"
            )
    # Only what this migration granted and nobody revoked since.
    for role_id, role_code, permission in conn.execute(
        sa.text(
            "SELECT r.id, r.code, a.details->>'permission' "
            "FROM audit_logs a JOIN roles r ON CAST(r.id AS TEXT) = a.entity_id "
            "WHERE a.entity_type = 'role' AND a.details->>'migration' = :migration "
            "GROUP BY 1, 2, 3 HAVING count(*) FILTER (WHERE a.action = 'role.system_grant') "
            "> count(*) FILTER (WHERE a.action = 'role.system_revoke') ORDER BY 2, 3"
        ),
        {"migration": _MIGRATION},
    ).all():
        removed = conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_id = :rid AND permission = :perm"),
            {"rid": role_id, "perm": permission},
        )
        if removed.rowcount:
            _audit("role.system_revoke", "permissions_removed", role_id, role_code, permission)
    op.drop_table("stock_count_entries")
    op.drop_table("stock_count_lines")
    op.drop_table("stock_counts")
