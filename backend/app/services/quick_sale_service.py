"""POS-style Quick Sale: post a sales invoice and receive full payment atomically.

Where the branch has counters, the seller needs an open cash drawer (phase 41).

Reuses the regular invoice and customer-payment services (stock, serials, COGS, AR and
the deposit posting all go through the same rules), but commits only once, so a failed
payment never leaves an unpaid invoice behind.

Branches (Phase 1 part 2c): the sale (invoice + payment + journals) belongs to the active
write branch and its stock location must be in that branch; the walk-in customer is shared
master data used by every branch.
"""

import uuid
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import PaymentMethod, RecipientType
from app.domain.permissions import PermissionHolder
from app.domain.pricing import WALK_IN_NAME
from app.models.accounting import Account
from app.models.cash import DrawerSession
from app.models.sales import SalesInvoice
from app.models.shipment import Recipient
from app.schemas.sales import (
    CustomerPaymentAllocationInput,
    CustomerPaymentCreateRequest,
    QuickSaleOut,
    QuickSaleRequest,
    SalesInvoiceCreateRequest,
)
from app.services.accounting_service import bootstrap_accounting_defaults, quantize_money
from app.services.cash_guard import (
    branch_uses_drawers,
    open_session_of,
    require_own_session,
)
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.payment_mode_service import resolve_payment_mode
from app.services.sales_service import (
    create_customer_payment,
    create_sales_invoice,
    get_sales_invoice_detail,
)
from app.services.settings_service import get_system_settings

CASH_ON_HAND_CODE = "1000"


def walk_in_customer(db: Session) -> Recipient:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarahwalk_in_customer'))"))
    cust = db.scalar(
        select(Recipient)
        .where(
            Recipient.name == WALK_IN_NAME,
            Recipient.recipient_type == RecipientType.CUSTOMER.value,
            Recipient.is_archived.is_(False),
        )
        .limit(1)
    )
    if cust is None:
        cust = Recipient(
            name=WALK_IN_NAME,
            recipient_type=RecipientType.CUSTOMER.value,
            payment_terms_days=0,
            default_currency=get_system_settings(db).currency_code,
            notes="Created automatically for Quick Sale (POS) counter sales.",
        )
        db.add(cust)
        db.flush()
    return cust


def _own_drawer(
    db: Session, payload: QuickSaleRequest, *, branch_id: uuid.UUID, actor_id: uuid.UUID
) -> DrawerSession | None:
    """Where the branch has counters, every sale (bKash too) belongs to the open drawer of the
    seller and to its shop day. Other branches sell as before."""
    if not branch_uses_drawers(db, branch_id):
        return None
    session = require_own_session(db, actor_id, branch_id=branch_id)
    if payload.payment_mode_id is None:
        raise ValidationDomainError(
            "Choose a payment method. This branch uses cash drawers, so a sale cannot name an "
            "account"
        )
    if payload.sale_date is not None and payload.sale_date != session.business_date:
        raise ValidationDomainError(
            f"Your cash drawer is open for the day {session.business_date.isoformat()}; the sale "
            "gets that date",
            code="drawer_date",
        )
    return session


def create_quick_sale(
    db: Session,
    payload: QuickSaleRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
) -> QuickSaleOut:
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="quick_sale_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return QuickSaleOut.model_validate(cached)

    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    session = _own_drawer(db, payload, branch_id=branch_id, actor_id=actor_id)
    sale_date = session.business_date if session is not None else payload.sale_date
    customer_id = payload.customer_id or walk_in_customer(db).id
    deposit_id = payload.deposit_account_id
    pay_with: list[uuid.UUID | None] = []
    if payload.payment_mode_id is not None:
        resolved = resolve_payment_mode(
            db,
            payload.payment_mode_id,
            branch_id=branch_id,
            reference=payload.reference_number,
            session=session or open_session_of(db, actor_id, branch_id=branch_id),
        )
        pay_with = [resolved.account_id, resolved.charge_account_id]
    else:
        if deposit_id is None and payload.payment_method == PaymentMethod.CASH:
            cash = db.scalar(select(Account).where(Account.code == CASH_ON_HAND_CODE))
            deposit_id = cash.id if cash is not None and cash.is_active else None
        pay_with = [deposit_id or get_system_settings(db).default_bank_account_id]

    invoice = create_sales_invoice(
        db,
        SalesInvoiceCreateRequest(
            customer_id=customer_id,
            location_id=payload.location_id,
            invoice_date=sale_date,
            due_date=sale_date,
            notes=payload.notes,
            post_immediately=True,
            allow_min_price_override=payload.allow_min_price_override,
            min_price_override_reason=payload.min_price_override_reason,
            lines=payload.lines,
        ),
        actor_id=actor_id,
        actor_role=actor_role,
        scope=scope,
        also_lock=pay_with,
        commit=False,
    )
    total = quantize_money(invoice.total)
    if total <= Decimal("0"):
        raise ValidationDomainError("Quick Sale total must be greater than zero")
    tendered = (
        quantize_money(payload.amount_tendered) if payload.amount_tendered is not None else None
    )
    # Weighed goods give totals like 41.0410. The customer pays what the screen shows (2 places);
    # the payment settles the full total.
    to_pay = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if tendered is not None and tendered < to_pay:
        raise ValidationDomainError(
            f"Amount tendered {tendered} is less than the sale total {to_pay}; "
            "use a regular invoice for part payments"
        )

    payment = create_customer_payment(
        db,
        CustomerPaymentCreateRequest(
            customer_id=customer_id,
            payment_date=invoice.invoice_date,
            reference_number=payload.reference_number,
            notes=f"Quick Sale {invoice.invoice_number}",
            allocations=[
                CustomerPaymentAllocationInput(invoice_id=invoice.id, amount_applied=total)
            ],
            **(
                {"payment_mode_id": payload.payment_mode_id}
                if payload.payment_mode_id is not None
                else {
                    "deposit_account_id": deposit_id,
                    "payment_method": payload.payment_method,
                }
            ),
        ),
        actor_id=actor_id,
        scope=scope,
        session=session,
        commit=False,
    )
    booked = db.get(SalesInvoice, invoice.id)
    assert booked is not None
    booked.drawer_session_id = session.id if session is not None else None
    if tendered is not None:
        booked.cash_tendered = tendered
        booked.change_given = quantize_money(max(Decimal("0"), tendered - to_pay))
    db.flush()
    db.expire_all()
    out = QuickSaleOut(
        invoice=get_sales_invoice_detail(db, invoice.id),
        payment=payment,
        amount_tendered=tendered,
        change_due=(
            quantize_money(max(Decimal("0"), tendered - to_pay))
            if tendered is not None
            else Decimal("0")
        ),
    )
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="quick_sale_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return out
