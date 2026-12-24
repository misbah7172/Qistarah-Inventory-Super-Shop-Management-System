"""phase 31: login attempts - separate purposes, keyed identifier hash

Security-review fixes for phase 30.

- ``login_attempts.kind`` (``login`` / ``password_change``): a typed login name can no longer
  fill the change-password limiter of another user.
- ``login_attempts.identifier`` (typed text, sometimes a password) becomes ``identifier_hash``,
  a keyed HMAC. The username and email of an account share one key.
- Existing rows are short-lived rate-limit data: only failed attempts of the last 15 minutes
  still matter and are converted; the rest is deleted. ``change-password:...`` rows are deleted
  too, because real ones cannot be told from typed ones. ``audit_logs`` is not touched.

The downgrade deletes all rows (a hash cannot be turned back into the identifier); running
lockouts end.

Revision ID: d4b8e2c6f173
Revises: c9f1a4d7e362
Create Date: 2026-12-24
"""

import hashlib
import hmac
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.config import get_settings

revision: str = "d4b8e2c6f173"
down_revision: str | None = "c9f1a4d7e362"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def identifier_hash(value: str, secret_key: str) -> str:
    """Literal copy of ``app.core.security.hash_login_identifier`` (tests compare them)."""
    return hmac.new(
        secret_key.encode("utf-8"), f"login-attempt:{value}".encode(), hashlib.sha256
    ).hexdigest()


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "DELETE FROM login_attempts WHERE succeeded "
            "OR attempted_at < now() - interval '15 minutes' "
            "OR identifier LIKE 'change-password:%'"
        )
    )
    op.add_column(
        "login_attempts",
        sa.Column("kind", sa.String(24), nullable=False, server_default="login"),
    )
    op.alter_column("login_attempts", "kind", server_default=None)
    op.drop_index("ix_login_attempts_identifier_time", table_name="login_attempts")
    op.alter_column("login_attempts", "identifier", new_column_name="identifier_hash")

    secret_key = get_settings().secret_key
    rows = conn.execute(
        sa.text(
            "SELECT a.id, a.identifier_hash, (SELECT CAST(u.id AS TEXT) FROM users u "
            "WHERE lower(u.username) = a.identifier_hash OR lower(u.email) = a.identifier_hash "
            "LIMIT 1) FROM login_attempts a"
        )
    ).all()
    for attempt_id, identifier, user_id in rows:
        key = f"user:{user_id}" if user_id is not None else f"name:{identifier}"
        conn.execute(
            sa.text("UPDATE login_attempts SET identifier_hash = :hash WHERE id = :id"),
            {"hash": identifier_hash(key, secret_key), "id": attempt_id},
        )
    op.alter_column(
        "login_attempts",
        "identifier_hash",
        type_=sa.String(64),
        existing_type=sa.String(255),
        existing_nullable=False,
    )
    op.create_index(
        "ix_login_attempts_kind_identifier_time",
        "login_attempts",
        ["kind", "identifier_hash", "attempted_at"],
    )
    # Cheap purge of old rows.
    op.create_index("ix_login_attempts_attempted_at", "login_attempts", ["attempted_at"])


def downgrade() -> None:
    op.execute("DELETE FROM login_attempts")
    op.drop_index("ix_login_attempts_attempted_at", table_name="login_attempts")
    op.drop_index("ix_login_attempts_kind_identifier_time", table_name="login_attempts")
    op.alter_column(
        "login_attempts",
        "identifier_hash",
        new_column_name="identifier",
        type_=sa.String(255),
        existing_type=sa.String(64),
        existing_nullable=False,
    )
    op.create_index(
        "ix_login_attempts_identifier_time", "login_attempts", ["identifier", "attempted_at"]
    )
    op.drop_column("login_attempts", "kind")
