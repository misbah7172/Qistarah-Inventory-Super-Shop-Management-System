"""FastAPI request dependencies for cookie authentication, CSRF, and RBAC."""

import hmac
from collections.abc import Callable

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.security import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME
from app.domain.permissions import has_permission
from app.models.auth import User, UserSession
from app.services.auth_service import get_session_and_user

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_auth_context(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> tuple[UserSession, User]:
    """Authenticate cookie session and enforce double-submit CSRF on unsafe methods."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        raise UnauthorizedError("Authentication required")

    resolved = get_session_and_user(db, raw_token)
    if resolved is None:
        raise UnauthorizedError("Session expired or invalid")

    session, user = resolved

    if request.method.upper() not in SAFE_METHODS:
        csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME)
        csrf_header = request.headers.get("X-CSRF-Token")
        if (
            not csrf_cookie
            or not csrf_header
            or not hmac.compare_digest(csrf_cookie, csrf_header)
            or not hmac.compare_digest(session.csrf_token, csrf_header)
        ):
            raise ForbiddenError("Invalid or missing CSRF token")

    return session, user


def get_current_user(
    auth_ctx: tuple[UserSession, User] = Depends(get_auth_context),  # noqa: B008
) -> User:
    """Return the authenticated active user."""
    return auth_ctx[1]


def require_permission(permission: str) -> Callable[[User], User]:
    """Return a FastAPI dependency enforcing a specific backend permission."""

    def dependency(current_user: User = Depends(get_current_user)) -> User:  # noqa: B008
        if not has_permission(current_user.role, permission):
            raise ForbiddenError(f"Permission '{permission}' required")
        return current_user

    return dependency
