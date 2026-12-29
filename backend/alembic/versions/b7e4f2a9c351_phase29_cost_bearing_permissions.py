"""phase 29: revoke cost-bearing permissions from system roles without costs:read

Phase 1 part 3b security fix. Vendor bills, purchase returns, recurring templates and PO
advances carry purchase prices that are not field-redacted, so their permissions
(``COST_BEARING`` below, = ``app.domain.permissions.COST_BEARING_PERMISSIONS``) may only be held
together with ``costs:read``. The seed gave ``payables:read`` to the viewer role, which has no
``costs:read``. The upgrade removes every cost-bearing permission from each system role (except
super_admin) that does not hold ``costs:read`` in the database, writing a ``role.system_revoke``
audit row per removal (actor NULL = system); it is idempotent. Custom (non-system) roles are
not modified: ``role_service`` rejects them the next time they are saved. The downgrade
re-adds only what this migration removed (audit trail) and is not already back, and writes a
``role.system_grant`` audit row (audit stays append-only).

Revision ID: b7e4f2a9c351
Revises: a6d3e8f1b290
Create Date: 2026-12-24
"""

import json
import logging
from collections.abc import Mapping, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7e4f2a9c351"
down_revision: str | None = "a6d3e8f1b290"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Literal copy (migrations do not import app code); tests/test_roles.py checks it equals
# app.domain.permissions.COST_BEARING_PERMISSIONS.
COST_BEARING: frozenset[str] = frozenset(
    {
        "payables:read",
        "payables:write",
        "payables:post",
        "payables:override_discrepancy",
        "purchase_returns:write",
        "purchase_orders:advance",
        "recurring:read",
        "recurring:write",
    }
)
_COSTS_READ = "costs:read"
_SUPER_ADMIN = "super_admin"

_GRANT_ACTION = "role.system_grant"
_REVOKE_ACTION = "role.system_revoke"
_MIGRATION = "phase29_cost_bearing_permissions"

log = logging.getLogger("alembic.runtime.migration")


def revocations(perms_by_role: Mapping[str, set[str] | frozenset[str]]) -> list[tuple[str, str]]:
    """(role code, permission) pairs to revoke from the given system roles.

    Pure function: used by ``upgrade`` on the database rows and by tests on the seed.
    """
    out: list[tuple[str, str]] = []
    for code, perms in sorted(perms_by_role.items()):
        if code == _SUPER_ADMIN or _COSTS_READ in perms:
            continue
        out.extend((code, perm) for perm in sorted(set(perms) & COST_BEARING))
    return out


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT r.id, r.code, rp.permission FROM roles r "
            "LEFT JOIN role_permissions rp ON rp.role_id = r.id WHERE r.is_system"
        )
    ).all()
    role_ids: dict[str, object] = {}
    perms_by_role: dict[str, set[str]] = {}
    for role_id, code, permission in rows:
        role_ids[code] = role_id
        perms_by_role.setdefault(code, set())
        if permission is not None:
            perms_by_role[code].add(permission)
    for role_code, permission in revocations(perms_by_role):
        role_id = role_ids[role_code]
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_id = :rid AND permission = :perm"),
            {"rid": role_id, "perm": permission},
        )
        _audit(conn, _REVOKE_ACTION, role_id, role_code, permission)

    # Custom roles are left alone; report the ones the role editor will reject on next save.
    custom = conn.execute(
        sa.text(
            "SELECT r.code FROM roles r WHERE NOT r.is_system "
            "AND EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id "
            "AND rp.permission = ANY(:perms)) "
            "AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id "
            "AND rp.permission = :costs) ORDER BY r.code"
        ),
        {"perms": sorted(COST_BEARING), "costs": _COSTS_READ},
    ).scalars().all()
    if custom:
        log.warning(
            "Custom roles hold cost-bearing permissions without costs:read (not changed; "
            "fix them in the role editor): %s",
            ", ".join(custom),
        )


def _audit(conn: sa.Connection, action: str, role_id: object, role_code: str, perm: str) -> None:
    key = "permissions_added" if action == _GRANT_ACTION else "permissions_removed"
    conn.execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {
            "action": action,
            "eid": str(role_id),
            "details": json.dumps(
                {"code": role_code, key: [perm], "permission": perm, "migration": _MIGRATION}
            ),
        },
    )


def downgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT a.entity_id, a.details->>'code', a.details->>'permission', "
            "count(*) FILTER (WHERE a.action = :revoke), "
            "count(*) FILTER (WHERE a.action = :grant) "
            "FROM audit_logs a WHERE a.entity_type = 'role' "
            "AND a.action IN (:revoke, :grant) AND a.details->>'migration' = :migration "
            "GROUP BY 1, 2, 3 ORDER BY 2, 3"
        ),
        {"revoke": _REVOKE_ACTION, "grant": _GRANT_ACTION, "migration": _MIGRATION},
    ).all()
    for entity_id, role_code, permission, revoked, granted in rows:
        # Re-add only while this migration's last action on the pair was a revoke.
        if revoked <= granted:
            continue
        role_id = conn.execute(
            sa.text("SELECT id FROM roles WHERE CAST(id AS TEXT) = :eid"), {"eid": entity_id}
        ).scalar_one_or_none()
        if role_id is None:
            continue
        exists = conn.execute(
            sa.text(
                "SELECT 1 FROM role_permissions WHERE role_id = :rid AND permission = :perm"
            ),
            {"rid": role_id, "perm": permission},
        ).first()
        if exists is not None:  # an admin granted it again: nothing to restore
            continue
        conn.execute(
            sa.text("INSERT INTO role_permissions (role_id, permission) VALUES (:rid, :perm)"),
            {"rid": role_id, "perm": permission},
        )
        _audit(conn, _GRANT_ACTION, role_id, role_code, permission)
