"""phase 41: counters, cash drawers, payment methods and day close

- ``counters``, ``drawer_sessions``, ``payment_modes``, ``branch_day_closings``.
- ``journal_lines.drawer_session_id``: the drawer session a cash line belongs to.
- ``customer_payments``: payment method, charge, drawer session and transaction id.
- ``branches.safe_account_id``: where cash outside the drawers is booked.
- ``system_settings``: accounts for payment charges and cash differences, and the time the shop
  day ends (default 06:00).
- grants for the seeded ``cashier`` and ``branch_manager`` roles, with ``role.system_grant`` audit
  rows (actor NULL = system).

Nothing is backfilled or reclassified: older payments have no payment method, and no account is
taken for a wallet or a safe because of its name. The payment methods are seeded by
``bootstrap_accounting_defaults``. A database works as before until its first counter is created.

The downgrade refuses while there are drawer sessions, day closings or payments with a payment
method; ``alembic -x drop_drawers=yes downgrade ...`` drops them. Journals and accounts stay
correct. It revokes only the grants this migration added.

Revision ID: a9d4e7b2c581
Revises: f5c1a8e3d746
Create Date: 2026-12-29
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "a9d4e7b2c581"
down_revision: str | Sequence[str] | None = "f5c1a8e3d746"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
MONEY = sa.Numeric(14, 4)
MOMENT = sa.DateTime(timezone=True)
_MIGRATION = "phase41_cash_drawers"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [
    ("cashier", "pos:open_drawer"),
    ("cashier", "pos:close_drawer"),
    ("branch_manager", "pos:open_drawer"),
    ("branch_manager", "pos:close_drawer"),
    ("branch_manager", "pos:day_close"),
    ("branch_manager", "counters:manage"),
]
_SETTING_ACCOUNTS = ("default_payment_charge_account_id", "default_cash_over_short_account_id")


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


def _now(name: str) -> sa.Column[object]:
    return sa.Column(name, MOMENT, server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "counters",
        sa.Column("id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("code", sa.String(8), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("cash_account_id", UUID, nullable=False),
        sa.Column("default_float", MONEY, server_default="0", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", UUID, nullable=False),
        _now("created_at"),
        sa.Column("updated_by", UUID, nullable=True),
        _now("updated_at"),
        *_checks("counters", non_negative_default_float="default_float >= 0"),
        *_foreign_keys(
            "counters",
            ("branch_id", "branches"),
            ("cash_account_id", "accounts"),
            ("created_by", "users"),
            ("updated_by", "users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_counters")),
        sa.UniqueConstraint("branch_id", "code", name="uq_counters_branch_code"),
        sa.UniqueConstraint("cash_account_id", name=op.f("uq_counters_cash_account_id")),
    )

    op.create_table(
        "drawer_sessions",
        sa.Column("id", UUID, nullable=False),
        sa.Column("number", sa.String(48), nullable=False),
        sa.Column("counter_id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("opened_by", UUID, nullable=False),
        _now("opened_at"),
        sa.Column("opening_float", MONEY, nullable=False),
        sa.Column("opening_journal_entry_id", UUID, nullable=True),
        sa.Column("expected_cash", MONEY, nullable=True),
        sa.Column("counted_cash", MONEY, nullable=True),
        sa.Column("denominations", JSONB, nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("closed_by", UUID, nullable=True),
        sa.Column("closed_at", MOMENT, nullable=True),
        sa.Column("closing_journal_entry_id", UUID, nullable=True),
        *_checks(
            "drawer_sessions",
            status_values="status IN ('open', 'closed')",
            closed_is_counted=(
                "status <> 'closed' OR num_nonnulls(expected_cash, counted_cash, closed_by, "
                "closed_at) = 4"
            ),
            non_negative_float="opening_float >= 0",
            non_negative_count="counted_cash >= 0",
        ),
        *_foreign_keys(
            "drawer_sessions",
            ("counter_id", "counters"),
            ("branch_id", "branches"),
            ("opened_by", "users"),
            ("opening_journal_entry_id", "journal_entries"),
            ("closed_by", "users"),
            ("closing_journal_entry_id", "journal_entries"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_drawer_sessions")),
        sa.UniqueConstraint("number", name=op.f("uq_drawer_sessions_number")),
    )
    for name, column in (("counter", "counter_id"), ("user", "opened_by")):
        op.create_index(
            f"uq_drawer_sessions_open_{name}",
            "drawer_sessions",
            [column],
            unique=True,
            postgresql_where=sa.text("status = 'open'"),
        )
    op.create_index(
        "ix_drawer_sessions_branch_date", "drawer_sessions", ["branch_id", "business_date"]
    )

    op.create_table(
        "payment_modes",
        sa.Column("id", UUID, nullable=False),
        sa.Column("code", sa.String(24), nullable=False),
        sa.Column("name", sa.String(48), nullable=False),
        sa.Column("name_bn", sa.String(48), nullable=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("settlement_account_id", UUID, nullable=True),
        sa.Column("charge_pct", sa.Numeric(7, 4), server_default="0", nullable=False),
        sa.Column("requires_reference", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="100", nullable=False),
        _now("updated_at"),
        *_checks(
            "payment_modes",
            kind_values="kind IN ('cash', 'card', 'bank', 'mfs')",
            charge_range="charge_pct >= 0 AND charge_pct < 100",
            cash_is_plain="kind <> 'cash' OR (settlement_account_id IS NULL AND charge_pct = 0)",
            active_has_account=(
                "kind = 'cash' OR NOT is_active OR settlement_account_id IS NOT NULL"
            ),
        ),
        *_foreign_keys("payment_modes", ("settlement_account_id", "accounts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_modes")),
        sa.UniqueConstraint("code", name=op.f("uq_payment_modes_code")),
    )

    op.create_table(
        "branch_day_closings",
        sa.Column("id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("safe_expected", MONEY, nullable=False),
        sa.Column("safe_counted", MONEY, nullable=False),
        sa.Column("totals", JSONB, nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("closed_by", UUID, nullable=False),
        sa.Column("closed_at", MOMENT, nullable=False),
        sa.Column("reopened_by", UUID, nullable=True),
        sa.Column("reopened_at", MOMENT, nullable=True),
        sa.Column("reopen_reason", sa.Text(), nullable=True),
        *_checks(
            "branch_day_closings",
            status_values="status IN ('closed', 'reopened')",
            reopened_has_reason=(
                "status <> 'reopened' OR num_nonnulls(reopened_by, reopened_at, reopen_reason) "
                "= 3"
            ),
        ),
        *_foreign_keys(
            "branch_day_closings",
            ("branch_id", "branches"),
            ("closed_by", "users"),
            ("reopened_by", "users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_branch_day_closings")),
        sa.UniqueConstraint("branch_id", "business_date", name="uq_branch_day_closings_day"),
    )

    op.add_column("journal_lines", sa.Column("drawer_session_id", UUID, nullable=True))
    op.create_foreign_key(
        op.f("fk_journal_lines_drawer_session_id_drawer_sessions"),
        "journal_lines",
        "drawer_sessions",
        ["drawer_session_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_journal_lines_drawer_session",
        "journal_lines",
        ["drawer_session_id"],
        postgresql_where=sa.text("drawer_session_id IS NOT NULL"),
    )

    op.add_column("customer_payments", sa.Column("payment_mode_id", UUID, nullable=True))
    op.add_column(
        "customer_payments",
        sa.Column("charge_amount", MONEY, server_default="0", nullable=False),
    )
    op.add_column("customer_payments", sa.Column("drawer_session_id", UUID, nullable=True))
    op.add_column("customer_payments", sa.Column("mfs_txn_ref", sa.String(64), nullable=True))
    for column, target in (
        ("payment_mode_id", "payment_modes"),
        ("drawer_session_id", "drawer_sessions"),
    ):
        op.create_foreign_key(
            op.f(f"fk_customer_payments_{column}_{target}"),
            "customer_payments",
            target,
            [column],
            ["id"],
            ondelete="RESTRICT",
        )
    op.create_check_constraint(
        op.f("ck_customer_payments_charge_range"),
        "customer_payments",
        "charge_amount >= 0 AND charge_amount <= total_amount",
    )
    op.create_index(
        "uq_customer_payments_mfs_txn",
        "customer_payments",
        ["payment_mode_id", "mfs_txn_ref"],
        unique=True,
        postgresql_where=sa.text("mfs_txn_ref IS NOT NULL AND status = 'posted'"),
    )
    op.create_index(
        "ix_customer_payments_drawer_session",
        "customer_payments",
        ["drawer_session_id"],
        postgresql_where=sa.text("drawer_session_id IS NOT NULL"),
    )

    op.add_column("branches", sa.Column("safe_account_id", UUID, nullable=True))
    op.create_foreign_key(
        op.f("fk_branches_safe_account_id_accounts"),
        "branches",
        "accounts",
        ["safe_account_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    for column in _SETTING_ACCOUNTS:
        op.add_column("system_settings", sa.Column(column, UUID, nullable=True))
        op.create_foreign_key(
            op.f(f"fk_system_settings_{column}_accounts"),
            "system_settings",
            "accounts",
            [column],
            ["id"],
            ondelete="SET NULL",
        )
    op.add_column(
        "system_settings",
        sa.Column("shop_day_ends_at", sa.Time(), server_default="06:00:00", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_shop_day_ends_at"),
        "system_settings",
        "shop_day_ends_at <= TIME '12:00' AND EXTRACT(SECOND FROM shop_day_ends_at) = 0",
    )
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
        "LOCK TABLE counters, drawer_sessions, branch_day_closings, customer_payments "
        "IN ACCESS EXCLUSIVE MODE"
    )
    if context.get_x_argument(as_dictionary=True).get("drop_drawers") != "yes":
        sessions, days, payments = conn.execute(
            sa.text(
                "SELECT (SELECT count(*) FROM drawer_sessions), "
                "(SELECT count(*) FROM branch_day_closings), "
                "(SELECT count(*) FROM customer_payments WHERE payment_mode_id IS NOT NULL)"
            )
        ).one()
        if sessions or days or payments:
            raise RuntimeError(
                f"The downgrade would lose {sessions} drawer sessions, {days} day closings and "
                f"the payment method of {payments} payments. Use "
                "'alembic -x drop_drawers=yes downgrade ...' to drop them"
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

    op.drop_constraint(
        op.f("ck_system_settings_shop_day_ends_at"), "system_settings", type_="check"
    )
    op.drop_column("system_settings", "shop_day_ends_at")
    for column in _SETTING_ACCOUNTS:
        op.drop_column("system_settings", column)
    op.drop_column("branches", "safe_account_id")
    op.drop_constraint(
        op.f("ck_customer_payments_charge_range"), "customer_payments", type_="check"
    )
    for column in ("mfs_txn_ref", "drawer_session_id", "charge_amount", "payment_mode_id"):
        op.drop_column("customer_payments", column)
    op.drop_column("journal_lines", "drawer_session_id")
    op.drop_table("branch_day_closings")
    op.drop_table("payment_modes")
    op.drop_table("drawer_sessions")
    op.drop_table("counters")
