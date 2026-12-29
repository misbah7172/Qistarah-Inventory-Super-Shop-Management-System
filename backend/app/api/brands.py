"""Brand master routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.catalogue import BrandCreateRequest, BrandOut, BrandUpdateRequest
from app.services.brand_service import create_brand, delete_brand, list_brands, update_brand

router = APIRouter(prefix="/brands", tags=["brands"])


@router.get("", response_model=list[BrandOut])
def list_brands_endpoint(
    include_inactive: bool = False,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BrandOut]:
    return list_brands(db, include_inactive=include_inactive)


@router.post("", response_model=BrandOut, status_code=status.HTTP_201_CREATED)
def create_brand_endpoint(
    payload: BrandCreateRequest,
    current_user: User = Depends(require_permission("categories:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BrandOut:
    return create_brand(db, payload, actor_id=current_user.id)


@router.patch("/{brand_id}", response_model=BrandOut)
def update_brand_endpoint(
    brand_id: uuid.UUID,
    payload: BrandUpdateRequest,
    current_user: User = Depends(require_permission("categories:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BrandOut:
    return update_brand(db, brand_id, payload, actor_id=current_user.id)


@router.delete("/{brand_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_brand_endpoint(
    brand_id: uuid.UUID,
    current_user: User = Depends(require_permission("categories:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_brand(db, brand_id, actor_id=current_user.id)
