"""Offers of the shop (phase 46)."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.promotions import (
    OfferActiveRequest,
    OfferCheckOut,
    OfferCheckRequest,
    OfferOut,
    OfferSaveRequest,
)
from app.services import promotion_service

router = APIRouter(
    prefix="/promotions", tags=["promotions"], route_class=cost_redacting_route()
)


@router.get("", response_model=list[OfferOut])
def list_offers_endpoint(
    current: bool = False,
    _user: User = Depends(require_permission("promotions:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[OfferOut]:
    return promotion_service.list_offers(db, scope=scope, current=current)


@router.post("/check", response_model=OfferCheckOut)
def check_offer_endpoint(
    payload: OfferCheckRequest,
    _user: User = Depends(require_permission("promotions:manage")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OfferCheckOut:
    """Which products would go below their minimum price. Saves nothing."""
    promotion_service.require_branches(scope, payload.branch_ids)  # shows prices of branches
    return promotion_service.check_offer(db, payload)


@router.post("", response_model=OfferOut, status_code=status.HTTP_201_CREATED)
def create_offer_endpoint(
    payload: OfferSaveRequest,
    current_user: User = Depends(require_permission("promotions:manage")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OfferOut:
    return promotion_service.save_offer(db, payload, actor=current_user, scope=scope)


@router.put("/{offer_id}", response_model=OfferOut)
def update_offer_endpoint(
    offer_id: uuid.UUID,
    payload: OfferSaveRequest,
    current_user: User = Depends(require_permission("promotions:manage")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OfferOut:
    return promotion_service.save_offer(
        db, payload, offer_id=offer_id, actor=current_user, scope=scope
    )


@router.post("/{offer_id}/active", response_model=OfferOut)
def set_active_endpoint(
    offer_id: uuid.UUID,
    payload: OfferActiveRequest,
    current_user: User = Depends(require_permission("promotions:manage")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OfferOut:
    return promotion_service.set_active(
        db, offer_id, payload, actor=current_user, scope=scope
    )
