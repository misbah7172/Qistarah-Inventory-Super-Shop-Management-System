"""Checkout at a counter (phase 42)."""

from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, client_ip, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.pos import (
    ApprovalOut,
    ApprovalRequest,
    CheckoutOut,
    CheckoutRequest,
    PricedCartOut,
    PriceRequest,
)
from app.services import pos_service

router = APIRouter(prefix="/pos", tags=["pos"], route_class=cost_redacting_route())


@router.post("/price", response_model=PricedCartOut)
def price_endpoint(
    payload: PriceRequest,
    current_user: User = Depends(require_permission("pos:sell")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PricedCartOut:
    """What the bill costs now and whether a manager must approve it. Saves nothing."""
    return pos_service.price_preview(db, payload, actor=current_user, scope=scope)


@router.post("/approvals", response_model=ApprovalOut, status_code=status.HTTP_201_CREATED)
def approve_endpoint(
    payload: ApprovalRequest,
    request: Request,
    current_user: User = Depends(require_permission("pos:sell")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ApprovalOut:
    """A manager types their own password on the screen of the cashier, for this bill only."""
    return pos_service.approve_cart(
        db,
        payload,
        actor=current_user,
        scope=scope,
        ip_address=client_ip(request),
        user_agent=request.headers.get("User-Agent"),
    )


@router.post("/checkout", response_model=CheckoutOut, status_code=status.HTTP_201_CREATED)
def checkout_endpoint(
    payload: CheckoutRequest,
    current_user: User = Depends(require_permission("pos:sell")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
) -> CheckoutOut:
    """Invoice and all payments in one step: everything is saved, or nothing."""
    return pos_service.checkout(
        db, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )
