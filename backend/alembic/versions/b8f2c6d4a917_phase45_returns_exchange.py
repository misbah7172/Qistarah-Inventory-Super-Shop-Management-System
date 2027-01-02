"""phase 45: refunds, credit of customers, exchange and cancelling at the counter

- ``customer_refunds``: money given back for a sales return.
- ``customer_credit_uses``: credit of a sales return that paid (a part of) a later bill.
- ``sales_returns.credit_used``: both together; ``exchange_invoice_id``: the new bill of an exchange.
- ``pos_approvals``: also for a return and for cancelling a bill.
- ``system_settings.return_days`` (7; empty = no limit) and ``customer_refund_prefix``.
- grants with ``role.system_grant`` audit rows.

The downgrade refuses while refunds, used credit or exchanges exist: without them the receivables
of older returns would be wrong. It revokes only the grants this migration added.

Revision ID: b8f2c6d4a917
Revises: d7e3b9a1f548
Create Date: 2027-01-02
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b8f2c6d4a917"
down_revision: str | Sequence[str] | None = "d7e3b9a1f548"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
MOMENT = sa.DateTime(timezone=True)
MONEY = sa.Numeric(14, 4)
_MIGRATION = "phase45_returns_exchange"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [
    ("cashier", "pos:return"),
    ("branch_manager", "pos:return"),
    ("owner_admin", "pos:return"),
    ("super_admin", "pos:return"),
    ("branch_manager", "sales:cancel"),
    ("owner_admin", "sales:return_late"),
    ("super_admin", "sales:return_late"),
]
_APPROVAL_COLUMNS = (
    ("sales_return_id", "sales_returns"),
    ("cancelled_invoice_id", "sales_invoices"),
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


def _keys(table: str, rows: Sequence[tuple[str, str]]) -> list[sa.ForeignKeyConstraint]:
    return [
        sa.ForeignKeyConstraint(
            [column], [f"{target}.id"],
            name=op.f(f"fk_{table}_{column}_{target}"), ondelete="RESTRICT",
        )
        for column, target in rows
    ]


def upgrade() -> None:
    op.create_table(
        "customer_refunds",
        sa.Column("id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("refund_number", sa.String(48), nullable=False),
        sa.Column("sales_return_id", UUID, nullable=False),
        sa.Column("customer_id", UUID, nullable=False),
        sa.Column("refund_date", sa.Date(), nullable=False),
        sa.Column("payment_mode_id", UUID, nullable=False),
        sa.Column("account_id", UUID, nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("reference_number", sa.String(128), nullable=True),
        sa.Column("mfs_txn_ref", sa.String(64), nullable=True),
        sa.Column("drawer_session_id", UUID, nullable=True),
        sa.Column("status", sa.String(24), server_default="posted", nullable=False),
        sa.Column("journal_entry_id", UUID, nullable=False),
        sa.Column("reversal_journal_entry_id", UUID, nullable=True),
        sa.Column("reversed_by", UUID, nullable=True),
        sa.Column("reversed_at", MOMENT, nullable=True),
        sa.Column("reversal_reason", sa.String(500), nullable=True),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("created_at", MOMENT, server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("amount > 0", name=op.f("ck_customer_refunds_positive_amount")),
        sa.CheckConstraint(
            "status IN ('posted', 'reversed')", name=op.f("ck_customer_refunds_status_values")
        ),
        *_keys(
            "customer_refunds",
            [
                ("branch_id", "branches"),
                ("sales_return_id", "sales_returns"),
                ("customer_id", "recipients"),
                ("payment_mode_id", "payment_modes"),
                ("account_id", "accounts"),
                ("drawer_session_id", "drawer_sessions"),
                ("journal_entry_id", "journal_entries"),
                ("reversal_journal_entry_id", "journal_entries"),
                ("reversed_by", "users"),
                ("created_by", "users"),
            ],
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_refunds")),
    )
    op.create_index(
        "ix_customer_refunds_refund_number", "customer_refunds", ["refund_number"], unique=True
    )
    op.create_index("ix_customer_refunds_branch_date", "customer_refunds",
                    ["branch_id", "refund_date"])
    op.create_index("ix_customer_refunds_sales_return_id", "customer_refunds", ["sales_return_id"])
    op.create_index("ix_customer_refunds_customer_id", "customer_refunds", ["customer_id"])
    op.create_index("ix_customer_refunds_drawer_session_id", "customer_refunds",
                    ["drawer_session_id"])
    op.create_index(
        "uq_customer_refunds_mfs_txn", "customer_refunds", ["payment_mode_id", "mfs_txn_ref"],
        unique=True,
        postgresql_where=sa.text("mfs_txn_ref IS NOT NULL AND status = 'posted'"),
    )

    op.create_table(
        "customer_credit_uses",
        sa.Column("id", UUID, nullable=False),
        sa.Column("sales_return_id", UUID, nullable=False),
        sa.Column("invoice_id", UUID, nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("created_by", UUID, nullable=False),
        sa.Column("created_at", MOMENT, server_default=sa.func.now(), nullable=False),
        sa.Column("released_by", UUID, nullable=True),
        sa.Column("released_at", MOMENT, nullable=True),
        sa.CheckConstraint("amount > 0", name=op.f("ck_customer_credit_uses_positive_amount")),
        sa.CheckConstraint(
            "(released_at IS NULL) = (released_by IS NULL)",
            name=op.f("ck_customer_credit_uses_released_by_somebody"),
        ),
        *_keys(
            "customer_credit_uses",
            [
                ("sales_return_id", "sales_returns"),
                ("invoice_id", "sales_invoices"),
                ("created_by", "users"),
                ("released_by", "users"),
            ],
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_credit_uses")),
    )
    op.create_index("ix_customer_credit_uses_sales_return_id", "customer_credit_uses",
                    ["sales_return_id"])
    op.create_index("ix_customer_credit_uses_invoice_id", "customer_credit_uses", ["invoice_id"])

    op.add_column(
        "sales_returns", sa.Column("credit_used", MONEY, server_default="0", nullable=False)
    )
    op.add_column("sales_returns", sa.Column("exchange_invoice_id", UUID, nullable=True))
    op.create_check_constraint(
        op.f("ck_sales_returns_credit_used_range"),
        "sales_returns",
        "credit_used >= 0 AND credit_applied_to_invoice + credit_used <= total_amount",
    )
    op.create_foreign_key(
        op.f("fk_sales_returns_exchange_invoice_id_sales_invoices"),
        "sales_returns", "sales_invoices", ["exchange_invoice_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index(
        "ix_sales_returns_exchange_invoice_id", "sales_returns", ["exchange_invoice_id"]
    )

    for column, target in _APPROVAL_COLUMNS:
        op.add_column("pos_approvals", sa.Column(column, UUID, nullable=True))
        op.create_foreign_key(
            op.f(f"fk_pos_approvals_{column}_{target}"),
            "pos_approvals", target, [column], ["id"], ondelete="RESTRICT",
        )
        op.create_unique_constraint(op.f(f"uq_pos_approvals_{column}"), "pos_approvals", [column])

    op.add_column(
        "system_settings", sa.Column("return_days", sa.Integer(), server_default="7", nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_system_settings_return_days"), "system_settings",
        "return_days BETWEEN 0 AND 3650",
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "customer_refund_prefix", sa.String(24), server_default="QST-RFND", nullable=False
        ),
    )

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
    op.execute("LOCK TABLE sales_returns, customer_refunds IN ACCESS EXCLUSIVE MODE")
    used = conn.scalar(
        sa.text(
            "SELECT (SELECT count(*) FROM customer_refunds) "
            "+ (SELECT count(*) FROM customer_credit_uses) "
            "+ (SELECT count(*) FROM sales_returns WHERE exchange_invoice_id IS NOT NULL)"
        )
    )
    if used:
        raise RuntimeError(
            f"{used} refunds, exchanges or uses of customer credit exist. Without them the "
            "accounts would be wrong, so this step cannot be undone"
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
    op.drop_constraint(op.f("ck_system_settings_return_days"), "system_settings", type_="check")
    op.drop_column("system_settings", "customer_refund_prefix")
    op.drop_column("system_settings", "return_days")
    # An approval of a return or of a cancelled bill means nothing to the older code.
    op.execute(
        "DELETE FROM pos_approvals "
        "WHERE sales_return_id IS NOT NULL OR cancelled_invoice_id IS NOT NULL"
    )
    for column, _target in _APPROVAL_COLUMNS:
        op.drop_column("pos_approvals", column)
    op.drop_constraint(op.f("ck_sales_returns_credit_used_range"), "sales_returns", type_="check")
    op.drop_column("sales_returns", "exchange_invoice_id")
    op.drop_column("sales_returns", "credit_used")
    op.drop_table("customer_credit_uses")
    op.drop_table("customer_refunds")
