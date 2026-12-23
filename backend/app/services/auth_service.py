"""Authentication, session lifecycle, rate limiting, and user bootstrap services."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, UnauthorizedError
from app.core.security import (
    generate_token,
    hash_password,
    hash_session_token,
    verify_password,
)
from app.domain.enums import UserRole
from app.models.auth import LoginAttempt, User, UserSession
from app.services.audit_service import record_audit
from app.services.branch_service import assign_initial_branches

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
    user = db.get(User, session.user_id)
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
    role: UserRole,
    actor_id: uuid.UUID | None,
    branch_ids: list[uuid.UUID] | None = None,
    default_branch_id: uuid.UUID | None = None,
) -> User:
    """Create a new internal user with unique username and email.

    The user is assigned to ``branch_ids`` (default ``default_branch_id``), or to the head
    office as their default branch when no branches are given.
    """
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
        role=role.value,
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
        details={"username": user.username, "role": user.role},
    )
    db.commit()
    db.refresh(user)
    return user


def update_user(
    db: Session,
    *,
    user_id: uuid.UUID,
    full_name: str | None,
    role: UserRole | None,
    is_active: bool | None,
    password: str | None,
    actor_id: uuid.UUID,
) -> User:
    """Update user profile, role, active state, or reset password."""
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")

    if user.id == actor_id and is_active is False:
        raise ConflictError("You cannot deactivate your own active account")

    changes: dict[str, object] = {}
    if full_name is not None:
        user.full_name = full_name.strip()
        changes["full_name"] = user.full_name
    if role is not None and role.value != user.role:
        user.role = role.value
        changes["role"] = user.role
    if is_active is not None and is_active != user.is_active:
        user.is_active = is_active
        changes["is_active"] = user.is_active
    if password is not None:
        user.password_hash = hash_password(password)
        changes["password_reset"] = True

    if is_active is False or password is not None or role is not None:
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
        action="user.update",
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
        role=UserRole.ADMIN,
        actor_id=None,
    )
    logger.info("Bootstrapped initial admin user '%s'", settings.bootstrap_admin_username)
