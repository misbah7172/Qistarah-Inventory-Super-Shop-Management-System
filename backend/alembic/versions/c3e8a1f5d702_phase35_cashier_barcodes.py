"""phase 35: cashiers no longer change product barcodes

Owner decision: a swapped barcode sells an expensive item at a cheap price, so the seeded
``cashier`` role loses ``barcodes:write`` (add, generate, set primary, delete). It keeps
``barcodes:scan``. Other seeded roles and custom roles are not touched; the custom ones that hold
it are listed in the output. The removal writes a
``role.system_revoke`` audit row (actor NULL = system). The downgrade gives the permission back
only when this migration removed it and nobody granted it again, with a ``role.system_grant`` row.

Revision ID: c3e8a1f5d702
Revises: b9d4f7a1c286
Create Date: 2026-12-26
"""

import json
import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3e8a1f5d702"
down_revision: str | None = "b9d4f7a1c286"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Literal (migrations do not import app code); tests/test_roles.py applies it to the seed.
_REVOKES: tuple[tuple[str, str], ...] = (("cashier", "barcodes:write"),)

log = logging.getLogger("alembic.runtime.migration")

_GRANT_ACTION = "role.system_grant"
_REVOKE_ACTION = "role.system_revoke"
_MIGRATION = "phase35_cashier_barcodes"


def upgrade() -> None:
    conn = op.get_bind()
    for role_code, permission in _REVOKES:
        role_id = conn.execute(
            sa.text(
                "DELETE FROM role_permissions rp USING roles r WHERE r.id = rp.role_id "
                "AND r.is_system AND r.code = :code AND rp.permission = :perm RETURNING r.id"
            ),
            {"code": role_code, "perm": permission},
        ).scalar_one_or_none()
        if role_id is not None:
            _audit(conn, _REVOKE_ACTION, role_id, role_code, permission)
    custom = conn.execute(
        sa.text(
            "SELECT r.code FROM roles r JOIN role_permissions rp ON rp.role_id = r.id "
            "WHERE NOT r.is_system AND rp.permission = 'barcodes:write' ORDER BY r.code"
        )
    ).scalars().all()
    if custom:
        log.warning(
            "Custom roles may still add, change and delete barcodes (barcodes:write; not "
            "changed, check them in the role editor): %s",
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
            "SELECT r.id, r.code, a.details->>'permission' "
            "FROM audit_logs a JOIN roles r ON CAST(r.id AS TEXT) = a.entity_id "
            "WHERE a.entity_type = 'role' AND a.action IN (:revoke, :grant) "
            "AND a.details->>'migration' = :migration "
            "GROUP BY 1, 2, 3 HAVING count(*) FILTER (WHERE a.action = :revoke) "
            "> count(*) FILTER (WHERE a.action = :grant)"
        ),
        {"revoke": _REVOKE_ACTION, "grant": _GRANT_ACTION, "migration": _MIGRATION},
    ).all()
    for role_id, role_code, permission in rows:
        added = conn.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission) VALUES (:rid, :perm) "
                "ON CONFLICT DO NOTHING RETURNING role_id"
            ),
            {"rid": role_id, "perm": permission},
        ).first()
        if added is not None:  # else an admin granted it again
            _audit(conn, _GRANT_ACTION, role_id, role_code, permission)
