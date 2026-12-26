"""Variant group routes (preview / generate live under ``/items/{id}/variants``)."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.catalogue import (
    VariantGroupOut,
    VariantGroupUpdateRequest,
    VariantMemberRequest,
)
from app.services.variant_service import (
    delete_variant_group,
    get_variant_group,
    remove_group_member,
    set_group_member,
    update_variant_group,
)

router = APIRouter(
    prefix="/variant-groups", tags=["variant-groups"], route_class=cost_redacting_route()
)


@router.get("/{group_id}", response_model=VariantGroupOut)
def get_variant_group_endpoint(
    group_id: uuid.UUID,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VariantGroupOut:
    return get_variant_group(db, group_id)


@router.patch("/{group_id}", response_model=VariantGroupOut)
def update_variant_group_endpoint(
    group_id: uuid.UUID,
    payload: VariantGroupUpdateRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VariantGroupOut:
    return update_variant_group(db, group_id, payload, actor_id=current_user.id)


@router.put("/{group_id}/members/{item_id}", response_model=VariantGroupOut)
def set_group_member_endpoint(
    group_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: VariantMemberRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VariantGroupOut:
    return set_group_member(db, group_id, item_id, payload, actor_id=current_user.id)


@router.delete("/{group_id}/members/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_group_member_endpoint(
    group_id: uuid.UUID,
    item_id: uuid.UUID,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    remove_group_member(db, group_id, item_id, actor_id=current_user.id)


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_variant_group_endpoint(
    group_id: uuid.UUID,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_variant_group(db, group_id, actor_id=current_user.id)
