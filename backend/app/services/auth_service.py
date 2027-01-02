"""Authentication, session lifecycle, rate limiting, and user bootstrap services."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationDomainError,
)
from app.core.security import (
    generate_token,
    hash_login_identifier,
    hash_password,
    hash_session_token,
    verify_dummy_password,
    verify_password,
)
from app.domain.enums import LoginAttemptKind, SessionRevokeReason
from app.domain.permissions import SUPER_ADMIN
from app.models.auth import LoginAttempt, User, UserSession
from app.models.role import Role
from app.models.settings import AuditLog, SystemSetting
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

# Failed logins allowed per window. The tight limit is per account AND address, so one person's
# typing mistakes do not lock out colleagues behind the same shop address; the wider limits stop
# guessing many accounts from one address, or one account from many addresses.
MAX_FAILED_PER_ACCOUNT_AND_IP = 10
MAX_FAILED_PER_ACCOUNT = 50
MAX_FAILED_PER_IP = 100
MAX_FAILED_PASSWORD_CHANGES = 10  # wrong current passwords per user
ATTEMPT_RETENTION_HOURS = 24
ATTEMPT_PURGE_BATCH = 500
RATE_LIMIT_WINDOW_MINUTES = 15
DEFAULT_IDLE_TIMEOUT_MINUTES = 30
LAST_SEEN_UPDATE_SECONDS = 60
UNKNOWN_USER = "unknown"  # audit entity id when the typed identifier matches no user


class RateLimitedError(AppError):
    """Raised when login attempts exceed the allowed threshold."""

    def __init__(self, message: str = "Too many login attempts. Try again later.") -> None:
        super().__init__(message, status_code=429)


# ----------------------------------------------------------------------------- helpers


def _client_details(ip_address: str, user_agent: str | None) -> dict[str, object]:
    return {"ip": ip_address, "user_agent": (user_agent or "")[:255] or None}


def _lock_attempts(db: Session, *, identifier_hash: str, ip_address: str | None) -> None:
    """Make attempts on the same account or address take turns until the next commit.

    Always account first, then address (separate lock classes), so two requests cannot deadlock.
    """
    db.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtext("qistarah_attempt_account"), func.hashtext(identifier_hash)
            )
        )
    )
    if ip_address is not None:
        db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext("qistarah_attempt_ip"), func.hashtext(ip_address)
                )
            )
        )


def _window_start() -> datetime:
    return datetime.now(UTC) - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)


def _reserve_attempt(
    db: Session, *, kind: LoginAttemptKind, identifier_hash: str, ip_address: str
) -> uuid.UUID:
    """Count this attempt as failed before the password is checked, and commit.

    ``_attempt_succeeded`` clears it afterwards. Counting first, under the advisory locks, keeps
    parallel guesses within the limit without holding a transaction during the slow hash check.
    """
    now = datetime.now(UTC)
    attempt = LoginAttempt(
        id=uuid.uuid4(),
        kind=kind.value,
        identifier_hash=identifier_hash,
        ip_address=ip_address,
        succeeded=False,
        attempted_at=now,
    )
    db.add(attempt)
    db.flush()
    old = (
        select(LoginAttempt.id)
        .where(LoginAttempt.attempted_at < now - timedelta(hours=ATTEMPT_RETENTION_HOURS))
        .limit(ATTEMPT_PURGE_BATCH)
        .with_for_update(skip_locked=True)
    )
    db.execute(
        delete(LoginAttempt)
        .where(LoginAttempt.id.in_(old))
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return attempt.id


def _attempt_succeeded(db: Session, attempt_id: uuid.UUID) -> None:
    db.execute(
        update(LoginAttempt)
        .where(LoginAttempt.id == attempt_id)
        .values(succeeded=True)
        .execution_options(synchronize_session=False)
    )


def _lock_user(db: Session, user_id: uuid.UUID) -> User | None:
    """Lock and re-read a user row: serializes logins, password changes and admin edits.

    FOR NO KEY UPDATE, so inserts referencing the user (audit rows, documents) do not wait.
    """
    return db.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


def _revoke_user_sessions(
    db: Session,
    user_id: uuid.UUID,
    reason: SessionRevokeReason,
    *,
    except_session_id: uuid.UUID | None = None,
) -> int:
    """Revoke the user's live sessions in the current transaction; returns how many."""
    now = datetime.now(UTC)
    stmt = update(UserSession).where(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > now,
    )
    if except_session_id is not None:
        stmt = stmt.where(UserSession.id != except_session_id)
    revoked = db.scalars(
        stmt.values(revoked_at=now, revoke_reason=reason.value)
        .returning(UserSession.id)
        .execution_options(synchronize_session=False)
    ).all()
    return len(revoked)


