"""phase 44: bills on hold at the counter

- ``pos_held_bills``: a bill that waits. No stock, no journal, no price.
- grants ``pos:hold`` (cashier, branch manager) with ``role.system_grant`` audit rows.

The downgrade refuses while bills are waiting; ``alembic -x drop_holds=yes downgrade ...`` drops
them. It revokes only the grants this migration added.

Revision ID: d7e3b9a1f548
Revises: c4a8d2f6b317
Create Date: 2027-01-02
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "d7e3b9a1f548"
down_revision: str | Sequence[str] | None = "c4a8d2f6b317"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
MOMENT = sa.DateTime(timezone=True)
_MIGRATION = "phase44_held_bills"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [("cashier", "pos:hold"), ("branch_manager", "pos:hold")]


def _audit(action: str, role_id: object, details: dict[str, object]) -> None:
    op.get_bind().execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {
            "action": action,
            "eid": str(role_id),
            "details": json.dumps({**details, "migration": _MIGRATION}),
        },
    )


def upgrade() -> None:
    op.create_table(
        "pos_held_bills",
        sa.Column("id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(80), nullable=True),
        sa.Column("customer_id", UUID, nullable=True),
        sa.Column("cart", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), server_default="held", nullable=False),
        sa.Column("held_by", UUID, nullable=False),
        sa.Column("held_at", MOMENT, server_default=sa.func.now(), nullable=False),
        sa.Column("closed_by", UUID, nullable=True),
        sa.Column("closed_at", MOMENT, nullable=True),
        sa.CheckConstraint(
            "status IN ('held', 'recalled', 'discarded')",
            name=op.f("ck_pos_held_bills_status_values"),
        ),
        sa.CheckConstraint(
            "(status = 'held') = (closed_at IS NULL) AND (closed_at IS NULL) = (closed_by IS NULL)",
            name=op.f("ck_pos_held_bills_closed_by_somebody"),
        ),
        *(
            sa.ForeignKeyConstraint(
                [column], [f"{target}.id"],
                name=op.f(f"fk_pos_held_bills_{column}_{target}"), ondelete=rule,
            )
            for column, target, rule in (
                ("branch_id", "branches", "RESTRICT"),
                ("customer_id", "recipients", "SET NULL"),
                ("held_by", "users", "RESTRICT"),
                ("closed_by", "users", "RESTRICT"),
            )
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pos_held_bills")),
        sa.UniqueConstraint(
            "branch_id", "business_date", "number", name="uq_pos_held_bills_number"
        ),
    )
    op.create_index(
        "ix_pos_held_bills_waiting",
        "pos_held_bills",
        ["branch_id", "held_at"],
        postgresql_where=sa.text("status = 'held'"),
    )
    op.create_index("ix_pos_held_bills_customer_id", "pos_held_bills", ["customer_id"])
    for code, permission in _GRANTS:
        role_id = op.get_bind().scalar(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission) "
                "SELECT id, :perm FROM roles WHERE code = :code AND is_system "
                "ON CONFLICT DO NOTHING RETURNING role_id"
            ),
            {"code": code, "perm": permission},
        )
        if role_id is not None:
            _audit(
                "role.system_grant",
                role_id,
                {"code": code, "permissions_added": [permission], "permission": permission},
            )


def downgrade() -> None:
    conn = op.get_bind()
    op.execute("LOCK TABLE pos_held_bills IN ACCESS EXCLUSIVE MODE")
    if context.get_x_argument(as_dictionary=True).get("drop_holds") != "yes":
        waiting = conn.scalar(
            sa.text("SELECT count(*) FROM pos_held_bills WHERE status = 'held'")
        )
        if waiting:
            raise RuntimeError(
                f"{waiting} bills are on hold. Finish them, or use "
                "'alembic -x drop_holds=yes downgrade ...'"
            )
    # Only what this migration granted and nobody revoked since.
    for role_id, role_code, permission in conn.execute(
        sa.text(
            "SELECT r.id, r.code, a.details->>'permission' "
            "FROM audit_logs a JOIN roles r ON CAST(r.id AS TEXT) = a.entity_id "
            "WHERE a.entity_type = 'role' AND a.details->>'migration' = :migration "
            "AND a.details ? 'permission' "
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
            _audit(
                "role.system_revoke",
                role_id,
                {
                    "code": role_code,
                    "permissions_removed": [permission],
                    "permission": permission,
                },
            )
    op.drop_table("pos_held_bills")
