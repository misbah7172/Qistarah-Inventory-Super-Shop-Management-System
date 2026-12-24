"""Authentication routes: login, logout, own password change, and session introspection."""

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import client_ip, get_auth_context_allow_password_change
from app.core.database import get_db
from app.core.security import clear_auth_cookies, set_auth_cookies
from app.models.auth import User, UserSession
from app.schemas.auth import AuthMeResponse, ChangePasswordRequest, LoginRequest, UserOut
from app.schemas.branches import BranchSummaryOut
from app.services.auth_service import authenticate_user, change_own_password, logout_session
from app.services.branch_service import resolve_user_branch_access
from app.services.role_service import auth_role_out
from app.services.settings_service import get_system_settings

router = APIRouter(prefix="/auth", tags=["auth"])


def _auth_me(db: Session, user: User) -> AuthMeResponse:
    perms = sorted(user.effective_permissions)
    access = resolve_user_branch_access(db, user)
    return AuthMeResponse(
        user=UserOut.model_validate(user),
        permissions=perms,
        role=auth_role_out(user.role),
        branches=[BranchSummaryOut.model_validate(b) for b in access.branches],
        default_branch_id=access.default_branch_id,
        can_view_all_branches=access.can_view_all,
        must_change_password=user.must_change_password,
        idle_timeout_minutes=get_system_settings(db).idle_timeout_minutes,
    )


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
        ip_address=client_ip(request),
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
    request: Request,
    response: Response,
    auth_ctx: tuple[UserSession, User] = Depends(  # noqa: B008
        get_auth_context_allow_password_change
    ),
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    """Revoke current server session and clear cookies."""
    session, _user = auth_ctx
    logout_session(
        db,
        session,
        ip_address=client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    clear_auth_cookies(response)


@router.post("/change-password", response_model=AuthMeResponse)
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    auth_ctx: tuple[UserSession, User] = Depends(  # noqa: B008
        get_auth_context_allow_password_change
    ),
    db: Session = Depends(get_db),  # noqa: B008
) -> AuthMeResponse:
    """Change one's own password; issues new cookies and signs out the other devices."""
    session, current_user = auth_ctx
    user, raw_token, csrf_token, ttl_seconds = change_own_password(
        db,
        user_id=current_user.id,
        session_id=session.id,
        current_password=payload.current_password,
        new_password=payload.new_password,
        ip_address=client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )
    set_auth_cookies(
        response,
        session_token=raw_token,
        csrf_token=csrf_token,
        max_age_seconds=ttl_seconds,
    )
    return _auth_me(db, user)


@router.get("/me", response_model=AuthMeResponse)
def me(
    auth_ctx: tuple[UserSession, User] = Depends(  # noqa: B008
        get_auth_context_allow_password_change
    ),
    db: Session = Depends(get_db),  # noqa: B008
) -> AuthMeResponse:
    """Return current user, effective permissions and branch access."""
    _session, user = auth_ctx
    return _auth_me(db, user)
