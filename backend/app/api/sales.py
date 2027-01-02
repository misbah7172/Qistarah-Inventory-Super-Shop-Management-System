"""Accounts Receivable API routes: Customers AR, Quotations, Invoices, Payments, Sales Returns."""

import uuid

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.common import PaginatedResponse
from app.schemas.sales import (
    CustomerPaymentCreateRequest,
    CustomerPaymentOut,
    CustomerPaymentReverseRequest,
    CustomerRefundRequest,
    CustomerRefundReverseRequest,
    CustomerSummaryOut,
    QuickSaleOut,
    QuickSaleRequest,
    QuotationConvertRequest,
    QuotationCreateRequest,
    QuotationOut,
    QuotationUpdateRequest,
    ReceivablesReconciliationOut,
    SalesInvoiceCreateRequest,
    SalesInvoiceDetailOut,
    SalesInvoiceFromShipmentRequest,
    SalesInvoicePostRequest,
    SalesInvoiceReverseRequest,
    SalesInvoiceSummaryOut,
    SalesInvoiceUpdateDraftRequest,
    SalesReturnCreateRequest,
    SalesReturnOut,
    SalesReturnReverseRequest,
)
from app.services.cost_redaction import can_see_costs
from app.services.customer_credit_service import refund_sales_return, reverse_refund
from app.services.quick_sale_service import create_quick_sale
from app.services.sales_return_service import (
    create_sales_return,
    get_sales_return,
    list_sales_returns,
    reverse_sales_return,
)
from app.services.sales_service import (
    convert_quotation_to_invoice,
    create_customer_payment,
    create_invoice_from_shipment,
    create_quotation,
    create_sales_invoice,
    delete_draft_sales_invoice,
    delete_quotation,
    get_customer_payment,
    get_quotation,
    get_sales_invoice_detail,
    list_customer_payments,
    list_customers_with_ar,
    list_quotations,
    list_sales_invoices,
    page_customer_payments,
    page_sales_invoices,
    post_sales_invoice,
    reconcile_receivables,
    reverse_customer_payment,
    reverse_sales_invoice,
    update_draft_sales_invoice,
    update_quotation,
)

router = APIRouter(prefix="/sales", tags=["sales"], route_class=cost_redacting_route())


