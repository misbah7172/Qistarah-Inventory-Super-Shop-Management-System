"""Checkout at a counter (phase 42), customers there and bills on hold (phase 44), returns,
exchange and cancelling (phase 45)."""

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
    CancelApprovalRequest,
    CancelBillRequest,
    CancelledBillOut,
    CheckoutOut,
    CheckoutRequest,
    CounterBillDetailOut,
    CounterBillOut,
    CounterCustomerIn,
    CounterCustomerOut,
    CounterReturnOut,
    CounterReturnRequest,
    CreditOut,
    HeldBillOut,
    HoldRequest,
    PricedCartOut,
    PriceRequest,
    RecalledBillOut,
    ReturnApprovalRequest,
    ReturnPricedOut,
    ReturnPriceRequest,
)
from app.services import (
    customer_credit_service,
    held_bill_service,
    pos_return_service,
    pos_service,
)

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


@router.get("/customers/{customer_id}/credit", response_model=CreditOut)
def customer_credit_endpoint(
    customer_id: uuid.UUID,
    _user: User = Depends(require_permission("pos:sell")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CreditOut:
    """Credit from returns in this branch that can pay a bill here."""
    return CreditOut(
        available=customer_credit_service.available_credit(
            db, customer_id, branch_id=scope.require_write_branch()
        )
    )


# --------------------------------------------------------- returns, exchange and cancelling


@router.get("/bills", response_model=list[CounterBillOut])
def find_bills_endpoint(
    search: str = Query(default="", max_length=160),
    _user: User = Depends(require_permission("pos:return")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[CounterBillOut]:
    return pos_return_service.find_bills(db, search, scope=scope)


@router.get("/bills/{invoice_id}", response_model=CounterBillDetailOut)
def get_bill_endpoint(
    invoice_id: uuid.UUID,
    _user: User = Depends(require_permission("pos:return")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CounterBillDetailOut:
    return pos_return_service.get_bill(db, invoice_id, scope=scope)


@router.post("/returns/price", response_model=ReturnPricedOut)
def price_return_endpoint(
    payload: ReturnPriceRequest,
    current_user: User = Depends(require_permission("pos:return")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReturnPricedOut:
    """What goods that come back are worth, with the new goods of an exchange. Saves nothing."""
    return pos_return_service.price_return(db, payload, actor=current_user, scope=scope)


@router.post("/returns/approvals", response_model=ApprovalOut, status_code=status.HTTP_201_CREATED)
def approve_return_endpoint(
    payload: ReturnApprovalRequest,
    request: Request,
    current_user: User = Depends(require_permission("pos:return")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ApprovalOut:
    return pos_return_service.approve_return(
        db,
        payload,
        actor=current_user,
        scope=scope,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/returns", response_model=CounterReturnOut, status_code=status.HTTP_201_CREATED)
def take_back_endpoint(
    payload: CounterReturnRequest,
    current_user: User = Depends(require_permission("pos:return")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
) -> CounterReturnOut:
    """Return or exchange, with all money, in one step."""
    return pos_return_service.take_back(
        db, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@router.post(
    "/bills/{invoice_id}/cancel-approval",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
def approve_cancel_endpoint(
    invoice_id: uuid.UUID,
    payload: CancelApprovalRequest,
    request: Request,
    current_user: User = Depends(require_permission("pos:return")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ApprovalOut:
    return pos_return_service.approve_cancel(
        db,
        invoice_id,
        payload.username,
        payload.password,
        actor=current_user,
        scope=scope,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/bills/{invoice_id}/cancel", response_model=CancelledBillOut)
def cancel_bill_endpoint(
    invoice_id: uuid.UUID,
    payload: CancelBillRequest,
    current_user: User = Depends(require_permission("pos:return")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
) -> CancelledBillOut:
    """Undo a whole bill of today, with its payments."""
    return pos_return_service.cancel_bill(
        db,
        invoice_id,
        payload,
        actor=current_user,
        scope=scope,
        idempotency_key=idempotency_key,
    )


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
