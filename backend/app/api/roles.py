"""Role management and permission catalogue routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_any_permission, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.roles import (
    PermissionModuleOut,
    RoleCreateRequest,
    RoleOut,
    RoleUpdateRequest,
)
from app.services.role_service import (
    create_role,
    delete_role,
    get_role_out,
    list_roles,
    permission_catalog_grouped,
    update_role,
)

router = APIRouter(prefix="/roles", tags=["roles"])
permissions_router = APIRouter(prefix="/permissions", tags=["roles"])


@router.get("", response_model=list[RoleOut])
def list_roles_endpoint(
    # users:manage may list roles too, for the role picker on the users page.
    _user: User = Depends(require_any_permission("roles:manage", "users:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[RoleOut]:
    return list_roles(db)


@router.post("", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
def create_role_endpoint(
    payload: RoleCreateRequest,
    current_user: User = Depends(require_permission("roles:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RoleOut:
    return create_role(db, payload, actor=current_user)


@router.get("/{role_id}", response_model=RoleOut)
def get_role_endpoint(
    role_id: uuid.UUID,
    _user: User = Depends(require_permission("roles:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RoleOut:
    return get_role_out(db, role_id)


@router.patch("/{role_id}", response_model=RoleOut)
def update_role_endpoint(
    role_id: uuid.UUID,
    payload: RoleUpdateRequest,
    current_user: User = Depends(require_permission("roles:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RoleOut:
    return update_role(db, role_id, payload, actor=current_user)


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role_endpoint(
    role_id: uuid.UUID,
    current_user: User = Depends(require_permission("roles:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_role(db, role_id, actor=current_user)


@permissions_router.get("", response_model=list[PermissionModuleOut])
def list_permissions_endpoint(
    _user: User = Depends(require_any_permission("roles:manage", "users:manage")),  # noqa: B008
) -> list[PermissionModuleOut]:
    return permission_catalog_grouped()