# ----------------------------------------------------------------------------- login


def _find_login_user(db: Session, normalized_identifier: str) -> User | None:
    return db.scalar(
        select(User).where(
            or_(
                func.lower(User.username) == normalized_identifier,
                func.lower(User.email) == normalized_identifier,
            )
        )
    )


def _exceeded_login_limit(
    db: Session, *, identifier_hash: str, ip_address: str
) -> str | None:
    """Which login limit is used up, if any (callers hold ``_lock_attempts``)."""
    same_account = LoginAttempt.identifier_hash == identifier_hash
    same_ip = LoginAttempt.ip_address == ip_address
    both, account, ip = db.execute(
        select(
            func.count().filter(and_(same_account, same_ip)),
            func.count().filter(same_account),
            func.count().filter(same_ip),
        ).where(
            LoginAttempt.kind == LoginAttemptKind.LOGIN.value,
            LoginAttempt.attempted_at >= _window_start(),
            LoginAttempt.succeeded.is_(False),
            or_(same_account, same_ip),
        )
    ).one()
    if ip >= MAX_FAILED_PER_IP:
        return "ip"
    if account >= MAX_FAILED_PER_ACCOUNT:
        return "account"
    if both >= MAX_FAILED_PER_ACCOUNT_AND_IP:
        return "account_and_ip"
    return None


def _audit_login_blocked(
    db: Session, *, limit: str, user_id: uuid.UUID | None, ip_address: str, user_agent: str | None
) -> None:
    """Record a rate-limited login once per window and used-up limit.

    One row per address ("ip"), per account ("account") or per account and address; all unknown
    names count as one account and the typed text is never stored.
    """
    entity_id = str(user_id) if user_id is not None and limit != "ip" else UNKNOWN_USER
    already = select(AuditLog.id).where(
        AuditLog.action == "auth.login_blocked",
        AuditLog.entity_type == "user",
        AuditLog.entity_id == entity_id,
        AuditLog.created_at >= _window_start(),
        AuditLog.details["limit"].astext == limit,
    )
    if limit != "account":
        already = already.where(AuditLog.details["ip"].astext == ip_address)
    if db.scalar(already.limit(1)) is None:
        record_audit(
            db,
            actor_id=None,
            action="auth.login_blocked",
            entity_type="user",
            entity_id=entity_id,
            details={"limit": limit, **_client_details(ip_address, user_agent)},
        )


def _reject_login(
    db: Session,
    *,
    user_id: uuid.UUID | None,
    reason: str,
    ip_address: str,
    user_agent: str | None,
) -> NoReturn:
    """Audit a failed login (already counted), then raise the generic error."""
    record_audit(
        db,
        actor_id=None,
        action="auth.login_failed",
        entity_type="user",
        entity_id=str(user_id) if user_id is not None else UNKNOWN_USER,
        details={"reason": reason, **_client_details(ip_address, user_agent)},
    )
    db.commit()
    raise UnauthorizedError("Invalid credentials or inactive account")


