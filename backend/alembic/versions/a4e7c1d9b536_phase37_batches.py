"""phase 37: batch numbers and expiry dates

- ``item_batches``: one batch of an item (number, manufacturing and expiry date), the same in
  every branch. ``batch_balances``: its quantity per location, below ``inventory_balances``.
  ``stock_batch_entries``: the append-only ledger of those quantities.
- ``inventory_items.track_batch`` / ``track_expiry`` (off): only goods without serial numbers.
- ``system_settings.near_expiry_days`` (30).
- Batches chosen or stored on document lines: ``sales_invoice_lines.batch_choices``,
  ``stock_transfer_lines.batch_choices``, ``stock_adjustment_lines.batches``,
  ``sales_return_lines.batches``.
- New permission ``stock:batches`` for super_admin, owner_admin and branch_manager.

Nothing is backfilled: no item is tracked yet, and switching tracking on puts the stock of that
item into batches.

The downgrade refuses while an item is tracked or there are batches, entries, stored batch choices
or another warning period than 30 days. ``alembic -x drop_batches=yes downgrade ...`` drops them.
Stock, costs and journals do not depend on batches and stay correct.

Revision ID: a4e7c1d9b536
Revises: d8b5f2c4e917
Create Date: 2026-12-27
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "a4e7c1d9b536"
down_revision: str | Sequence[str] | None = "d8b5f2c4e917"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
QTY = sa.Numeric(14, 4)
LINE_COLUMNS = (
    ("sales_invoice_lines", "batch_choices"),
    ("stock_transfer_lines", "batch_choices"),
    ("stock_adjustment_lines", "batches"),
    ("sales_return_lines", "batches"),
)
PERMISSION = "stock:batches"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [
    ("super_admin", PERMISSION),
    ("owner_admin", PERMISSION),
    ("branch_manager", PERMISSION),
]


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _updated_at() -> sa.Column[object]:
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "item_batches",
        sa.Column("id", UUID, nullable=False),
        sa.Column("item_id", UUID, nullable=False),
        sa.Column("batch_no", sa.String(64), nullable=False),
        sa.Column("batch_key", sa.String(64), nullable=False),
        sa.Column("mfg_date", sa.Date(), nullable=True),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("is_placeholder", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_by", UUID, nullable=True),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(
            "expiry_date >= mfg_date", name=op.f("ck_item_batches_expiry_after_mfg")
        ),
        sa.CheckConstraint(
            "(batch_key = '') = is_placeholder", name=op.f("ck_item_batches_placeholder_key")
        ),
        sa.CheckConstraint(
            "NOT is_placeholder OR (expiry_date IS NULL AND mfg_date IS NULL)",
            name=op.f("ck_item_batches_placeholder_has_no_dates"),
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["inventory_items.id"],
            name=op.f("fk_item_batches_item_id_inventory_items"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_item_batches_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_item_batches")),
        sa.UniqueConstraint("item_id", "batch_key", name="uq_item_batches_item_key"),
        sa.UniqueConstraint("id", "item_id", name="uq_item_batches_id_item"),
    )
    op.create_index(
        "uq_item_batches_placeholder",
        "item_batches",
        ["item_id"],
        unique=True,
        postgresql_where=sa.text("is_placeholder"),
    )
    op.create_index(
        "ix_item_batches_expiry_date",
        "item_batches",
        ["expiry_date"],
        postgresql_where=sa.text("expiry_date IS NOT NULL"),
    )

    op.create_table(
        "batch_balances",
        sa.Column("batch_id", UUID, nullable=False),
        sa.Column("location_id", UUID, nullable=False),
        sa.Column("item_id", UUID, nullable=False),
        sa.Column("quantity", QTY, nullable=False),
        _updated_at(),
        sa.CheckConstraint(
            "quantity >= 0", name=op.f("ck_batch_balances_non_negative_quantity")
        ),
        sa.ForeignKeyConstraint(
            ["batch_id", "item_id"],
            ["item_batches.id", "item_batches.item_id"],
            name="fk_batch_balances_batch_item",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["item_id", "location_id"],
            ["inventory_balances.item_id", "inventory_balances.location_id"],
            name="fk_batch_balances_balance",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("batch_id", "location_id", name=op.f("pk_batch_balances")),
    )
    op.create_index(
        "ix_batch_balances_item_location",
        "batch_balances",
        ["item_id", "location_id"],
        postgresql_where=sa.text("quantity > 0"),
    )

    op.create_table(
        "stock_batch_entries",
        sa.Column("id", UUID, nullable=False),
        sa.Column("batch_id", UUID, nullable=False),
        sa.Column("item_id", UUID, nullable=False),
        sa.Column("location_id", UUID, nullable=False),
        sa.Column("branch_id", UUID, nullable=False),
        sa.Column("quantity_delta", QTY, nullable=False),
        sa.Column("entry_type", sa.String(16), nullable=False),
        sa.Column("stock_movement_id", UUID, nullable=True),
        sa.Column("group_id", UUID, nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("performed_by", UUID, nullable=False),
        _created_at(),
        sa.CheckConstraint(
            "quantity_delta <> 0", name=op.f("ck_stock_batch_entries_non_zero_quantity")
        ),
        sa.CheckConstraint(
            "entry_type IN ('movement', 'tracking_on', 'tracking_off', 'move')",
            name=op.f("ck_stock_batch_entries_entry_type_values"),
        ),
        sa.CheckConstraint(
            "(entry_type = 'movement') = (stock_movement_id IS NOT NULL)",
            name=op.f("ck_stock_batch_entries_movement_reference"),
        ),
        sa.CheckConstraint(
            "(entry_type = 'move') = (group_id IS NOT NULL)",
            name=op.f("ck_stock_batch_entries_move_group"),
        ),
        sa.ForeignKeyConstraint(
            ["batch_id", "item_id"],
            ["item_batches.id", "item_batches.item_id"],
            name="fk_stock_batch_entries_batch_item",
            ondelete="RESTRICT",
        ),
        *(
            sa.ForeignKeyConstraint(
                [column],
                [f"{table}.id"],
                name=op.f(f"fk_stock_batch_entries_{column}_{table}"),
                ondelete="RESTRICT",
            )
            for column, table in (
                ("location_id", "locations"),
                ("branch_id", "branches"),
                ("stock_movement_id", "stock_movements"),
                ("performed_by", "users"),
            )
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_batch_entries")),
        sa.UniqueConstraint(
            "stock_movement_id", "batch_id", name="uq_stock_batch_entries_movement_batch"
        ),
    )
    op.create_index(
        "ix_stock_batch_entries_batch_created", "stock_batch_entries", ["batch_id", "created_at"]
    )
    op.create_index(
        "ix_stock_batch_entries_item_location", "stock_batch_entries", ["item_id", "location_id"]
    )

    for column in ("track_batch", "track_expiry"):
        op.add_column(
            "inventory_items",
            sa.Column(column, sa.Boolean(), server_default=sa.false(), nullable=False),
        )
    op.create_check_constraint(
        op.f("ck_inventory_items_batch_tracking_goods_only"),
        "inventory_items",
        "NOT (track_batch OR track_expiry) OR (item_type = 'goods' AND NOT is_serialized)",
    )
    op.add_column(
        "system_settings",
        sa.Column("near_expiry_days", sa.Integer(), server_default="30", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_near_expiry_days"),
        "system_settings",
        "near_expiry_days BETWEEN 0 AND 365",
    )
    for table, column in LINE_COLUMNS:
        op.add_column(table, sa.Column(column, JSONB, nullable=True))
    _grant_permission()


def _audit(action: str, key: str, role_id: object, role_code: str) -> None:
    details = {
        "code": role_code,
        key: [PERMISSION],
        "permission": PERMISSION,
        "migration": "phase37_batches",
    }
    op.get_bind().execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {"action": action, "eid": str(role_id), "details": json.dumps(details)},
    )


def _grant_permission() -> None:
    conn = op.get_bind()
    for role_code, permission in _GRANTS:
        role_id = conn.scalar(
            sa.text("SELECT id FROM roles WHERE code = :code AND is_system"), {"code": role_code}
        )
        if role_id is None:
            continue
        added = conn.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission) VALUES (:rid, :perm) "
                "ON CONFLICT DO NOTHING"
            ),
            {"rid": role_id, "perm": permission},
        )
        if added.rowcount:
            _audit("role.system_grant", "permissions_added", role_id, role_code)


def _count(sql: str) -> int:
    return int(op.get_bind().scalar(sa.text(sql)) or 0)


def downgrade() -> None:
    op.execute(
        "LOCK TABLE inventory_items, item_batches, batch_balances, stock_batch_entries, "
        "system_settings, sales_invoice_lines, stock_transfer_lines, stock_adjustment_lines, "
        "sales_return_lines IN ACCESS EXCLUSIVE MODE"
    )
    if context.get_x_argument(as_dictionary=True).get("drop_batches") != "yes":
        found = {
            "items that track batches or expiry dates": _count(
                "SELECT count(*) FROM inventory_items WHERE track_batch OR track_expiry"
            ),
            "batches": _count("SELECT count(*) FROM item_batches"),
            "batch entries": _count("SELECT count(*) FROM stock_batch_entries"),
            "document lines with batches": sum(
                _count(f"SELECT count(*) FROM {table} WHERE {column} IS NOT NULL")
                for table, column in LINE_COLUMNS
            ),
            "changed expiry warning period": _count(
                "SELECT count(*) FROM system_settings WHERE near_expiry_days <> 30"
            ),
        }
        text = ", ".join(f"{count} {label}" for label, count in found.items() if count)
        if text:
            raise RuntimeError(
                f"The older version cannot hold: {text}. Restore a backup, or run "
                "'alembic -x drop_batches=yes downgrade ...' to drop them"
            )

    # The older version does not know the permission; it is revoked wherever it is held.
    conn = op.get_bind()
    for role_id, role_code in conn.execute(
        sa.text(
            "SELECT r.id, r.code FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
            "WHERE rp.permission = :perm ORDER BY r.code"
        ),
        {"perm": PERMISSION},
    ).all():
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_id = :rid AND permission = :perm"),
            {"rid": role_id, "perm": PERMISSION},
        )
        _audit("role.system_revoke", "permissions_removed", role_id, role_code)

    for table, column in LINE_COLUMNS:
        op.drop_column(table, column)
    op.drop_constraint(
        op.f("ck_system_settings_near_expiry_days"), "system_settings", type_="check"
    )
    op.drop_column("system_settings", "near_expiry_days")
    op.drop_constraint(
        op.f("ck_inventory_items_batch_tracking_goods_only"), "inventory_items", type_="check"
    )
    op.drop_column("inventory_items", "track_expiry")
    op.drop_column("inventory_items", "track_batch")
    op.drop_table("stock_batch_entries")
    op.drop_table("batch_balances")
    op.drop_table("item_batches")
