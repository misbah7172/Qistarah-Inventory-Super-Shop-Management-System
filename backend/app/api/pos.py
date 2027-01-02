"""Checkout at a counter (phase 42), customers there and bills on hold (phase 44)."""

import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, status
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
    CounterCustomerIn,
    CounterCustomerOut,
    HeldBillOut,
    HoldRequest,
    PricedCartOut,
    PriceRequest,
    RecalledBillOut,
)
from app.services import held_bill_service, pos_service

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


# --------------------------------------------------------------------------------- customers


@router.get("/customers", response_model=list[CounterCustomerOut])
def find_customers_endpoint(
    search: str = Query(min_length=2, max_length=160),
    _user: User = Depends(require_permission("pos:sell")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[CounterCustomerOut]:
    """The best few matches for a name or any part of a phone number."""
    return held_bill_service.find_customers(db, search)


@router.post(
    "/customers", response_model=CounterCustomerOut, status_code=status.HTTP_201_CREATED
)
def add_customer_endpoint(
    payload: CounterCustomerIn,
    current_user: User = Depends(require_permission("pos:sell")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CounterCustomerOut:
    return held_bill_service.add_customer(db, payload, actor=current_user)


# ------------------------------------------------------------------------------ bills on hold


@router.get("/holds", response_model=list[HeldBillOut])
def list_held_bills_endpoint(
    _user: User = Depends(require_permission("pos:hold")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[HeldBillOut]:
    """Every waiting bill of the branch, also of other cashiers and days; the newest first."""
    return held_bill_service.list_held(db, scope=scope)


@router.post("/holds", response_model=HeldBillOut, status_code=status.HTTP_201_CREATED)
def hold_bill_endpoint(
    payload: HoldRequest,
    current_user: User = Depends(require_permission("pos:hold")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
) -> HeldBillOut:
    return held_bill_service.hold_bill(
        db, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/holds/{bill_id}/recall", response_model=RecalledBillOut)
def recall_bill_endpoint(
    bill_id: uuid.UUID,
    current_user: User = Depends(require_permission("pos:hold")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
) -> RecalledBillOut:
    """Take the bill back to the screen. Only one person gets it."""
    return held_bill_service.recall_bill(
        db, bill_id, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@router.delete("/holds/{bill_id}", status_code=status.HTTP_204_NO_CONTENT)
def discard_bill_endpoint(
    bill_id: uuid.UUID,
    current_user: User = Depends(require_permission("pos:hold")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    """The customer does not come back."""
    held_bill_service.discard_bill(db, bill_id, actor=current_user, scope=scope)