def check_credentials(
    db: Session,
    *,
    identifier: str,
    password: str,
    ip_address: str,
    user_agent: str | None,
) -> tuple[User, uuid.UUID]:
    """The active user with this password, locked, and the id of the counted attempt (pass it to
    ``_attempt_succeeded``). Used by the login and by approvals at the counter, which share the
    limits on wrong passwords. Commits."""
    normalized = identifier.strip().lower()
    found = _find_login_user(db, normalized)
    found_id = found.id if found is not None else None
    verified_hash = found.password_hash if found is not None else None
    # The username and the email of an account share one counter.
    identifier_hash = hash_login_identifier(
        f"user:{found_id}" if found_id is not None else f"name:{normalized}"
    )

    _lock_attempts(db, identifier_hash=identifier_hash, ip_address=ip_address)
    limit = _exceeded_login_limit(db, identifier_hash=identifier_hash, ip_address=ip_address)
    if limit is not None:
        _audit_login_blocked(
            db, limit=limit, user_id=found_id, ip_address=ip_address, user_agent=user_agent
        )
        db.commit()
        raise RateLimitedError()
    attempt_id = _reserve_attempt(
        db,
        kind=LoginAttemptKind.LOGIN,
        identifier_hash=identifier_hash,
        ip_address=ip_address,
    )

    def reject(reason: str) -> NoReturn:
        _reject_login(
            db, user_id=found_id, reason=reason, ip_address=ip_address, user_agent=user_agent
        )

    # No transaction is open here: the hash check is slow on purpose.
    if found_id is None or verified_hash is None:
        verify_dummy_password(password)
        reject("unknown_user")
    if not verify_password(password, verified_hash):
        reject("wrong_password")

    user = _lock_user(db, found_id)
    # The password may have been reset, or the account disabled, while it was being verified.
    if user is None or user.password_hash != verified_hash:
        reject("wrong_password")
    if not user.is_active:
        reject("inactive")
    return user, attempt_id


def verify_approver(
    db: Session,
    *,
    identifier: str,
    password: str,
    ip_address: str,
    user_agent: str | None,
) -> User:
    """Check the password of a second person on the screen of somebody else. Opens no session.

    A wrong password is a 403, not a 401: the browser signs a person out after a 401."""
    try:
        user, attempt_id = check_credentials(
            db, identifier=identifier, password=password, ip_address=ip_address,
            user_agent=user_agent,
        )
    except UnauthorizedError as exc:
        raise ForbiddenError(
            "The username or password is wrong", code="approver_credentials"
        ) from exc
    if user.must_change_password:
        raise ForbiddenError(
            "This person must sign in and choose an own password first", code="approver_refused"
        )
    _attempt_succeeded(db, attempt_id)
    return user


def authenticate_user(
    db: Session,
    *,
    identifier: str,
    password: str,
    ip_address: str,
    user_agent: str | None,
) -> tuple[User, str, str, int]:
    """Authenticate credentials with rate limiting and return user + tokens + ttl.

    When the single-active-session rule applies (system setting or the user's role) the user's
    other sessions are revoked; the user row lock makes simultaneous logins take turns, so only
    the last one survives.
    """
    user, attempt_id = check_credentials(
        db, identifier=identifier, password=password, ip_address=ip_address, user_agent=user_agent
    )

    settings = get_settings()
    ttl_seconds = settings.session_ttl_hours * 3600
    raw_token = generate_token(32)
    csrf_token = generate_token(24)

    details = _client_details(ip_address, user_agent)
    single_for_all = db.scalar(
        select(SystemSetting.single_active_session).where(SystemSetting.id == 1)
    )
    if single_for_all or user.role.single_active_session:
        details["other_sessions_signed_out"] = _revoke_user_sessions(
            db, user.id, SessionRevokeReason.REPLACED
        )

    _attempt_succeeded(db, attempt_id)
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
    record_audit(
        db,
        actor_id=user.id,
        action="auth.login",
        entity_type="user",
        entity_id=str(user.id),
        details=details,
    )
    db.commit()
    return user, raw_token, csrf_token, ttl_seconds


# ----------------------------------------------------------------------------- sessions


def _session_ended(session: UserSession | None = None) -> UnauthorizedError:
    """401 for a dead session, with a code when the browser should explain why."""
    reason = session.revoke_reason if session is not None else None
    if reason == SessionRevokeReason.IDLE:
        return UnauthorizedError("Signed out after inactivity", code="session_idle")
    if reason == SessionRevokeReason.REPLACED:
        return UnauthorizedError("Signed in on another device", code="session_replaced")
    return UnauthorizedError("Session expired or invalid")


