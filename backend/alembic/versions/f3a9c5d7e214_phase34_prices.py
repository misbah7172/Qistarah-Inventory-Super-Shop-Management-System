"""phase 34: price list, minimum price, BDT defaults

- ``price_tiers`` (retail, wholesale, dealer, corporate) and ``item_prices``: dated,
  VAT-inclusive prices per item, unit, tier and branch.
- Every ``inventory_items.selling_price`` becomes the head-office retail price of the base unit,
  valid from 2000-01-01 so that it also covers documents with an older date. The count and the
  sum are compared before the column is dropped.
- ``inventory_items.price_locked``, ``recipients.price_tier_id``, ``price_tier_id`` on quotations
  and sales invoices, and the minimum price approval on their lines.
- ``prices:write`` and ``prices:manage`` for the system roles, only where ``costs:read`` is held
  (minimum prices are cost information).
- New installations start with BDT. The settings row changes only in a database nobody has used:
  no users, items, customers, journals or audit rows (other than those of migrations), and still
  USD / $.

The downgrade puts today's head-office retail prices back into ``selling_price``. It refuses while
the price list holds anything else (other tiers, packs, branches, minimums, future or ended
prices, customer price groups); ``alembic -x drop_prices=yes downgrade ...`` drops those. Older
retail prices are always lost.

Revision ID: f3a9c5d7e214
Revises: c7e2a4b9d835
Create Date: 2026-12-26
"""

import json
import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "f3a9c5d7e214"
down_revision: str | None = "c7e2a4b9d835"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Literal copies (migrations do not import app code): app.domain.pricing.
RETAIL = "5b1f0c1e-0001-4000-8000-000000000001"
TIERS: list[tuple[str, str, str, str, int]] = [
    (RETAIL, "retail", "Retail", "খুচরা", 10),
    ("5b1f0c1e-0001-4000-8000-000000000002", "wholesale", "Wholesale", "পাইকারি", 20),
    ("5b1f0c1e-0001-4000-8000-000000000003", "dealer", "Dealer", "ডিলার", 30),
    ("5b1f0c1e-0001-4000-8000-000000000004", "corporate", "Corporate", "কর্পোরেট", 40),
]
PRICE_START = "2000-01-01"

# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [
    ("super_admin", "prices:write"),
    ("super_admin", "prices:manage"),
    ("owner_admin", "prices:write"),
    ("owner_admin", "prices:manage"),
    ("branch_manager", "prices:write"),
]
# Permissions this step adds to app.domain.permissions.COST_BEARING_PERMISSIONS.
COST_BEARING: frozenset[str] = frozenset({"prices:write", "prices:manage"})
_COSTS_READ = "costs:read"
_GRANT_ACTION = "role.system_grant"
_REVOKE_ACTION = "role.system_revoke"
_MIGRATION = "phase34_prices"

# Today's head-office retail price of the base unit, per item.
CURRENT_RETAIL = f"""
    SELECT DISTINCT ON (item_id) item_id, price FROM item_prices
    WHERE tier_id = '{RETAIL}' AND item_unit_id IS NULL AND branch_id IS NULL
      AND effective_from <= (now() AT TIME ZONE 'Asia/Dhaka')::date
    ORDER BY item_id, effective_from DESC
"""

log = logging.getLogger("alembic.runtime.migration")


def _scalar(sql: str, **params: object) -> object:
    return op.get_bind().scalar(sa.text(sql), params)


def _count(sql: str) -> int:
    return int(op.get_bind().scalar(sa.text(sql)) or 0)


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
        for name in ("created_at", "updated_at")
    ]


def _same_prices(other: str) -> None:
    """The column and ``other`` (count, sum) must agree before either is dropped."""
    column = op.get_bind().execute(
        sa.text("SELECT count(selling_price), coalesce(sum(selling_price), 0) FROM inventory_items")
    ).one()
    listed = op.get_bind().execute(sa.text(other)).one()
    if tuple(column) != tuple(listed):
        raise RuntimeError(
            f"Selling prices differ: {column[0]} items / total {column[1]} in the column, "
            f"{listed[0]} / {listed[1]} in the price list"
        )


