"""phase 47: printed bills, copies, logo and language of the paper

- ``document_prints``: every print of a bill or a return, numbered; the first is the original.
  Counter bills and returns from before this step get one row with paper 'unknown', so printing
  them again gives a copy.
- ``sales_invoices``: the cash drawer session, and the cash and change of a counter sale;
  ``sales_returns``: the session. The session of older ones comes from the audit log.
- ``system_settings``: ``print_language``, ``company_name_bn``, ``logo_id``; ``branches.logo_id``.
  A logo is a file ``logos/<id>.webp`` in the attachments folder.
- grants ``sales:print`` (any bill, any day) to branch managers.

The downgrade refuses when something was printed: the count would be lost and the next print
would be an original again. Logo files stay on the disk.

Revision ID: f7c2a8e4b615
Revises: e5a1c9f3d728
Create Date: 2027-01-02
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f7c2a8e4b615"
down_revision: str | Sequence[str] | None = "e5a1c9f3d728"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
MONEY = sa.Numeric(14, 4)
_MIGRATION = "phase47_prints"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [("branch_manager", "sales:print")]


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
        "document_prints",
        sa.Column("id", UUID, nullable=False),
        sa.Column("sales_invoice_id", UUID, nullable=True),
        sa.Column("sales_return_id", UUID, nullable=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("paper", sa.String(16), nullable=False),
        sa.Column("printed_by", UUID, nullable=True),
        sa.Column(
            "printed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "num_nonnulls(sales_invoice_id, sales_return_id) = 1",
            name=op.f("ck_document_prints_one_document"),
        ),
        sa.CheckConstraint("number > 0", name=op.f("ck_document_prints_positive_number")),
        sa.CheckConstraint(
            "paper IN ('receipt', 'a4', 'unknown')", name=op.f("ck_document_prints_paper_values")
        ),
        sa.CheckConstraint(
            "(paper = 'unknown') = (printed_by IS NULL)",
            name=op.f("ck_document_prints_printed_by_somebody"),
        ),
        *(
            sa.ForeignKeyConstraint(
                [column], [f"{table}.id"],
                name=op.f(f"fk_document_prints_{column}_{table}"), ondelete="RESTRICT",
            )
            for column, table in (
                ("sales_invoice_id", "sales_invoices"),
                ("sales_return_id", "sales_returns"),
                ("printed_by", "users"),
            )
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_prints")),
    )
    for name, column in (("invoice", "sales_invoice_id"), ("return", "sales_return_id")):
        op.create_index(
            f"uq_document_prints_{name}_number", "document_prints", [column, "number"],
            unique=True, postgresql_where=sa.text(f"{column} IS NOT NULL"),
        )

    for table in ("sales_invoices", "sales_returns"):
        op.add_column(table, sa.Column("drawer_session_id", UUID, nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_drawer_session_id_drawer_sessions"),
            table, "drawer_sessions", ["drawer_session_id"], ["id"], ondelete="RESTRICT",
        )
    op.add_column("sales_invoices", sa.Column("cash_tendered", MONEY, nullable=True))
    op.add_column("sales_invoices", sa.Column("change_given", MONEY, nullable=True))
    op.create_check_constraint(
        op.f("ck_sales_invoices_cash_and_change"),
        "sales_invoices",
        "(cash_tendered IS NULL) = (change_given IS NULL) AND change_given >= 0 "
        "AND change_given <= cash_tendered",
    )
    for table, action in (("sales_invoices", "pos.checkout"), ("sales_returns", "pos.return")):
        op.execute(
            f"UPDATE {table} d SET drawer_session_id = s.id "  # noqa: S608
            "FROM audit_logs a JOIN drawer_sessions s ON s.number = a.details->>'drawer' "
            f"WHERE a.action = '{action}' AND a.entity_id = CAST(d.id AS TEXT)"
        )
    # Receipts of the counter may have been printed already; office invoices never were.
    op.execute(
        "INSERT INTO document_prints (id, sales_invoice_id, number, paper, printed_at) "
        "SELECT gen_random_uuid(), i.id, 1, 'unknown', i.posted_at FROM sales_invoices i "
        "JOIN recipients c ON c.id = i.customer_id "
        "WHERE i.posted_at IS NOT NULL AND (i.drawer_session_id IS NOT NULL "
        "OR c.name = 'Walk-in Customer' OR EXISTS (SELECT 1 FROM customer_payment_allocations x "
        "JOIN customer_payments p ON p.id = x.payment_id "
        "WHERE x.invoice_id = i.id AND p.drawer_session_id IS NOT NULL))"
    )
    op.execute(
        "INSERT INTO document_prints (id, sales_return_id, number, paper, printed_at) "
        "SELECT gen_random_uuid(), id, 1, 'unknown', created_at FROM sales_returns "
        "WHERE drawer_session_id IS NOT NULL"
    )

    op.add_column(
        "system_settings",
        sa.Column("print_language", sa.String(8), server_default="en", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_print_language"),
        "system_settings",
        "print_language IN ('en', 'bn', 'both')",
    )
    op.add_column("system_settings", sa.Column("company_name_bn", sa.String(128), nullable=True))
    op.add_column("system_settings", sa.Column("logo_id", UUID, nullable=True))
    op.add_column("branches", sa.Column("logo_id", UUID, nullable=True))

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
    op.execute("LOCK TABLE document_prints IN ACCESS EXCLUSIVE MODE")
    printed = conn.scalar(
        sa.text("SELECT count(*) FROM document_prints WHERE paper <> 'unknown'")
    )
    if printed:
        raise RuntimeError(
            f"{printed} prints are counted. Without them the next print would be an original "
            "again; restore a backup from before phase 47 instead"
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
    op.drop_column("branches", "logo_id")
    op.drop_column("system_settings", "logo_id")
    op.drop_column("system_settings", "company_name_bn")
    op.drop_constraint(
        op.f("ck_system_settings_print_language"), "system_settings", type_="check"
    )
    op.drop_column("system_settings", "print_language")
    op.drop_constraint(op.f("ck_sales_invoices_cash_and_change"), "sales_invoices", type_="check")
    op.drop_column("sales_invoices", "change_given")
    op.drop_column("sales_invoices", "cash_tendered")
    for table in ("sales_returns", "sales_invoices"):
        op.drop_constraint(
            op.f(f"fk_{table}_drawer_session_id_drawer_sessions"), table, type_="foreignkey"
        )
        op.drop_column(table, "drawer_session_id")
    op.drop_table("document_prints")