@router.get("/customers", response_model=list[CustomerSummaryOut])
def list_customers_endpoint(
    search: str | None = None,
    include_archived: bool = False,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[CustomerSummaryOut]:
    return list_customers_with_ar(
        db, search=search, include_archived=include_archived, scope=scope
    )


@router.get("/quotations", response_model=list[QuotationOut])
def list_quotations_endpoint(
    customer_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[QuotationOut]:
    return list_quotations(
        db, customer_id=customer_id, status_filter=status_filter, scope=scope
    )


@router.get("/quotations/{quotation_id}", response_model=QuotationOut)
def get_quotation_endpoint(
    quotation_id: uuid.UUID,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> QuotationOut:
    return get_quotation(db, quotation_id, scope=scope)


@router.post("/quotations", response_model=QuotationOut, status_code=status.HTTP_201_CREATED)
def create_quotation_endpoint(
    payload: QuotationCreateRequest,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> QuotationOut:
    return create_quotation(
        db, payload, actor_id=current_user.id, actor_role=current_user.role, scope=scope
    )


@router.patch("/quotations/{quotation_id}", response_model=QuotationOut)
def update_quotation_endpoint(
    quotation_id: uuid.UUID,
    payload: QuotationUpdateRequest,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> QuotationOut:
    return update_quotation(
        db,
        quotation_id,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.delete("/quotations/{quotation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_quotation_endpoint(
    quotation_id: uuid.UUID,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_quotation(db, quotation_id, actor_id=current_user.id, scope=scope)


@router.post(
    "/quotations/{quotation_id}/convert-to-invoice",
    response_model=SalesInvoiceDetailOut,
    status_code=status.HTTP_201_CREATED,
)
def convert_quotation_endpoint(
    quotation_id: uuid.UUID,
    payload: QuotationConvertRequest | None = None,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> SalesInvoiceDetailOut:
    return convert_quotation_to_invoice(
        db,
        quotation_id,
        payload or QuotationConvertRequest(),
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.get("/invoices", response_model=list[SalesInvoiceSummaryOut])
def list_sales_invoices_endpoint(
    customer_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    only_open: bool = False,
    limit: int = Query(default=500, ge=1, le=500),
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[SalesInvoiceSummaryOut]:
    return list_sales_invoices(
        db,
        customer_id=customer_id,
        status_filter=status_filter,
        only_open=only_open,
        limit=limit,
        scope=scope,
    )


@router.get("/invoices/page", response_model=PaginatedResponse[SalesInvoiceSummaryOut])
def page_sales_invoices_endpoint(
    customer_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    search: str | None = Query(default=None, max_length=160),
    sort: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[SalesInvoiceSummaryOut]:
    rows, total = page_sales_invoices(
        db,
        customer_id=customer_id,
        status_filter=status_filter,
        search=search,
        sort=sort,
        can_see_costs=can_see_costs(current_user),
        page=page,
        page_size=page_size,
        scope=scope,
    )
    return PaginatedResponse(items=rows, total=total, page=page, page_size=page_size)


@router.get("/invoices/{invoice_id}", response_model=SalesInvoiceDetailOut)
def get_sales_invoice_endpoint(
    invoice_id: uuid.UUID,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SalesInvoiceDetailOut:
    return get_sales_invoice_detail(db, invoice_id, scope=scope)


@router.post(
    "/invoices",
    response_model=SalesInvoiceDetailOut,
    status_code=status.HTTP_201_CREATED,
)
def create_sales_invoice_endpoint(
    payload: SalesInvoiceCreateRequest,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> SalesInvoiceDetailOut:
    return create_sales_invoice(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post(
    "/invoices/from-shipment",
    response_model=SalesInvoiceDetailOut,
    status_code=status.HTTP_201_CREATED,
)
def create_invoice_from_shipment_endpoint(
    payload: SalesInvoiceFromShipmentRequest,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> SalesInvoiceDetailOut:
    return create_invoice_from_shipment(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.patch("/invoices/{invoice_id}", response_model=SalesInvoiceDetailOut)
def update_draft_sales_invoice_endpoint(
    invoice_id: uuid.UUID,
    payload: SalesInvoiceUpdateDraftRequest,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SalesInvoiceDetailOut:
    return update_draft_sales_invoice(
        db,
        invoice_id,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.delete("/invoices/{invoice_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_draft_sales_invoice_endpoint(
    invoice_id: uuid.UUID,
    current_user: User = Depends(require_permission("sales:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_draft_sales_invoice(db, invoice_id, actor_id=current_user.id, scope=scope)


@router.post("/invoices/{invoice_id}/post", response_model=SalesInvoiceDetailOut)
def post_sales_invoice_endpoint(
    invoice_id: uuid.UUID,
    payload: SalesInvoicePostRequest | None = None,
    current_user: User = Depends(require_permission("sales:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SalesInvoiceDetailOut:
    return post_sales_invoice(
        db,
        invoice_id,
        payload or SalesInvoicePostRequest(),
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.post("/invoices/{invoice_id}/reverse", response_model=SalesInvoiceDetailOut)
def reverse_sales_invoice_endpoint(
    invoice_id: uuid.UUID,
    payload: SalesInvoiceReverseRequest,
    current_user: User = Depends(require_permission("sales:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SalesInvoiceDetailOut:
    return reverse_sales_invoice(
        db, invoice_id, payload, actor_id=current_user.id, scope=scope
    )


@router.get("/payments", response_model=list[CustomerPaymentOut])
def list_customer_payments_endpoint(
    customer_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[CustomerPaymentOut]:
    return list_customer_payments(db, customer_id=customer_id, scope=scope)


@router.get("/payments/page", response_model=PaginatedResponse[CustomerPaymentOut])
def page_customer_payments_endpoint(
    customer_id: uuid.UUID | None = None,
    search: str | None = Query(default=None, max_length=160),
    sort: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=50, ge=1, le=200),
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[CustomerPaymentOut]:
    rows, total = page_customer_payments(
        db,
        customer_id=customer_id,
        search=search,
        sort=sort,
        page=page,
        page_size=page_size,
        scope=scope,
    )
    return PaginatedResponse(items=rows, total=total, page=page, page_size=page_size)


@router.get("/payments/{payment_id}", response_model=CustomerPaymentOut)
def get_customer_payment_endpoint(
    payment_id: uuid.UUID,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CustomerPaymentOut:
    return get_customer_payment(db, payment_id, scope=scope)


@router.post(
    "/payments",
    response_model=CustomerPaymentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_customer_payment_endpoint(
    payload: CustomerPaymentCreateRequest,
    current_user: User = Depends(require_permission("sales:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> CustomerPaymentOut:
    return create_customer_payment(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/payments/{payment_id}/reverse", response_model=CustomerPaymentOut)
def reverse_customer_payment_endpoint(
    payment_id: uuid.UUID,
    payload: CustomerPaymentReverseRequest,
    current_user: User = Depends(require_permission("sales:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CustomerPaymentOut:
    return reverse_customer_payment(
        db, payment_id, payload, actor_id=current_user.id, scope=scope
    )


@router.get("/returns", response_model=list[SalesReturnOut])
def list_sales_returns_endpoint(
    customer_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[SalesReturnOut]:
    return list_sales_returns(db, customer_id=customer_id, scope=scope)


@router.get("/returns/{return_id}", response_model=SalesReturnOut)
def get_sales_return_endpoint(
    return_id: uuid.UUID,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SalesReturnOut:
    return get_sales_return(db, return_id, scope=scope)


@router.post(
    "/returns",
    response_model=SalesReturnOut,
    status_code=status.HTTP_201_CREATED,
)
def create_sales_return_endpoint(
    payload: SalesReturnCreateRequest,
    current_user: User = Depends(require_permission("sales_returns:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> SalesReturnOut:
    return create_sales_return(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/returns/{return_id}/reverse", response_model=SalesReturnOut)
def reverse_sales_return_endpoint(
    return_id: uuid.UUID,
    payload: SalesReturnReverseRequest,
    current_user: User = Depends(require_permission("sales_returns:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SalesReturnOut:
    return reverse_sales_return(db, return_id, payload, actor_id=current_user.id, scope=scope)


@router.post(
    "/returns/{return_id}/refund",
    response_model=SalesReturnOut,
    status_code=status.HTTP_201_CREATED,
)
def refund_sales_return_endpoint(
    return_id: uuid.UUID,
    payload: CustomerRefundRequest,
    current_user: User = Depends(require_permission("sales_returns:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
) -> SalesReturnOut:
    """Give the customer money for credit that a return left over."""
    return refund_sales_return(
        db, return_id, payload, actor=current_user, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/refunds/{refund_id}/reverse", response_model=SalesReturnOut)
def reverse_refund_endpoint(
    refund_id: uuid.UUID,
    payload: CustomerRefundReverseRequest,
    current_user: User = Depends(require_permission("sales_returns:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> SalesReturnOut:
    return reverse_refund(db, refund_id, payload.reason, actor=current_user, scope=scope)


@router.get("/reconcile", response_model=ReceivablesReconciliationOut)
def reconcile_receivables_endpoint(
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    # Company-wide control-account check: group users only (403 otherwise).
    _group: User = Depends(require_permission("branches:all")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReceivablesReconciliationOut:
    return reconcile_receivables(db)


@router.post("/quick-sale", response_model=QuickSaleOut, status_code=status.HTTP_201_CREATED)
def create_quick_sale_endpoint(
    payload: QuickSaleRequest,
    current_user: User = Depends(require_permission("sales:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> QuickSaleOut:
    """POS-style checkout: posted invoice plus full payment, all-or-nothing."""
    return create_quick_sale(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )
