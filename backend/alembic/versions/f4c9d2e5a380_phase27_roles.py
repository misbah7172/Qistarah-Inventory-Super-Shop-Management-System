"""phase 27: DB-backed roles and role permissions (users.role -> users.role_id)

Revision ID: f4c9d2e5a380
Revises: e3b8c1d4f270
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f4c9d2e5a380"
down_revision: str | None = "e3b8c1d4f270"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Pre-phase-27 string role -> system role code.
_LEGACY_ROLE_MAP: dict[str, str] = {
    "admin": "super_admin",
    "inventory_manager": "branch_manager",
    "operator": "cashier",
    "viewer": "viewer",
}

# Literal copy of app.domain.permissions.SYSTEM_ROLES at phase 27 (do not import app code).
# (code, name, name_bn, description, data_scope, permissions)
_SYSTEM_ROLES: list[tuple[str, str, str, str, str, list[str]]] = [
    (
        'super_admin',
        'Super Admin',
        'সুপার অ্যাডমিন',
        'Full access to every permission; cannot be edited.',
        'all',
        [
            'accounting:close_period',
            'accounting:journal_manual',
            'accounting:post',
            'accounting:read',
            'accounting:reopen_period',
            'accounting:write',
            'assembly:execute',
            'audit:read',
            'banking:read',
            'banking:reconcile',
            'banking:write',
            'barcodes:scan',
            'barcodes:write',
            'boms:read',
            'boms:write',
            'branches:all',
            'branches:manage',
            'branches:read',
            'categories:write',
            'cheques:manage',
            'costs:read',
            'counters:manage',
            'disassembly:execute',
            'documents:read',
            'expenses:approve',
            'expenses:read',
            'expenses:write',
            'fixed_assets:depreciate',
            'fixed_assets:read',
            'fixed_assets:write',
            'inventory:read',
            'items:force_delete',
            'items:read',
            'items:write',
            'labels:reprint',
            'locations:write',
            'manufacturing:execute',
            'movements:read',
            'opening:import',
            'payables:override_discrepancy',
            'payables:post',
            'payables:read',
            'payables:write',
            'payment_modes:manage',
            'pos:close_drawer',
            'pos:day_close',
            'pos:hold',
            'pos:open_drawer',
            'pos:sell',
            'principal_orders:write',
            'purchase_orders:advance',
            'purchase_orders:over_receive',
            'purchase_orders:read',
            'purchase_orders:receive',
            'purchase_orders:write',
            'purchase_returns:write',
            'purchasing:approve',
            'purchasing:requisition',
            'recipients:write',
            'recurring:read',
            'recurring:write',
            'reports:read',
            'roles:manage',
            'sales:cancel',
            'sales:discount_override',
            'sales:min_price_override',
            'sales:override_credit_limit',
            'sales:post',
            'sales:price_override',
            'sales:print',
            'sales:read',
            'sales:write',
            'sales_returns:write',
            'settings:manage',
            'shipments:cancel',
            'shipments:confirm',
            'shipments:dispatch',
            'shipments:prepare',
            'shipments:read',
            'shipments:release',
            'shipments:return',
            'shipments:tracking',
            'stock:adjust',
            'stock:adjust_request',
            'stock:count',
            'stock:count_approve',
            'stock:negative_allow',
            'stock:receive',
            'stock:reverse',
            'stock:transfer',
            'stock:transfer_shortfall',
            'users:manage',
            'wholesale:write',
        ],
    ),
    (
        'owner_admin',
        'Owner / Admin',
        'মালিক / অ্যাডমিন',
        'Business owner: everything except the super-admin-only controls.',
        'all',
        [
            'accounting:close_period',
            'accounting:journal_manual',
            'accounting:post',
            'accounting:read',
            'accounting:write',
            'assembly:execute',
            'audit:read',
            'banking:read',
            'banking:reconcile',
            'banking:write',
            'barcodes:scan',
            'barcodes:write',
            'boms:read',
            'boms:write',
            'branches:all',
            'branches:manage',
            'branches:read',
            'categories:write',
            'cheques:manage',
            'costs:read',
            'counters:manage',
            'disassembly:execute',
            'documents:read',
            'expenses:approve',
            'expenses:read',
            'expenses:write',
            'fixed_assets:depreciate',
            'fixed_assets:read',
            'fixed_assets:write',
            'inventory:read',
            'items:force_delete',
            'items:read',
            'items:write',
            'labels:reprint',
            'locations:write',
            'manufacturing:execute',
            'movements:read',
            'opening:import',
            'payables:override_discrepancy',
            'payables:post',
            'payables:read',
            'payables:write',
            'payment_modes:manage',
            'pos:close_drawer',
            'pos:day_close',
            'pos:hold',
            'pos:open_drawer',
            'pos:sell',
            'principal_orders:write',
            'purchase_orders:advance',
            'purchase_orders:over_receive',
            'purchase_orders:read',
            'purchase_orders:receive',
            'purchase_orders:write',
            'purchase_returns:write',
            'purchasing:approve',
            'purchasing:requisition',
            'recipients:write',
            'recurring:read',
            'recurring:write',
            'reports:read',
            'sales:cancel',
            'sales:discount_override',
            'sales:override_credit_limit',
            'sales:post',
            'sales:price_override',
            'sales:print',
            'sales:read',
            'sales:write',
            'sales_returns:write',
            'settings:manage',
            'shipments:cancel',
            'shipments:confirm',
            'shipments:dispatch',
            'shipments:prepare',
            'shipments:read',
            'shipments:release',
            'shipments:return',
            'shipments:tracking',
            'stock:adjust',
            'stock:adjust_request',
            'stock:count',
            'stock:count_approve',
            'stock:receive',
            'stock:reverse',
            'stock:transfer',
            'stock:transfer_shortfall',
            'users:manage',
            'wholesale:write',
        ],
    ),
    (
        'branch_manager',
        'Branch Manager',
        'শাখা ব্যবস্থাপক',
        'Runs a branch: stock, purchasing and sales.',
        'assigned',
        [
            'accounting:read',
            'assembly:execute',
            'banking:read',
            'barcodes:scan',
            'barcodes:write',
            'boms:read',
            'boms:write',
            'branches:read',
            'categories:write',
            'disassembly:execute',
            'documents:read',
            'expenses:read',
            'fixed_assets:read',
            'inventory:read',
            'items:read',
            'items:write',
            'labels:reprint',
            'locations:write',
            'manufacturing:execute',
            'movements:read',
            'payables:read',
            'payables:write',
            'purchase_orders:advance',
            'purchase_orders:over_receive',
            'purchase_orders:read',
            'purchase_orders:receive',
            'purchase_orders:write',
            'purchase_returns:write',
            'recipients:write',
            'recurring:read',
            'reports:read',
            'sales:read',
            'sales:write',
            'sales_returns:write',
            'shipments:cancel',
            'shipments:confirm',
            'shipments:dispatch',
            'shipments:prepare',
            'shipments:read',
            'shipments:release',
            'shipments:return',
            'shipments:tracking',
            'stock:adjust_request',
            'stock:receive',
            'stock:transfer',
            'stock:transfer_shortfall',
        ],
    ),
    (
        'cashier',
        'Cashier',
        'ক্যাশিয়ার',
        'Front-desk sales and basic stock work.',
        'assigned',
        [
            'assembly:execute',
            'barcodes:scan',
            'barcodes:write',
            'boms:read',
            'branches:read',
            'documents:read',
            'inventory:read',
            'items:read',
            'manufacturing:execute',
            'movements:read',
            'purchase_orders:read',
            'purchase_orders:receive',
            'sales:read',
            'sales:write',
            'shipments:prepare',
            'shipments:read',
            'shipments:tracking',
            'stock:receive',
            'stock:transfer',
        ],
    ),
    (
        'warehouse_keeper',
        'Warehouse Keeper',
        'গুদাম রক্ষক',
        'Receives, transfers and counts stock.',
        'assigned',
        [
            'barcodes:scan',
            'barcodes:write',
            'branches:read',
            'documents:read',
            'inventory:read',
            'items:read',
            'labels:reprint',
            'movements:read',
            'purchase_orders:read',
            'purchase_orders:receive',
            'stock:adjust_request',
            'stock:count',
            'stock:receive',
            'stock:transfer',
        ],
    ),
    (
        'accountant',
        'Accountant',
        'হিসাবরক্ষক',
        'Accounting, payables, banking, fixed assets and reports.',
        'assigned',
        [
            'accounting:close_period',
            'accounting:journal_manual',
            'accounting:post',
            'accounting:read',
            'accounting:write',
            'banking:read',
            'banking:reconcile',
            'banking:write',
            'branches:read',
            'cheques:manage',
            'costs:read',
            'documents:read',
            'expenses:approve',
            'expenses:read',
            'expenses:write',
            'fixed_assets:depreciate',
            'fixed_assets:read',
            'fixed_assets:write',
            'inventory:read',
            'items:read',
            'movements:read',
            'payables:override_discrepancy',
            'payables:post',
            'payables:read',
            'payables:write',
            'purchase_orders:read',
            'purchase_returns:write',
            'recurring:read',
            'recurring:write',
            'reports:read',
            'sales:read',
        ],
    ),
    (
        'viewer',
        'Viewer',
        'দর্শক',
        'Read-only access.',
        'assigned',
        [
            'boms:read',
            'branches:read',
            'documents:read',
            'expenses:read',
            'inventory:read',
            'items:read',
            'movements:read',
            'payables:read',
            'purchase_orders:read',
            'reports:read',
            'sales:read',
            'shipments:read',
        ],
    ),
]


def upgrade() -> None:
    op.create_table(
        "roles",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(length=48), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("name_bn", sa.String(length=128), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "data_scope", sa.String(length=16), nullable=False, server_default="assigned"
        ),
        sa.Column("max_line_discount_pct", sa.Numeric(7, 4), nullable=True),
        sa.Column("max_invoice_discount_pct", sa.Numeric(7, 4), nullable=True),
        sa.Column("max_discount_amount", sa.Numeric(14, 4), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "data_scope IN ('all', 'assigned', 'single')", name="ck_roles_data_scope"
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", name="uq_roles_code"),
    )
    op.create_table(
        "role_permissions",
        sa.Column("role_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("permission", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("role_id", "permission"),
    )

    conn = op.get_bind()
    for code, name, name_bn, description, data_scope, perms in _SYSTEM_ROLES:
        role_id = conn.execute(
            sa.text(
                "INSERT INTO roles (id, code, name, name_bn, description, is_system, is_active, "
                "data_scope) VALUES (gen_random_uuid(), :code, :name, :name_bn, :description, "
                "true, true, :data_scope) RETURNING id"
            ),
            {
                "code": code,
                "name": name,
                "name_bn": name_bn,
                "description": description,
                "data_scope": data_scope,
            },
        ).scalar_one()
        conn.execute(
            sa.text("INSERT INTO role_permissions (role_id, permission) VALUES (:rid, :perm)"),
            [{"rid": role_id, "perm": p} for p in perms],
        )

    op.add_column("users", sa.Column("role_id", postgresql.UUID(as_uuid=True), nullable=True))
    for legacy, code in _LEGACY_ROLE_MAP.items():
        conn.execute(
            sa.text(
                "UPDATE users SET role_id = (SELECT id FROM roles WHERE code = :code) "
                "WHERE role = :legacy"
            ),
            {"code": code, "legacy": legacy},
        )
    # Anything unexpected falls back to read-only rather than failing the upgrade.
    conn.execute(
        sa.text(
            "UPDATE users SET role_id = (SELECT id FROM roles WHERE code = 'viewer') "
            "WHERE role_id IS NULL"
        )
    )
    op.alter_column("users", "role_id", nullable=False)
    op.create_foreign_key(
        "fk_users_role_id", "users", "roles", ["role_id"], ["id"], ondelete="RESTRICT"
    )
    op.create_index("ix_users_role_id", "users", ["role_id"])
    op.drop_column("users", "role")


def downgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(length=32), nullable=True))
    conn = op.get_bind()
    # Only the roles that came from a legacy role map back to it; every other role (owner_admin,
    # accountant, warehouse_keeper, custom roles) falls back to viewer so a downgrade never
    # widens anyone's privileges.
    reverse = {code: legacy for legacy, code in _LEGACY_ROLE_MAP.items()}
    for code, legacy in reverse.items():
        conn.execute(
            sa.text(
                "UPDATE users SET role = :legacy "
                "WHERE role_id = (SELECT id FROM roles WHERE code = :code)"
            ),
            {"code": code, "legacy": legacy},
        )
    conn.execute(sa.text("UPDATE users SET role = 'viewer' WHERE role IS NULL"))
    op.alter_column("users", "role", nullable=False)
    op.drop_index("ix_users_role_id", table_name="users")
    op.drop_constraint("fk_users_role_id", "users", type_="foreignkey")
    op.drop_column("users", "role_id")
    op.drop_table("role_permissions")
    op.drop_table("roles")
