"""phase 28: cost redaction - grant costs:read to the branch_manager system role

Phase 1 part 3b. ``costs:read`` gates cost prices, margins and COGS in API outputs. The
phase-27 seed gave it to super_admin, owner_admin and accountant; the owner decided branch
managers see costs too. Roles are editable data, so the upgrade only inserts the grant when it
is missing and records an audit row (actor NULL = system). The downgrade removes the grant
only if this migration added it (audit trail), so a grant made by an admin survives; it writes
a revoke audit row (audit stays append-only).

Revision ID: a6d3e8f1b290
Revises: f4c9d2e5a380
Create Date: 2026-12-24
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a6d3e8f1b290"
down_revision: str | None = "f4c9d2e5a380"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (system role code, permission) grants added to the seed by this migration.
# tests/test_roles.py checks: phase-27 literal seed + these grants == SYSTEM_ROLES.
_GRANTS: list[tuple[str, str]] = [("branch_manager", "costs:read")]

_AUDIT_ACTION = "role.system_grant"
_REVOKE_ACTION = "role.system_revoke"
_MIGRATION = "phase28_cost_redaction"


def upgrade() -> None:
    conn = op.get_bind()
    for role_code, permission in _GRANTS:
        role_id = conn.execute(
            sa.text("SELECT id FROM roles WHERE code = :code"), {"code": role_code}
        ).scalar_one_or_none()
        if role_id is None:
            continue
        exists = conn.execute(
            sa.text(
                "SELECT 1 FROM role_permissions WHERE role_id = :rid AND permission = :perm"
            ),
            {"rid": role_id, "perm": permission},
        ).first()
        if exists is not None:
            continue
        conn.execute(
            sa.text("INSERT INTO role_permissions (role_id, permission) VALUES (:rid, :perm)"),
            {"rid": role_id, "perm": permission},
        )
        _audit(conn, _AUDIT_ACTION, role_id, role_code, permission)


def _audit(conn: sa.Connection, action: str, role_id: object, role_code: str, perm: str) -> None:
    key = "permissions_added" if action == _AUDIT_ACTION else "permissions_removed"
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


def _count(conn: sa.Connection, action: str, role_id: object, perm: str) -> int:
    return int(
        conn.execute(
            sa.text(
                "SELECT count(*) FROM audit_logs WHERE action = :action AND entity_type = 'role' "
                "AND entity_id = :eid AND details->>'migration' = :migration "
                "AND details->>'permission' = :perm"
            ),
            {"action": action, "eid": str(role_id), "migration": _MIGRATION, "perm": perm},
        ).scalar_one()
    )


def downgrade() -> None:
    conn = op.get_bind()
    for role_code, permission in _GRANTS:
        role_id = conn.execute(
            sa.text("SELECT id FROM roles WHERE code = :code"), {"code": role_code}
        ).scalar_one_or_none()
        if role_id is None:
            continue
        # Remove the grant only while this migration's last action on it was a grant; a grant
        # that existed before (no audit row) or was made by an admin stays. Audit is append-only.
        granted = _count(conn, _AUDIT_ACTION, role_id, permission)
        revoked = _count(conn, _REVOKE_ACTION, role_id, permission)
        if granted <= revoked:
            continue
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_id = :rid AND permission = :perm"),
            {"rid": role_id, "perm": permission},
        )
        _audit(conn, _REVOKE_ACTION, role_id, role_code, permission)