def resolve_session(db: Session, raw_token: str) -> tuple[UserSession, User]:
    """Return the live session and active user of a cookie token, or raise 401.

    Does not extend the session: ``touch_session`` does, once the request has passed CSRF.
    """
    idle_minutes = (
        select(SystemSetting.idle_timeout_minutes).where(SystemSetting.id == 1).scalar_subquery()
    )
    # Read fresh every time: another request may have revoked or extended the session, and
    # setting changes apply to the next request.
    row = db.execute(
        select(UserSession, idle_minutes)
        .where(UserSession.token_hash == hash_session_token(raw_token))
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise _session_ended()
    session: UserSession = row[0]
    now = datetime.now(UTC)
    if session.revoked_at is not None:
        raise _session_ended(session)
    if session.expires_at <= now:
        raise _session_ended()
    idle_cutoff = now - timedelta(minutes=row[1] or DEFAULT_IDLE_TIMEOUT_MINUTES)
    if session.last_seen_at < idle_cutoff:
        _revoke_idle_session(db, session, idle_cutoff)

    # Fresh role + permissions every request so role edits apply on the next request.
    user = db.scalar(
        select(User)
        .options(selectinload(User.role).selectinload(Role.permissions))
        .where(User.id == session.user_id)
        .execution_options(populate_existing=True)
    )
    if user is None or not user.is_active:
        raise _session_ended()
    return session, user


def _revoke_idle_session(db: Session, session: UserSession, idle_cutoff: datetime) -> None:
    """Revoke an idle session and raise; returns only if it was extended in the meantime."""
    db.execute(
        update(UserSession)
        .where(
            UserSession.id == session.id,
            UserSession.revoked_at.is_(None),
            UserSession.last_seen_at < idle_cutoff,
        )
        .values(revoked_at=datetime.now(UTC), revoke_reason=SessionRevokeReason.IDLE.value)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(session)
    if session.revoked_at is not None:
        raise _session_ended(session)


def touch_session(db: Session, session: UserSession) -> None:
    """Slide the idle timeout, at most once per minute.

    One conditional UPDATE, committed at once: the row lock is not held for the rest of the
    request, a later rollback cannot undo it, and a session revoked in the meantime stays
    revoked (the request is then rejected). Runs before the endpoint has done any work.
    """
    now = datetime.now(UTC)
    stale_before = now - timedelta(seconds=LAST_SEEN_UPDATE_SECONDS)
    if session.last_seen_at > stale_before:
        return
    touched = db.scalar(
        update(UserSession)
        .where(
            UserSession.id == session.id,
            UserSession.revoked_at.is_(None),
            UserSession.last_seen_at <= stale_before,
        )
        .values(last_seen_at=now)
        .returning(UserSession.id)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.refresh(session)
    # Nothing updated: a parallel request extended it first, or it has just been revoked.
    if touched is None and session.revoked_at is not None:
        raise _session_ended(session)


def logout_session(
    db: Session, session: UserSession, *, ip_address: str, user_agent: str | None
) -> None:
    """Revoke the current session at the user's request."""
    db.execute(
        update(UserSession)
        .where(UserSession.id == session.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC), revoke_reason=SessionRevokeReason.LOGOUT.value)
        .execution_options(synchronize_session=False)
    )
    record_audit(
        db,
        actor_id=session.user_id,
        action="auth.logout",
        entity_type="user",
        entity_id=str(session.user_id),
        details=_client_details(ip_address, user_agent),
    )
    db.commit()


def change_own_password(
    db: Session,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    current_password: str,
    new_password: str,
    ip_address: str,
    user_agent: str | None,
) -> tuple[User, str, str, int]:
    """Change the signed-in user's password; returns user + new tokens + remaining ttl.

    The current session gets new tokens (the old cookie stops working) and every other session
    of the user is revoked. Wrong current passwords are rate limited per user, so a stolen
    session cannot be used to guess it; these attempts are separate from login attempts.
    """
    identifier_hash = hash_login_identifier(f"user:{user_id}")
    _lock_attempts(db, identifier_hash=identifier_hash, ip_address=None)
    failed = db.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(
            LoginAttempt.kind == LoginAttemptKind.PASSWORD_CHANGE.value,
            LoginAttempt.identifier_hash == identifier_hash,
            LoginAttempt.attempted_at >= _window_start(),
            LoginAttempt.succeeded.is_(False),
        )
    )
    if (failed or 0) >= MAX_FAILED_PASSWORD_CHANGES:
        raise RateLimitedError("Too many wrong passwords. Try again later.")
    verified_hash = db.scalar(select(User.password_hash).where(User.id == user_id))
    if verified_hash is None:
        raise _session_ended()
    attempt_id = _reserve_attempt(
        db,
        kind=LoginAttemptKind.PASSWORD_CHANGE,
        identifier_hash=identifier_hash,
        ip_address=ip_address,
    )

    client = _client_details(ip_address, user_agent)

    def reject_wrong_password() -> NoReturn:
        record_audit(
            db,
            actor_id=user_id,
            action="user.password_change_failed",
            entity_type="user",
            entity_id=str(user_id),
            details=client,
        )
        db.commit()
        raise ValidationDomainError("Current password is incorrect")

    # Both hash operations are slow on purpose and run without an open transaction.
    if not verify_password(current_password, verified_hash):
        reject_wrong_password()
    new_hash = hash_password(new_password)

    user = _lock_user(db, user_id)
    if user is None:
        raise _session_ended()
    if user.password_hash != verified_hash:  # changed or reset meanwhile
        reject_wrong_password()
    _attempt_succeeded(db, attempt_id)
    problem = None
    if new_password == current_password:
        problem = "The new password must be different from the current one"
    elif new_password.strip().lower() in {user.username.lower(), user.email.lower()}:
        problem = "The new password cannot be your username or email"
    if problem is not None:
        db.commit()  # the current password was right: keep the attempt uncounted
        raise ValidationDomainError(problem)

    session = db.scalar(
        select(UserSession)
        .where(UserSession.id == session_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if session is None or session.revoked_at is not None:
        raise _session_ended(session)

    now = datetime.now(UTC)
    raw_token = generate_token(32)
    csrf_token = generate_token(24)
    session.token_hash = hash_session_token(raw_token)
    session.csrf_token = csrf_token
    session.last_seen_at = now
    was_forced = user.must_change_password
    user.password_hash = new_hash
    user.password_changed_at = now
    user.must_change_password = False
    signed_out = _revoke_user_sessions(
        db, user.id, SessionRevokeReason.PASSWORD_CHANGE, except_session_id=session.id
    )
    record_audit(
        db,
        actor_id=user.id,
        action="user.password_change",
        entity_type="user",
        entity_id=str(user.id),
        details={"forced": was_forced, "other_sessions_signed_out": signed_out, **client},
    )
    db.commit()
    db.refresh(user)
    return user, raw_token, csrf_token, max(int((session.expires_at - now).total_seconds()), 1)


# ----------------------------------------------------------------------------- users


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
    must_change_password: bool = False,
) -> User:
    """Create a new internal user with unique username and email.

    The role is given by id (API) or by code (CLI, bootstrap, seeds, tests). When ``actor`` is
    given the privilege-escalation guard applies. The user is assigned to ``branch_ids``
    (default ``default_branch_id``), or to the head office as their default branch when no
    branches are given. ``must_change_password`` makes them choose their own password first.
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
        must_change_password=must_change_password,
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
    """Update user profile, role, active state, or reset another user's password.

    A reset makes the user choose a new password at the next sign-in. One's own password is
    changed with ``change_own_password``, which asks for the current one.
    """
    actor_id = actor.id
    if password is not None and user_id == actor_id:
        raise ValidationDomainError(
            "To change your own password, use Change password (your current password is needed)"
        )
    user = _lock_user(db, user_id)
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
        user.must_change_password = True
        changes["password_reset"] = True

    # (An actor cannot deactivate or reset themselves; their own role change keeps them in.)
    if is_active is False or password is not None or (
        new_role is not None and user.id != actor_id
    ):
        _revoke_user_sessions(db, user.id, SessionRevokeReason.ADMIN)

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
        must_change_password=True,
    )
    logger.info("Bootstrapped initial admin user '%s'", settings.bootstrap_admin_username)
