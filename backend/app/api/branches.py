"""Branch master and user-branch assignment routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.models.auth import User
from app.models.branch import Branch, UserBranch
from app.schemas.branches import (
    BranchCreateRequest,
    BranchOut,
    BranchSummaryOut,
    BranchUpdateRequest,
    UserBranchAssignmentOut,
    UserBranchAssignmentRequest,
)
from app.services.branch_service import (
    create_branch,
    get_branch,
    get_user_assignments,
    list_branches,
    set_user_branches,
    update_branch,
)

router = APIRouter(prefix="/branches", tags=["branches"])


def _assignment_out(
    user_id: uuid.UUID, rows: list[tuple[UserBranch, Branch]]
) -> UserBranchAssignmentOut:
    return UserBranchAssignmentOut(
        user_id=user_id,
        branch_ids=[ub.branch_id for ub, _b in rows],
        default_branch_id=next((ub.branch_id for ub, _b in rows if ub.is_default), None),
        branches=[BranchSummaryOut.model_validate(b) for _ub, b in rows],
    )


@router.get("", response_model=list[BranchOut])
def list_branches_endpoint(
    include_inactive: bool = False,
    current_user: User = Depends(require_permission("branches:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BranchOut]:
    rows = list_branches(db, current_user, include_inactive=include_inactive)
    return [BranchOut.model_validate(b) for b in rows]


@router.post("", response_model=BranchOut, status_code=status.HTTP_201_CREATED)
def create_branch_endpoint(
    payload: BranchCreateRequest,
    current_user: User = Depends(require_permission("branches:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BranchOut:
    return BranchOut.model_validate(create_branch(db, payload, actor_id=current_user.id))


@router.get("/users/{user_id}", response_model=UserBranchAssignmentOut)
def get_user_branches_endpoint(
    user_id: uuid.UUID,
    _user: User = Depends(require_permission("branches:manage")),  # noqa: B008
    _users_admin: User = Depends(require_permission("users:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> UserBranchAssignmentOut:
    return _assignment_out(user_id, get_user_assignments(db, user_id))


@router.put("/users/{user_id}", response_model=UserBranchAssignmentOut)
def set_user_branches_endpoint(
    user_id: uuid.UUID,
    payload: UserBranchAssignmentRequest,
    current_user: User = Depends(require_permission("branches:manage")),  # noqa: B008
    _users_admin: User = Depends(require_permission("users:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> UserBranchAssignmentOut:
    rows = set_user_branches(
        db,
        user_id=user_id,
        branch_ids=payload.branch_ids,
        default_branch_id=payload.default_branch_id,
        actor_id=current_user.id,
        actor=current_user,
    )
    return _assignment_out(user_id, rows)


@router.get("/{branch_id}", response_model=BranchOut)
def get_branch_endpoint(
    branch_id: uuid.UUID,
    current_user: User = Depends(require_permission("branches:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BranchOut:
    return BranchOut.model_validate(get_branch(db, current_user, branch_id))


@router.patch("/{branch_id}", response_model=BranchOut)
def update_branch_endpoint(
    branch_id: uuid.UUID,
    payload: BranchUpdateRequest,
    current_user: User = Depends(require_permission("branches:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BranchOut:
    return BranchOut.model_validate(
        update_branch(db, branch_id, payload, actor_id=current_user.id)
    )
