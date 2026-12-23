"""Authentication routes: login, logout, and current session introspection."""

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import get_auth_context
from app.core.database import get_db
from app.core.security import clear_auth_cookies, set_auth_cookies
from app.domain.enums import UserRole
from app.domain.permissions import ROLE_PERMISSIONS
from app.models.auth import User, UserSession
from app.schemas.auth import AuthMeResponse, LoginRequest, UserOut
from app.schemas.branches import BranchSummaryOut
from app.services.auth_service import authenticate_user, revoke_session
from app.services.branch_service import resolve_user_branch_access

router = APIRouter(prefix="/auth", tags=["auth"])


def _auth_me(db: Session, user: User) -> AuthMeResponse:
    perms = sorted(ROLE_PERMISSIONS[UserRole(user.role)])
    access = resolve_user_branch_access(db, user)
    return AuthMeResponse(
        user=UserOut.model_validate(user),
        permissions=perms,
        branches=[BranchSummaryOut.model_validate(b) for b in access.branches],
        default_branch_id=access.default_branch_id,
        can_view_all_branches=access.can_view_all,
    )


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.post("/login", response_model=AuthMeResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
) -> AuthMeResponse:
    """Authenticate user and issue HttpOnly session + CSRF cookies."""
    user, raw_token, csrf_token, ttl_seconds = authenticate_user(
        db,
        identifier=payload.identifier,
        password=payload.password,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    set_auth_cookies(
        response,
        session_token=raw_token,
        csrf_token=csrf_token,
        max_age_seconds=ttl_seconds,
    )
    return _auth_me(db, user)


@router.post("/logout", status_code=204)
def logout(
    response: Response,
    auth_ctx: tuple[UserSession, User] = Depends(get_auth_context),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    """Revoke current server session and clear cookies."""
    session, _user = auth_ctx
    revoke_session(db, session)
    clear_auth_cookies(response)


@router.get("/me", response_model=AuthMeResponse)
def me(
    auth_ctx: tuple[UserSession, User] = Depends(get_auth_context),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AuthMeResponse:
    """Return current user, effective permissions and branch access."""
    _session, user = auth_ctx
    return _auth_me(db, user)
