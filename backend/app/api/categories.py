"""Category management routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.catalogue import CategoryCreateRequest, CategoryOut, CategoryUpdateRequest
from app.services.catalogue_service import (
    create_category,
    delete_category,
    list_categories,
    update_category,
)

router = APIRouter(prefix="/categories", tags=["categories"])


@router.get("", response_model=list[CategoryOut])
def list_categories_endpoint(
    include_inactive: bool = False,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[CategoryOut]:
    cats = list_categories(db, include_inactive=include_inactive)
    return [CategoryOut.model_validate(c) for c in cats]


@router.post("", response_model=CategoryOut, status_code=status.HTTP_201_CREATED)
def create_category_endpoint(
    payload: CategoryCreateRequest,
    current_user: User = Depends(require_permission("categories:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CategoryOut:
    cat = create_category(db, payload, actor_id=current_user.id)
    return CategoryOut.model_validate(cat)


@router.patch("/{category_id}", response_model=CategoryOut)
def update_category_endpoint(
    category_id: uuid.UUID,
    payload: CategoryUpdateRequest,
    current_user: User = Depends(require_permission("categories:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CategoryOut:
    cat = update_category(db, category_id, payload, actor_id=current_user.id)
    return CategoryOut.model_validate(cat)


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_category_endpoint(
    category_id: uuid.UUID,
    current_user: User = Depends(require_permission("categories:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_category(db, category_id, actor_id=current_user.id)
