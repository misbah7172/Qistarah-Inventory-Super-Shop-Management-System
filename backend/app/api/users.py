"""Admin user management routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.auth import UserCreateRequest, UserOut, UserUpdateRequest
from app.services.auth_service import create_user, update_user

router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=list[UserOut])
def list_users_endpoint(
    _user: User = Depends(require_permission("users:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[UserOut]:
    users = db.scalars(select(User).order_by(User.created_at.desc())).all()
    return [UserOut.model_validate(u) for u in users]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user_endpoint(
    payload: UserCreateRequest,
    current_user: User = Depends(require_permission("users:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> UserOut:
    user = create_user(
        db,
        username=payload.username,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        role_id=payload.role_id,
        actor_id=current_user.id,
        actor=current_user,
        must_change_password=True,
    )
    return UserOut.model_validate(user)


@router.patch("/{user_id}", response_model=UserOut)
def update_user_endpoint(
    user_id: uuid.UUID,
    payload: UserUpdateRequest,
    current_user: User = Depends(require_permission("users:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> UserOut:
    user = update_user(
        db,
        user_id=user_id,
        full_name=payload.full_name,
        role_id=payload.role_id,
        is_active=payload.is_active,
        password=payload.password,
        actor=current_user,
    )
    return UserOut.model_validate(user)
