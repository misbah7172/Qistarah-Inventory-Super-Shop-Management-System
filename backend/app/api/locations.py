"""Storage location routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.catalogue import LocationCreateRequest, LocationOut, LocationUpdateRequest
from app.services.catalogue_service import (
    create_location,
    delete_location,
    list_locations,
    update_location,
)

router = APIRouter(prefix="/locations", tags=["locations"])


@router.get("", response_model=list[LocationOut])
def list_locations_endpoint(
    include_inactive: bool = False,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[LocationOut]:
    locs = list_locations(db, include_inactive=include_inactive, scope=scope)
    return [LocationOut.model_validate(loc) for loc in locs]


@router.post("", response_model=LocationOut, status_code=status.HTTP_201_CREATED)
def create_location_endpoint(
    payload: LocationCreateRequest,
    current_user: User = Depends(require_permission("locations:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> LocationOut:
    loc = create_location(db, payload, actor_id=current_user.id, scope=scope)
    return LocationOut.model_validate(loc)


@router.patch("/{location_id}", response_model=LocationOut)
def update_location_endpoint(
    location_id: uuid.UUID,
    payload: LocationUpdateRequest,
    current_user: User = Depends(require_permission("locations:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> LocationOut:
    loc = update_location(
        db, location_id, payload, actor_id=current_user.id, scope=scope
    )
    return LocationOut.model_validate(loc)


@router.delete("/{location_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_location_endpoint(
    location_id: uuid.UUID,
    current_user: User = Depends(require_permission("locations:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_location(db, location_id, actor_id=current_user.id, scope=scope)
