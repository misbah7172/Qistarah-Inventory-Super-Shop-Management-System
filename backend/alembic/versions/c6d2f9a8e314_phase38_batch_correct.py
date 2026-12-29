"""phase 38: a separate permission to correct batches

Owner decision: only the owner and the super admin correct a batch number or date. Until now that
was ``stock:batches`` together with ``branches:all``, so a branch manager role that got all
branches could do it too. The seeded ``super_admin`` and ``owner_admin`` get
``stock:batch_correct``, each with a ``role.system_grant`` audit row (actor NULL = system). Other
roles are not touched.

The older version does not know the permission: the downgrade revokes it wherever it is held, with
``role.system_revoke`` audit rows.

Revision ID: c6d2f9a8e314
Revises: a4e7c1d9b536
Create Date: 2026-12-27
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6d2f9a8e314"
down_revision: str | Sequence[str] | None = "a4e7c1d9b536"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSION = "stock:batch_correct"
# (system role, permission) added to the seed; checked by tests/test_roles.py.
_GRANTS: list[tuple[str, str]] = [("super_admin", PERMISSION), ("owner_admin", PERMISSION)]


def _audit(action: str, key: str, role_id: object, role_code: str) -> None:
    details = {
        "code": role_code,
        key: [PERMISSION],
        "permission": PERMISSION,
        "migration": "phase38_batch_correct",
    }
    op.get_bind().execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {"action": action, "eid": str(role_id), "details": json.dumps(details)},
    )


def upgrade() -> None:
    conn = op.get_bind()
    for role_code, permission in _GRANTS:
        role_id = conn.scalar(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission) "
                "SELECT id, :perm FROM roles WHERE code = :code AND is_system "
                "ON CONFLICT DO NOTHING RETURNING role_id"
            ),
            {"code": role_code, "perm": permission},
        )
        if role_id is not None:
            _audit("role.system_grant", "permissions_added", role_id, role_code)


def downgrade() -> None:
    conn = op.get_bind()
    for role_id, role_code in conn.execute(
        sa.text(
            "DELETE FROM role_permissions rp USING roles r "
            "WHERE r.id = rp.role_id AND rp.permission = :perm RETURNING r.id, r.code"
        ),
        {"perm": PERMISSION},
    ).all():
        _audit("role.system_revoke", "permissions_removed", role_id, role_code)
