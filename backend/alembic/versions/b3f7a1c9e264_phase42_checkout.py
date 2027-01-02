"""phase 42: checkout at the counter

- ``pos_approvals``: a manager allowed one bill of a cashier.
- ``sales_invoices.bill_discount_total`` and ``sales_invoice_lines.bill_discount_amount``: the part
  of the discount that was given on the whole bill. Older invoices have 0.
- grants ``pos:sell`` (cashier, branch manager) and ``pos:approve`` (branch manager, owner, super
  admin), with ``role.system_grant`` audit rows.
- discount limits of the seeded roles (owner decision 2027-01-02): cashier 5%, branch manager 15%,
  only where no limit was set, with ``role.system_limits`` audit rows.

The downgrade refuses while there are approvals or discounts on whole bills;
``alembic -x drop_approvals=yes downgrade ...`` drops them (the totals stay correct). Limits stay
as they are: an admin may have confirmed them since.

Revision ID: b3f7a1c9e264
Revises: a9d4e7b2c581
Create Date: 2027-01-02
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "b3f7a1c9e264"
down_revision: str | Sequence[str] | None = "a9d4e7b2c581"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
MONEY = sa.Numeric(14, 4)
MOMENT = sa.DateTime(timezone=True)
_MIGRATION = "phase42_checkout"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [
    ("cashier", "pos:sell"),
    ("branch_manager", "pos:sell"),
    ("branch_manager", "pos:approve"),
    ("owner_admin", "pos:approve"),
    ("super_admin", "pos:approve"),
]
_LIMITS: list[tuple[str, str]] = [("cashier", "5"), ("branch_manager", "15")]
_COLUMNS = (
    ("sales_invoices", "bill_discount_total", "discount_total", "bill_discount_within_total"),
    ("sales_invoice_lines", "bill_discount_amount", "discount_amount", "bill_discount_within_line"),
)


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
    for table, column, whole, check in _COLUMNS:
        op.add_column(table, sa.Column(column, MONEY, server_default="0", nullable=False))
        op.create_check_constraint(
            op.f(f"ck_{table}_{check}"), table, f"{column} >= 0 AND {column} <= {whole}"
        )

    op.create_table(
        "pos_approvals",
        sa.Column("id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("requested_by", UUID, nullable=False),
        sa.Column("approved_by", UUID, nullable=False),
        sa.Column("cart_hash", sa.String(64), nullable=False),
        sa.Column("reasons", postgresql.JSONB(), nullable=False),
        sa.Column("discount_amount", MONEY, nullable=False),
        sa.Column("due_amount", MONEY, nullable=False),
        sa.Column("created_at", MOMENT, server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", MOMENT, nullable=False),
        sa.Column("invoice_id", UUID, nullable=True),
        sa.CheckConstraint(
            "requested_by <> approved_by", name=op.f("ck_pos_approvals_second_person")
        ),
        sa.CheckConstraint(
            "discount_amount >= 0 AND due_amount >= 0",
            name=op.f("ck_pos_approvals_non_negative_amounts"),
        ),
        *(
            sa.ForeignKeyConstraint(
                [column], [f"{target}.id"],
                name=op.f(f"fk_pos_approvals_{column}_{target}"), ondelete="RESTRICT",
            )
            for column, target in (
                ("branch_id", "branches"),
                ("requested_by", "users"),
                ("approved_by", "users"),
                ("invoice_id", "sales_invoices"),
            )
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pos_approvals")),
        sa.UniqueConstraint("invoice_id", name=op.f("uq_pos_approvals_invoice_id")),
    )
    op.create_index(
        "ix_pos_approvals_branch_created", "pos_approvals", ["branch_id", "created_at"]
    )

    conn = op.get_bind()
    for code, permission in _GRANTS:
        role_id = conn.scalar(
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
    for code, limit in _LIMITS:
        role_id = conn.scalar(
            sa.text(
                "UPDATE roles SET max_line_discount_pct = CAST(:pct AS numeric), "
                "max_invoice_discount_pct = CAST(:pct AS numeric) "
                "WHERE code = :code AND is_system AND num_nonnulls(max_line_discount_pct, "
                "max_invoice_discount_pct, max_discount_amount) = 0 RETURNING id"
            ),
            {"code": code, "pct": limit},
        )
        if role_id is not None:
            _audit("role.system_limits", role_id, {"code": code, "max_discount_pct": limit})


def downgrade() -> None:
    conn = op.get_bind()
    op.execute("LOCK TABLE pos_approvals, sales_invoices IN ACCESS EXCLUSIVE MODE")
    if context.get_x_argument(as_dictionary=True).get("drop_approvals") != "yes":
        approvals, bills = conn.execute(
            sa.text(
                "SELECT (SELECT count(*) FROM pos_approvals), "
                "(SELECT count(*) FROM sales_invoices WHERE bill_discount_total > 0)"
            )
        ).one()
        if approvals or bills:
            raise RuntimeError(
                f"The downgrade would lose {approvals} approvals and the separate bill discount "
                f"of {bills} invoices. Use 'alembic -x drop_approvals=yes downgrade ...'"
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
    op.drop_table("pos_approvals")
    for table, column, _whole, check in _COLUMNS:
        op.drop_constraint(op.f(f"ck_{table}_{check}"), table, type_="check")
        op.drop_column(table, column)
