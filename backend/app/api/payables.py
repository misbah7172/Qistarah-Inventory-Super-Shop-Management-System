"""Accounts Payable API routes: Vendors, Bills, Payments, Purchase Returns, Reconciliation."""

import uuid

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.payables import (
    PayablesReconciliationOut,
    PurchaseReturnCreateRequest,
    PurchaseReturnOut,
    PurchaseReturnReverseRequest,
    VendorBillCreateRequest,
    VendorBillDetailOut,
    VendorBillPostRequest,
    VendorBillReverseRequest,
    VendorBillSummaryOut,
    VendorBillUpdateDraftRequest,
    VendorPaymentCreateRequest,
    VendorPaymentOut,
    VendorPaymentReverseRequest,
    VendorSummaryOut,
)
from app.services.expense_return_service import (
    create_purchase_return,
    get_purchase_return,
    list_purchase_returns,
    reverse_purchase_return,
)
from app.services.payables_service import (
    create_vendor_bill,
    create_vendor_payment,
    delete_draft_vendor_bill,
    get_vendor_bill_detail,
    get_vendor_payment,
    list_vendor_bills,
    list_vendor_payments,
    list_vendors_with_ap,
    post_vendor_bill,
    reconcile_payables,
    reverse_vendor_bill,
    reverse_vendor_payment,
    update_draft_vendor_bill,
)

router = APIRouter(prefix="/payables", tags=["payables"], route_class=cost_redacting_route())


@router.get("/vendors", response_model=list[VendorSummaryOut])
def list_vendors_endpoint(
    search: str | None = None,
    include_archived: bool = False,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[VendorSummaryOut]:
    return list_vendors_with_ap(
        db, search=search, include_archived=include_archived, scope=scope
    )


@router.get("/bills", response_model=list[VendorBillSummaryOut])
def list_vendor_bills_endpoint(
    vendor_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    purchase_order_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[VendorBillSummaryOut]:
    return list_vendor_bills(
        db,
        vendor_id=vendor_id,
        status_filter=status_filter,
        purchase_order_id=purchase_order_id,
        scope=scope,
    )


@router.get("/bills/{bill_id}", response_model=VendorBillDetailOut)
def get_vendor_bill_endpoint(
    bill_id: uuid.UUID,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorBillDetailOut:
    return get_vendor_bill_detail(db, bill_id, scope=scope)


@router.post("/bills", response_model=VendorBillDetailOut, status_code=status.HTTP_201_CREATED)
def create_vendor_bill_endpoint(
    payload: VendorBillCreateRequest,
    current_user: User = Depends(require_permission("payables:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> VendorBillDetailOut:
    return create_vendor_bill(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.patch("/bills/{bill_id}", response_model=VendorBillDetailOut)
def update_draft_vendor_bill_endpoint(
    bill_id: uuid.UUID,
    payload: VendorBillUpdateDraftRequest,
    current_user: User = Depends(require_permission("payables:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorBillDetailOut:
    return update_draft_vendor_bill(
        db, bill_id, payload, actor_id=current_user.id, scope=scope
    )


@router.delete("/bills/{bill_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_draft_vendor_bill_endpoint(
    bill_id: uuid.UUID,
    current_user: User = Depends(require_permission("payables:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_draft_vendor_bill(db, bill_id, actor_id=current_user.id, scope=scope)


@router.post("/bills/{bill_id}/post", response_model=VendorBillDetailOut)
def post_vendor_bill_endpoint(
    bill_id: uuid.UUID,
    payload: VendorBillPostRequest | None = None,
    current_user: User = Depends(require_permission("payables:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorBillDetailOut:
    return post_vendor_bill(
        db,
        bill_id,
        payload or VendorBillPostRequest(),
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.post("/bills/{bill_id}/reverse", response_model=VendorBillDetailOut)
def reverse_vendor_bill_endpoint(
    bill_id: uuid.UUID,
    payload: VendorBillReverseRequest,
    current_user: User = Depends(require_permission("payables:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorBillDetailOut:
    return reverse_vendor_bill(db, bill_id, payload, actor_id=current_user.id, scope=scope)


@router.get("/payments", response_model=list[VendorPaymentOut])
def list_vendor_payments_endpoint(
    vendor_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[VendorPaymentOut]:
    return list_vendor_payments(db, vendor_id=vendor_id, scope=scope)


@router.get("/payments/{payment_id}", response_model=VendorPaymentOut)
def get_vendor_payment_endpoint(
    payment_id: uuid.UUID,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorPaymentOut:
    return get_vendor_payment(db, payment_id, scope=scope)


@router.post("/payments", response_model=VendorPaymentOut, status_code=status.HTTP_201_CREATED)
def create_vendor_payment_endpoint(
    payload: VendorPaymentCreateRequest,
    current_user: User = Depends(require_permission("payables:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> VendorPaymentOut:
    return create_vendor_payment(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/payments/{payment_id}/reverse", response_model=VendorPaymentOut)
def reverse_vendor_payment_endpoint(
    payment_id: uuid.UUID,
    payload: VendorPaymentReverseRequest,
    current_user: User = Depends(require_permission("payables:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VendorPaymentOut:
    return reverse_vendor_payment(
        db, payment_id, payload, actor_id=current_user.id, scope=scope
    )


@router.get("/purchase-returns", response_model=list[PurchaseReturnOut])
def list_purchase_returns_endpoint(
    vendor_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[PurchaseReturnOut]:
    return list_purchase_returns(db, vendor_id=vendor_id, scope=scope)


@router.get("/purchase-returns/{return_id}", response_model=PurchaseReturnOut)
def get_purchase_return_endpoint(
    return_id: uuid.UUID,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PurchaseReturnOut:
    return get_purchase_return(db, return_id, scope=scope)


@router.post(
    "/purchase-returns",
    response_model=PurchaseReturnOut,
    status_code=status.HTTP_201_CREATED,
)
def create_purchase_return_endpoint(
    payload: PurchaseReturnCreateRequest,
    current_user: User = Depends(require_permission("purchase_returns:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PurchaseReturnOut:
    return create_purchase_return(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/purchase-returns/{return_id}/reverse", response_model=PurchaseReturnOut)
def reverse_purchase_return_endpoint(
    return_id: uuid.UUID,
    payload: PurchaseReturnReverseRequest,
    current_user: User = Depends(require_permission("purchase_returns:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PurchaseReturnOut:
    return reverse_purchase_return(
        db,
        return_id,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.get("/reconcile", response_model=PayablesReconciliationOut)
def reconcile_payables_endpoint(
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    # Company-wide control-account check: group users only (403 otherwise).
    _group: User = Depends(require_permission("branches:all")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PayablesReconciliationOut:
    return reconcile_payables(db)
