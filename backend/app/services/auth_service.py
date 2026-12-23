"""Authentication, session lifecycle, rate limiting, and user bootstrap services."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, UnauthorizedError
from app.core.security import (
    generate_token,
    hash_password,
    hash_session_token,
    verify_password,
)
from app.domain.permissions import SUPER_ADMIN
from app.models.auth import LoginAttempt, User, UserSession
from app.models.role import Role
from app.services.audit_service import record_audit
from app.services.branch_service import assign_initial_branches
from app.services.role_service import (
    assert_can_assign_role,
    assert_can_manage_user,
    ensure_super_admin_remains,
    get_role,
    get_role_by_code,
    lock_role_assignments,
)

logger = logging.getLogger(__name__)

MAX_FAILED_ATTEMPTS = 10
RATE_LIMIT_WINDOW_MINUTES = 15


class RateLimitedError(AppError):
    """Raised when login attempts exceed the allowed threshold."""

    def __init__(self, message: str = "Too many login attempts. Try again later.") -> None:
        super().__init__(message, status_code=429)


def _ensure_not_rate_limited(db: Session, *, identifier: str, ip_address: str) -> None:
    cutoff = datetime.now(UTC) - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
    failed_count = db.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(
            LoginAttempt.attempted_at >= cutoff,
            LoginAttempt.succeeded.is_(False),
            or_(
                LoginAttempt.identifier == identifier.lower(),
                LoginAttempt.ip_address == ip_address,
            ),
        )
    )
    if (failed_count or 0) >= MAX_FAILED_ATTEMPTS:
        raise RateLimitedError()


def authenticate_user(
    db: Session,
    *,
    identifier: str,
    password: str,
    ip_address: str,
    user_agent: str | None,
) -> tuple[User, str, str, int]:
    """Authenticate credentials with rate limiting and return user + tokens + ttl."""
    normalized = identifier.strip().lower()
    _ensure_not_rate_limited(db, identifier=normalized, ip_address=ip_address)

    user = db.scalar(
        select(User).where(
            or_(
                func.lower(User.username) == normalized,
                func.lower(User.email) == normalized,
            )
        )
    )

    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        db.add(
            LoginAttempt(
                identifier=normalized,
                ip_address=ip_address,
                succeeded=False,
            )
        )
        db.commit()
        raise UnauthorizedError("Invalid credentials or inactive account")

    settings = get_settings()
    ttl_seconds = settings.session_ttl_hours * 3600
    raw_token = generate_token(32)
    csrf_token = generate_token(24)

    db.add(
        LoginAttempt(
            identifier=normalized,
            ip_address=ip_address,
            succeeded=True,
        )
    )
    db.add(
        UserSession(
            user_id=user.id,
            token_hash=hash_session_token(raw_token),
            csrf_token=csrf_token,
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
            ip_address=ip_address,
            user_agent=(user_agent or "")[:255] or None,
        )
    )
    db.commit()
    return user, raw_token, csrf_token, ttl_seconds


def get_session_and_user(db: Session, raw_token: str) -> tuple[UserSession, User] | None:
    """Resolve an active, non-expired session and active user from cookie token."""
    token_hash = hash_session_token(raw_token)
    now = datetime.now(UTC)
    session = db.scalar(
        select(UserSession).where(
            UserSession.token_hash == token_hash,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
    )
    if session is None:
        return None
    # Fresh role + permissions every request so role edits apply on the next request.
    user = db.scalar(
        select(User)
        .options(selectinload(User.role).selectinload(Role.permissions))
        .where(User.id == session.user_id)
        .execution_options(populate_existing=True)
    )
    if user is None or not user.is_active:
        return None
    return session, user


def revoke_session(db: Session, session: UserSession) -> None:
    """Revoke a single session."""
    session.revoked_at = datetime.now(UTC)
    db.commit()


def create_user(
    db: Session,
    *,
    username: str,
    email: str,
    full_name: str,
    password: str,
    role_id: uuid.UUID | None = None,
    role_code: str | None = None,
    actor_id: uuid.UUID | None,
    actor: User | None = None,
    branch_ids: list[uuid.UUID] | None = None,
    default_branch_id: uuid.UUID | None = None,
) -> User:
    """Create a new internal user with unique username and email.

    The role is given by id (API) or by code (CLI, bootstrap, seeds, tests). When ``actor`` is
    given the privilege-escalation guard applies. The user is assigned to ``branch_ids``
    (default ``default_branch_id``), or to the head office as their default branch when no
    branches are given.
    """
    if (role_id is None) == (role_code is None):
        raise ValueError("Pass exactly one of role_id / role_code")
    # Serialize with role edits so the role cannot be changed/deactivated between check and use.
    lock_role_assignments(db)
    role = get_role(db, role_id) if role_id is not None else get_role_by_code(db, str(role_code))
    assert_can_assign_role(actor, role)
    clean_username = username.strip()
    clean_email = email.strip().lower()
    existing = db.scalar(
        select(User).where(
            or_(
                func.lower(User.username) == clean_username.lower(),
                func.lower(User.email) == clean_email,
            )
        )
    )
    if existing is not None:
        raise ConflictError("A user with that username or email already exists")

    user = User(
        username=clean_username,
        email=clean_email,
        full_name=full_name.strip(),
        password_hash=hash_password(password),
        role_id=role.id,
        is_active=True,
    )
    db.add(user)
    db.flush()
    assign_initial_branches(
        db, user_id=user.id, branch_ids=branch_ids, default_branch_id=default_branch_id
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="user.create",
        entity_type="user",
        entity_id=str(user.id),
        details={"username": user.username, "role": role.code},
    )
    db.commit()
    db.refresh(user)
    return user


def update_user(
    db: Session,
    *,
    user_id: uuid.UUID,
    full_name: str | None,
    role_id: uuid.UUID | None,
    is_active: bool | None,
    password: str | None,
    actor: User,
) -> User:
    """Update user profile, role, active state, or reset password."""
    actor_id = actor.id
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    assert_can_manage_user(actor, user)

    if user.id == actor_id and is_active is False:
        raise ConflictError("You cannot deactivate your own active account")

    new_role = None
    if role_id is not None and role_id != user.role_id:
        new_role = get_role(db, role_id)
        assert_can_assign_role(actor, new_role)
    if new_role is not None or is_active is False:
        lock_role_assignments(db)
        ensure_super_admin_remains(db, user, new_role=new_role, new_is_active=is_active)

    changes: dict[str, object] = {}
    if full_name is not None:
        user.full_name = full_name.strip()
        changes["full_name"] = user.full_name
    if new_role is not None:
        changes["role"] = {"from": user.role.code, "to": new_role.code}
        user.role_id = new_role.id
        user.role = new_role
    if is_active is not None and is_active != user.is_active:
        user.is_active = is_active
        changes["is_active"] = user.is_active
    if password is not None:
        user.password_hash = hash_password(password)
        changes["password_reset"] = True

    if is_active is False or password is not None or new_role is not None:
        now = datetime.now(UTC)
        sessions = db.scalars(
            select(UserSession).where(
                UserSession.user_id == user.id,
                UserSession.revoked_at.is_(None),
            )
        ).all()
        for sess in sessions:
            if sess.user_id != actor_id or is_active is False or password is not None:
                sess.revoked_at = now

    record_audit(
        db,
        actor_id=actor_id,
        action="user.role_change" if new_role is not None else "user.update",
        entity_type="user",
        entity_id=str(user.id),
        details=changes,
    )
    db.commit()
    db.refresh(user)
    return user


def bootstrap_admin_if_configured(db: Session) -> None:
    """Create initial admin from environment variables only when no users exist."""
    settings = get_settings()
    if not (
        settings.bootstrap_admin_username
        and settings.bootstrap_admin_email
        and settings.bootstrap_admin_password
    ):
        return

    user_count = db.scalar(select(func.count()).select_from(User))
    if (user_count or 0) > 0:
        return

    create_user(
        db,
        username=settings.bootstrap_admin_username,
        email=settings.bootstrap_admin_email,
        full_name=settings.bootstrap_admin_full_name,
        password=settings.bootstrap_admin_password,
        role_code=SUPER_ADMIN,
        actor_id=None,
    )
    logger.info("Bootstrapped initial admin user '%s'", settings.bootstrap_admin_username)
