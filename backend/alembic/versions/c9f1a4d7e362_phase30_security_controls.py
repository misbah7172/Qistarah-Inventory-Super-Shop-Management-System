"""phase 30: security controls - forced password change, idle timeout, single active session

Phase 1 part 4.

- ``users.must_change_password`` (existing users stay false: nobody is locked out by the
  upgrade) and ``users.password_changed_at``.
- ``user_sessions.last_seen_at`` (existing sessions: now) and ``user_sessions.revoke_reason``.
- ``system_settings.idle_timeout_minutes`` (default 30, 5..1440) and
  ``system_settings.single_active_session`` (default off).
- ``roles.single_active_session``; switched on for the system ``cashier`` role with a
  ``role.system_update`` audit row (actor NULL = system). The downgrade drops the columns and,
  while the cashier flag is still on, records switching it off (audit stays append-only).

Revision ID: c9f1a4d7e362
Revises: b7e4f2a9c351
Create Date: 2026-12-24
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9f1a4d7e362"
down_revision: str | None = "b7e4f2a9c351"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# System roles limited to one signed-in device; tests check it equals the SYSTEM_ROLES seed.
SINGLE_SESSION_ROLES: tuple[str, ...] = ("cashier",)

_AUDIT_ACTION = "role.system_update"
_MIGRATION = "phase30_security_controls"
_IDLE_CHECK = "ck_system_settings_idle_timeout_minutes"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "users", sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "user_sessions",
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.add_column("user_sessions", sa.Column("revoke_reason", sa.String(32), nullable=True))
    op.add_column(
        "system_settings",
        sa.Column("idle_timeout_minutes", sa.Integer(), nullable=False, server_default="30"),
    )
    op.create_check_constraint(
        op.f(_IDLE_CHECK), "system_settings", "idle_timeout_minutes BETWEEN 5 AND 1440"
    )
    op.add_column(
        "system_settings",
        sa.Column(
            "single_active_session", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "roles",
        sa.Column(
            "single_active_session", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )

    conn = op.get_bind()
    for role_code in SINGLE_SESSION_ROLES:
        role_id = conn.execute(
            sa.text(
                "UPDATE roles SET single_active_session = true "
                "WHERE code = :code AND is_system RETURNING id"
            ),
            {"code": role_code},
        ).scalar_one_or_none()
        if role_id is not None:
            _audit(conn, role_id, role_code, enabled=True)


def _audit(conn: sa.Connection, role_id: object, role_code: str, *, enabled: bool) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO audit_logs (id, actor_id, action, entity_type, entity_id, details) "
            "VALUES (gen_random_uuid(), NULL, :action, 'role', :eid, CAST(:details AS JSONB))"
        ),
        {
            "action": _AUDIT_ACTION,
            "eid": str(role_id),
            "details": json.dumps(
                {
                    "code": role_code,
                    "single_active_session": {"from": not enabled, "to": enabled},
                    "migration": _MIGRATION,
                }
            ),
        },
    )


def downgrade() -> None:
    conn = op.get_bind()
    for role_code in SINGLE_SESSION_ROLES:
        role_id = conn.execute(
            sa.text(
                "SELECT id FROM roles WHERE code = :code AND is_system AND single_active_session"
            ),
            {"code": role_code},
        ).scalar_one_or_none()
        if role_id is not None:
            _audit(conn, role_id, role_code, enabled=False)
    op.drop_column("roles", "single_active_session")
    op.drop_column("system_settings", "single_active_session")
    op.drop_constraint(op.f(_IDLE_CHECK), "system_settings", type_="check")
    op.drop_column("system_settings", "idle_timeout_minutes")
    op.drop_column("user_sessions", "revoke_reason")
    op.drop_column("user_sessions", "last_seen_at")
    op.drop_column("users", "password_changed_at")
    op.drop_column("users", "must_change_password")