def upgrade() -> None:
    # Nobody may change a price between the copy and the drop.
    op.execute("LOCK TABLE inventory_items IN ACCESS EXCLUSIVE MODE")
    fresh = _database_is_unused()

    tiers = op.create_table(
        "price_tiers",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("name_bn", sa.String(64), nullable=True),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="100"),
        *_timestamps(),
        sa.CheckConstraint("code = lower(code) AND code <> ''", name=op.f("ck_price_tiers_code")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_tiers")),
        sa.UniqueConstraint("code", name=op.f("uq_price_tiers_code")),
    )
    op.bulk_insert(
        tiers,
        [
            {
                "id": tier_id, "code": code, "name": name, "name_bn": name_bn,
                "is_system": True, "sort_order": order,
            }
            for tier_id, code, name, name_bn, order in TIERS
        ],
    )

    op.create_unique_constraint("uq_item_units_id_item", "item_units", ["id", "item_id"])
    op.create_table(
        "item_prices",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("item_unit_id", sa.UUID(), nullable=True),
        sa.Column("tier_id", sa.UUID(), nullable=False),
        sa.Column("branch_id", sa.UUID(), nullable=True),
        sa.Column("price", sa.Numeric(14, 4), nullable=True),
        sa.Column("min_price", sa.Numeric(14, 4), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("price >= 0", name=op.f("ck_item_prices_non_negative_price")),
        sa.CheckConstraint(
            "min_price IS NULL OR (price IS NOT NULL AND min_price >= 0 AND min_price <= price)",
            name=op.f("ck_item_prices_min_price"),
        ),
        sa.ForeignKeyConstraint(
            ["item_id"], ["inventory_items.id"],
            name=op.f("fk_item_prices_item_id_inventory_items"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["item_unit_id", "item_id"], ["item_units.id", "item_units.item_id"],
            name="fk_item_prices_unit_of_item",
        ),
        sa.ForeignKeyConstraint(
            ["tier_id"], ["price_tiers.id"],
            name=op.f("fk_item_prices_tier_id_price_tiers"), ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["branch_id"], ["branches.id"],
            name=op.f("fk_item_prices_branch_id_branches"), ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"],
            name=op.f("fk_item_prices_created_by_users"), ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_item_prices")),
        sa.UniqueConstraint(
            "item_id", "item_unit_id", "tier_id", "branch_id", "effective_from",
            name="uq_item_prices_key", postgresql_nulls_not_distinct=True,
        ),
    )
    for column in ("item_unit_id", "tier_id", "branch_id"):
        op.create_index(f"ix_item_prices_{column}", "item_prices", [column])

    op.execute(
        f"""
        INSERT INTO item_prices (id, item_id, tier_id, price, effective_from)
        SELECT gen_random_uuid(), id, '{RETAIL}', selling_price, DATE '{PRICE_START}'
        FROM inventory_items WHERE selling_price IS NOT NULL
        """
    )
    _same_prices("SELECT count(price), coalesce(sum(price), 0) FROM item_prices")
    op.drop_column("inventory_items", "selling_price")
    op.add_column(
        "inventory_items",
        sa.Column("price_locked", sa.Boolean(), nullable=False, server_default="false"),
    )

    for table in ("recipients", "quotations", "sales_invoices"):
        op.add_column(table, sa.Column("price_tier_id", sa.UUID(), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_price_tier_id_price_tiers"),
            table, "price_tiers", ["price_tier_id"], ["id"], ondelete="RESTRICT",
        )
    for table in ("quotation_lines", "sales_invoice_lines"):
        op.add_column(table, sa.Column("min_price_snapshot", sa.Numeric(14, 4), nullable=True))
        op.add_column(
            table, sa.Column("min_price_approved_total", sa.Numeric(14, 4), nullable=True)
        )
        op.add_column(table, sa.Column("min_price_override_by", sa.UUID(), nullable=True))
        op.add_column(
            table, sa.Column("min_price_override_reason", sa.String(500), nullable=True)
        )
        op.create_foreign_key(
            op.f(f"fk_{table}_min_price_override_by_users"),
            table, "users", ["min_price_override_by"], ["id"], ondelete="RESTRICT",
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_min_price_approval"),
            table,
            "num_nonnulls(min_price_approved_total, min_price_override_by, "
            "min_price_override_reason) IN (0, 3) "
            "AND (min_price_override_by IS NULL OR min_price_snapshot IS NOT NULL)",
        )

    _grant_permissions()

    op.alter_column("system_settings", "currency_code", server_default="BDT")
    op.alter_column("system_settings", "currency_symbol", server_default="৳")
    op.alter_column("recipients", "default_currency", server_default="BDT")
    if fresh:
        op.execute(
            "UPDATE system_settings SET currency_code = 'BDT', currency_symbol = '৳' "
            "WHERE id = 1 AND currency_code = 'USD' AND currency_symbol = '$'"
        )


def _database_is_unused() -> bool:
    """Earlier migrations write ``role.system_*`` audit rows in every new database."""
    return not _scalar(
        "SELECT EXISTS (SELECT 1 FROM users) OR EXISTS (SELECT 1 FROM inventory_items) "
        "OR EXISTS (SELECT 1 FROM recipients) OR EXISTS (SELECT 1 FROM journal_entries) "
        "OR EXISTS (SELECT 1 FROM audit_logs "
        "           WHERE actor_id IS NOT NULL OR action NOT LIKE 'role.system\\_%')"
    )


def _grant_permissions() -> None:
    conn = op.get_bind()
    for role_code, permission in _GRANTS:
        role_id = _scalar("SELECT id FROM roles WHERE code = :code AND is_system", code=role_code)
        if role_id is None or _has(role_id, permission):
            continue
        if not _has(role_id, _COSTS_READ):
            log.warning("%s has no costs:read, so it does not get %s", role_code, permission)
            continue
        conn.execute(
            sa.text("INSERT INTO role_permissions (role_id, permission) VALUES (:rid, :perm)"),
            {"rid": role_id, "perm": permission},
        )
        _audit(_GRANT_ACTION, role_id, role_code, permission)


def _has(role_id: object, permission: str) -> bool:
    return bool(
        _scalar(
            "SELECT EXISTS (SELECT 1 FROM role_permissions "
            "WHERE role_id = :rid AND permission = :perm)",
            rid=role_id,
            perm=permission,
        )
    )


def _audit(action: str, role_id: object, role_code: str, permission: str) -> None:
    key = "permissions_added" if action == _GRANT_ACTION else "permissions_removed"
    details = {
        "code": role_code, key: [permission], "permission": permission, "migration": _MIGRATION
    }
    op.get_bind().execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {"action": action, "eid": str(role_id), "details": json.dumps(details)},
    )


def _assert_only_retail_prices() -> None:
    lost = {
        "prices of other tiers": f"tier_id <> '{RETAIL}'",
        "pack prices": "item_unit_id IS NOT NULL",
        "branch prices": "branch_id IS NOT NULL",
        "minimum prices": "min_price IS NOT NULL",
        "ended prices": "price IS NULL",
        "future prices": "effective_from > (now() AT TIME ZONE 'Asia/Dhaka')::date",
    }
    found = {
        label: _count(f"SELECT count(*) FROM item_prices WHERE {condition}")
        for label, condition in lost.items()
    }
    found["customers with a price group"] = _count(
        "SELECT count(*) FROM recipients WHERE price_tier_id IS NOT NULL"
    )
    found["locked items"] = _count("SELECT count(*) FROM inventory_items WHERE price_locked")
    found["minimum price approvals"] = sum(
        _count(f"SELECT count(*) FROM {table} WHERE min_price_override_by IS NOT NULL")
        for table in ("quotation_lines", "sales_invoice_lines")
    )
    found["price groups of your own"] = _count(
        "SELECT count(*) FROM price_tiers WHERE NOT is_system"
    )
    text = ", ".join(f"{count} {label}" for label, count in found.items() if count)
    if text:
        raise RuntimeError(
            f"The older version cannot hold: {text}. Restore a backup, or run "
            "'alembic -x drop_prices=yes downgrade ...' to drop them"
        )


def downgrade() -> None:
    op.execute("LOCK TABLE inventory_items, item_prices IN ACCESS EXCLUSIVE MODE")
    if context.get_x_argument(as_dictionary=True).get("drop_prices") != "yes":
        _assert_only_retail_prices()

    op.add_column(
        "inventory_items", sa.Column("selling_price", sa.Numeric(14, 4), nullable=True)
    )
    op.execute(
        f"UPDATE inventory_items i SET selling_price = p.price FROM ({CURRENT_RETAIL}) p "
        "WHERE p.item_id = i.id"
    )
    _same_prices(f"SELECT count(price), coalesce(sum(price), 0) FROM ({CURRENT_RETAIL}) p")

    for table in ("quotation_lines", "sales_invoice_lines"):
        op.drop_constraint(op.f(f"ck_{table}_min_price_approval"), table)
        for column in (
            "min_price_override_reason", "min_price_override_by", "min_price_approved_total",
            "min_price_snapshot",
        ):
            op.drop_column(table, column)
    for table in ("recipients", "quotations", "sales_invoices"):
        op.drop_column(table, "price_tier_id")
    op.drop_column("inventory_items", "price_locked")
    op.drop_table("item_prices")
    op.drop_constraint("uq_item_units_id_item", "item_units")
    op.drop_table("price_tiers")

    # The older version does not know these codes; they are revoked wherever they are held.
    conn = op.get_bind()
    for role_id, role_code, permission in conn.execute(
        sa.text(
            "SELECT r.id, r.code, rp.permission FROM role_permissions rp "
            "JOIN roles r ON r.id = rp.role_id WHERE rp.permission = ANY(:perms) "
            "ORDER BY r.code, rp.permission"
        ),
        {"perms": sorted(COST_BEARING)},
    ).all():
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_id = :rid AND permission = :perm"),
            {"rid": role_id, "perm": permission},
        )
        _audit(_REVOKE_ACTION, role_id, role_code, permission)

    op.alter_column("system_settings", "currency_code", server_default="USD")
    op.alter_column("system_settings", "currency_symbol", server_default="$")
    op.alter_column("recipients", "default_currency", server_default="USD")
