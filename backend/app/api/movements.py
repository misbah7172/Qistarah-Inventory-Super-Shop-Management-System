"""Stock movement ledger query and reversal routes."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.inventory import ReverseMovementRequest, StockMovementOut
from app.services.cost_redaction import can_see_costs
from app.services.inventory_service import delete_movement, list_movements, reverse_movement

router = APIRouter(prefix="/movements", tags=["movements"], route_class=cost_redacting_route())


@router.get("", response_model=PaginatedResponse[StockMovementOut])
def list_movements_endpoint(
    item_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    movement_type: str | None = None,
    performed_by: uuid.UUID | None = None,
    reference_id: str | None = None,
    batch_id: uuid.UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    sort: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    current_user: User = Depends(require_permission("movements:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[StockMovementOut]:
    items, total = list_movements(
        db,
        item_id=item_id,
        location_id=location_id,
        movement_type=movement_type,
        performed_by=performed_by,
        reference_id=reference_id,
        batch_id=batch_id,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        can_see_costs=can_see_costs(current_user),
        page=page,
        page_size=page_size,
        scope=scope,
    )
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


@router.delete("/{movement_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_movement_endpoint(
    movement_id: uuid.UUID,
    current_user: User = Depends(require_permission("stock:reverse")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_movement(db, movement_id, actor_id=current_user.id, scope=scope)


@router.post(
    "/{movement_id}/reverse",
    response_model=StockMovementOut,
    status_code=status.HTTP_201_CREATED,
)
def reverse_movement_endpoint(
    movement_id: uuid.UUID,
    payload: ReverseMovementRequest,
    current_user: User = Depends(require_permission("stock:reverse")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockMovementOut:
    return reverse_movement(
        db,
        movement_id,
        reason=payload.reason,
        actor_id=current_user.id,
        scope=scope,
    )
