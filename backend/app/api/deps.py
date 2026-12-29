"""FastAPI request dependencies for cookie authentication, CSRF, and RBAC."""

import hmac
import uuid
from collections.abc import Callable
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError, ValidationDomainError
from app.core.security import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME
from app.domain.branch_scope import BranchScope
from app.models.auth import User, UserSession
from app.services.auth_service import resolve_session, touch_session
from app.services.branch_service import resolve_user_branch_access
from app.services.cost_redaction import can_see_costs

__all__ = [
    "BRANCH_HEADER",
    "BranchScope",
    "client_ip",
    "get_auth_context",
    "get_auth_context_allow_password_change",
    "get_branch_scope",
    "get_current_user",
    "head_office_listing",
    "head_office_read",
    "head_office_write",
    "require_any_permission",
    "require_permission",
]

BRANCH_HEADER = "X-Branch-Id"
ALL_BRANCHES = "all"

PASSWORD_CHANGE_REQUIRED = "password_change_required"

# Where a reverse proxy in front of the backend can sit: loopback and private ranges.
_PROXY_NETWORKS = tuple(
    ip_network(cidr)
    for cidr in (
        "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7"
    )
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_auth_context_allow_password_change(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> tuple[UserSession, User]:
    """Authenticate the cookie session, enforce double-submit CSRF on unsafe methods and slide
    the idle timeout.

    Lets a user who must change their password through: only for /auth/me,
    /auth/change-password and /auth/logout. Every other route uses ``get_auth_context``.
    """
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        raise UnauthorizedError("Authentication required")

    session, user = resolve_session(db, raw_token)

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

    # Only a request that passed every check above counts as activity.
    touch_session(db, session)

    # Role + permissions were eager-loaded with the user; snapshot them once per request.
    user.cache_permissions()
    # Read by the cost-redacting routes (app/api/redaction.py) after the endpoint returns.
    request.state.can_see_costs = can_see_costs(user)
    return session, user


def get_auth_context(
    auth_ctx: tuple[UserSession, User] = Depends(  # noqa: B008
        get_auth_context_allow_password_change
    ),
) -> tuple[UserSession, User]:
    """Authenticated session and user; 403 until a required password change is done."""
    if auth_ctx[1].must_change_password:
        raise ForbiddenError(
            "You must change your password first", code=PASSWORD_CHANGE_REQUIRED
        )
    return auth_ctx


def client_ip(request: Request) -> str:
    """The client's address for rate limiting and audit.

    ``X-Forwarded-For`` is used only when the direct peer is a private / loopback proxy (Caddy
    on the compose network), and then only its right-most value: the one that proxy added.
    Anything further left was sent by the client and can be forged.
    """
    peer = request.client.host if request.client else "unknown"
    if not _is_private_address(peer):
        return peer
    forwarded = ",".join(request.headers.getlist("X-Forwarded-For")).rsplit(",", 1)[-1].strip()
    address = _parse_ip(forwarded)
    return str(address) if address is not None else peer


def _parse_ip(value: str) -> IPv4Address | IPv6Address | None:
    try:
        address = ip_address(value)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_private_address(value: str) -> bool:
    address = _parse_ip(value)
    return address is not None and any(address in network for network in _PROXY_NETWORKS)


def get_current_user(
    auth_ctx: tuple[UserSession, User] = Depends(get_auth_context),  # noqa: B008
) -> User:
    """Return the authenticated active user."""
    return auth_ctx[1]


def require_permission(permission: str) -> Callable[..., User]:
    """Return a FastAPI dependency enforcing a specific backend permission."""

    def dependency(
        request: Request,
        current_user: User = Depends(get_current_user),  # noqa: B008
    ) -> User:
        if permission not in current_user.effective_permissions:
            raise ForbiddenError(f"Permission '{permission}' required")
        # Also set here so the flag follows the user even when get_current_user is overridden.
        request.state.can_see_costs = can_see_costs(current_user)
        return current_user

    return dependency


def require_any_permission(*permissions: str) -> Callable[..., User]:
    """Dependency passing when the user holds at least one of ``permissions``."""

    def dependency(
        request: Request,
        current_user: User = Depends(get_current_user),  # noqa: B008
    ) -> User:
        if not current_user.effective_permissions.intersection(permissions):
            raise ForbiddenError(f"One of the permissions {', '.join(permissions)} is required")
        request.state.can_see_costs = can_see_costs(current_user)
        return current_user

    return dependency


def get_branch_scope(
    request: Request,
    current_user: User = Depends(get_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BranchScope:
    """Resolve the request's branch scope from the ``X-Branch-Id`` header.

    The header holds a branch id or ``all``; when missing the user's default branch is used.
    A role with data scope ``single`` is limited to the user's default branch (any other
    branch, or ``all``, is 403); see ``resolve_user_branch_access``.
    """
    access = resolve_user_branch_access(db, current_user)
    allowed = access.allowed_ids
    if not allowed:
        raise ForbiddenError("Your account is not assigned to any active branch")

    raw = (request.headers.get(BRANCH_HEADER) or "").strip()
    if not raw:
        active: uuid.UUID | None = access.default_branch_id
    elif raw.lower() == ALL_BRANCHES:
        if not access.can_view_all:
            raise ForbiddenError("Permission 'branches:all' required to view all branches")
        active = None
    else:
        try:
            active = uuid.UUID(raw)
        except ValueError as exc:
            raise ValidationDomainError(f"Invalid {BRANCH_HEADER} header") from exc
        if active not in allowed:
            raise ForbiddenError("You do not have access to the requested branch")

    return BranchScope(
        active_branch_id=active, allowed_ids=allowed, is_group=access.can_view_all
    )


# --------------------------------------------------------------- hidden modules: head office


def head_office_read(
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BranchScope:
    """Hidden-module detail / preview reads: the head office must be in scope (404)."""
    from app.services.branch_guard import require_head_office_scope

    require_head_office_scope(scope, db, write=False)
    return scope


def head_office_write(
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BranchScope:
    """Hidden-module mutations: the active branch must be the head office (422; 404 when the
    user cannot access the head office)."""
    from app.services.branch_guard import require_head_office_scope

    require_head_office_scope(scope, db, write=True)
    return scope


def head_office_listing(
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> bool:
    """Hidden-module lists: True when the head office is in scope (else return an empty list)."""
    from app.services.branch_guard import head_office_visible

    return head_office_visible(scope, db)
