"""Checkout at a counter: price the bill, ask for an approval where needed, and book the invoice
with all its payments in one transaction.

- The server calculates the bill (``price_cart``). The browser only shows it, and checkout refuses
  when payments plus due are not exactly the calculated amount.
- The discount on the whole bill is spread over the lines in proportion to their value, so returns,
  VAT, profit and the minimum price see the real price of every line.
- Discount limits come from the role. ``max_line_discount_pct`` counts per line,
  ``max_invoice_discount_pct`` and ``max_discount_amount`` for all discounts of the bill together.
  Above them, or to let a named customer pay later, somebody with ``pos:approve`` types their own
  password; the approval is bound to exactly this bill (``cart_hash``) and used once.
- The minimum price is not part of that: only ``sales:min_price_override`` sells below it.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, ForbiddenError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import PaymentModeKind, RecipientType, SalesInvoiceStatus
from app.domain.permissions import has_permission
from app.domain.pricing import WALK_IN_NAME
from app.models.auth import User
from app.models.branch import Branch
from app.models.cash import Counter, DrawerSession
from app.models.catalogue import InventoryItem
from app.models.pos import PosApproval
from app.models.sales import SalesInvoice, SalesInvoiceLine
from app.models.shipment import Recipient
from app.schemas.pos import (
    ApprovalNeedOut,
    ApprovalOut,
    ApprovalRequest,
    CartIn,
    CheckoutOut,
    CheckoutRequest,
    PricedCartOut,
    PricedLineOut,
    PriceRequest,
    ReceiptHeadOut,
)
from app.schemas.sales import (
    CustomerPaymentAllocationInput,
    CustomerPaymentCreateRequest,
    CustomerPaymentOut,
    InvoiceLineInput,
    SalesInvoiceCreateRequest,
)
from app.services.accounting_service import bootstrap_accounting_defaults, quantize_money
from app.services.audit_service import record_audit
from app.services.auth_service import verify_approver
from app.services.branch_service import resolve_user_branch_access
from app.services.cash_guard import require_own_session
from app.services.drawer_service import require_key
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.payment_mode_service import ResolvedMode, resolve_payment_mode
from app.services.pricing_service import enforce_minimum, money_text, plain_number
from app.services.quick_sale_service import walk_in_customer
from app.services.sales_service import (
    build_invoice_lines,
    create_customer_payment,
    create_sales_invoice,
    get_sales_invoice_detail,
)

APPROVE = "pos:approve"
NO_LIMIT = "sales:discount_override"
TYPE_PRICE = "sales:price_override"
APPROVAL_MINUTES = 10
ZERO = Decimal("0")
HUNDRED = Decimal("100")
CENT = Decimal("0.01")
UNIT = Decimal("0.0001")


# ---------------------------------------------------------------------------------- price


@dataclass(frozen=True)
class PricedLine:
    raw: InvoiceLineInput
    line: SalesInvoiceLine  # not in the database; ``discount_amount`` holds both discounts
    sku: str
    line_discount: Decimal
    bill_discount: Decimal

    @property
    def typed_price(self) -> Decimal:
        typed = self.line.entered_unit_price
        return self.line.unit_price if typed is None else typed


@dataclass(frozen=True)
class PricedCart:
    customer_id: uuid.UUID | None
    lines: list[PricedLine]
    subtotal: Decimal
    line_discount: Decimal
    bill_discount: Decimal
    total: Decimal  # four decimals: weighed goods

    @property
    def to_pay(self) -> Decimal:
        return self.total.quantize(CENT, rounding=ROUND_HALF_UP)

    @property
    def discount(self) -> Decimal:
        return self.line_discount + self.bill_discount


def spread(amount: Decimal, values: Sequence[Decimal]) -> list[Decimal]:
    """``amount`` in proportion to ``values``: adds up exactly, and no share is above its value."""
    total = sum(values, ZERO)
    if amount <= ZERO or total <= ZERO:
        return [ZERO for _ in values]
    shares = [(amount * v / total).quantize(UNIT, rounding=ROUND_DOWN) for v in values]
    rest = amount - sum(shares, ZERO)
    # At most one unit per line is left; the biggest lines take it.
    for i in sorted(range(len(values)), key=lambda i: values[i], reverse=True):
        part = min(rest, values[i] - shares[i])
        shares[i] += part
        rest -= part
    return shares


def _find_walk_in(db: Session) -> Recipient | None:
    return db.scalar(
        select(Recipient)
        .where(
            Recipient.name == WALK_IN_NAME,
            Recipient.recipient_type == RecipientType.CUSTOMER.value,
            Recipient.is_archived.is_(False),
        )
        .limit(1)
    )


def price_cart(
    db: Session, cart: CartIn, *, actor: User, branch_id: uuid.UUID, on_date: date
) -> PricedCart:
    """The bill as it would be booked now. Changes nothing."""
    if not has_permission(actor, TYPE_PRICE) and any(
        (ln.entry.price if ln.entry is not None else ln.unit_price) is not None
        for ln in cart.lines
    ):
        raise ForbiddenError(
            "You cannot change a price. Give a discount instead", code="price_change"
        )
    walk_in = _find_walk_in(db) if cart.customer_id is None else None
    customer_id = cart.customer_id or (walk_in.id if walk_in else None)
    built, subtotal, line_discount, net = build_invoice_lines(
        db, cart.lines, customer_id=customer_id, branch_id=branch_id, on_date=on_date
    )
    if cart.bill_discount_percent is not None:
        bill = (net * cart.bill_discount_percent / HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)
        bill = min(bill, net)  # 100% of 41.046 is not 41.05
    else:
        bill = cart.bill_discount_amount or ZERO
    if bill > net:
        raise ValidationDomainError("The discount is higher than the bill")
    lines = []
    for raw, line, share in zip(
        cart.lines, built, spread(bill, [ln.line_total for ln in built]), strict=True
    ):
        item = db.get(InventoryItem, line.item_id)
        assert item is not None
        own = line.discount_amount
        line.discount_amount = quantize_money(own + share)
        line.line_total = quantize_money(line.line_subtotal - line.discount_amount)
        lines.append(PricedLine(raw, line, item.sku, own, share))
    if not cart.allow_min_price_override:
        # Before a manager is asked; the posting checks it again.
        enforce_minimum(
            db,
            SalesInvoice(
                branch_id=branch_id, customer_id=customer_id, invoice_number="", lines=built,
                status=SalesInvoiceStatus.DRAFT.value,
            ),
            actor_id=actor.id,
            actor_role=actor.role,
        )
    return PricedCart(customer_id, lines, subtotal, line_discount, bill, quantize_money(net - bill))


# ------------------------------------------------------------------------------ approvals


def _pct(part: Decimal, whole: Decimal) -> str:
    return plain_number((part * HUNDRED / whole).quantize(CENT, rounding=ROUND_HALF_UP)) + "%"


def _above(part: Decimal, whole: Decimal, limit_pct: Decimal | None) -> bool:
    """More than the limit. Up to 0.01 above it is only rounding."""
    return limit_pct is not None and part - whole * limit_pct / HUNDRED > CENT


def discount_problems(priced: PricedCart, holder: User) -> list[str]:
    """Discounts this person may not give alone."""
    if has_permission(holder, NO_LIMIT):
        return []
    role = holder.role
    out = [
        f"{money_text(ln.line_discount)} ({_pct(ln.line_discount, ln.line.line_subtotal)}) "
        f"on {ln.sku}, allowed is {plain_number(role.max_line_discount_pct)}%"
        for ln in priced.lines
        if role.max_line_discount_pct is not None
        and _above(ln.line_discount, ln.line.line_subtotal, role.max_line_discount_pct)
    ]
    limit = role.max_invoice_discount_pct
    if limit is not None and _above(priced.discount, priced.subtotal, limit):
        out.append(
            f"{money_text(priced.discount)} ({_pct(priced.discount, priced.subtotal)}) "
            f"on the whole bill, allowed is {plain_number(limit)}%"
        )
    most = role.max_discount_amount
    if most is not None and priced.discount > most:
        out.append(
            f"{money_text(priced.discount)} on the whole bill, allowed is {money_text(most)}"
        )
    return out


def _check_due(db: Session, priced: PricedCart, due: Decimal) -> None:
    if due <= ZERO:
        return
    if due > priced.to_pay:
        raise ConflictError(
            f"The bill is {money_text(priced.to_pay)}; {money_text(due)} cannot be due",
            code="total_changed",
        )
    customer = db.get(Recipient, priced.customer_id) if priced.customer_id else None
    if customer is None or customer.name == WALK_IN_NAME:
        raise ValidationDomainError(
            "Choose the customer who pays later. A walk-in customer pays at once",
            code="due_needs_customer",
        )


def _needs(priced: PricedCart, due: Decimal, actor: User) -> list[ApprovalNeedOut]:
    out = [
        ApprovalNeedOut(kind="discount", message=f"Discount {text}")
        for text in discount_problems(priced, actor)
    ]
    if due > ZERO and not has_permission(actor, APPROVE):
        out.append(ApprovalNeedOut(kind="due", message=f"{money_text(due)} is paid later"))
    return out


def _cart_hash(priced: PricedCart, cart: PriceRequest, *, branch_id: uuid.UUID) -> str:
    """What an approval covers: customer, goods, prices, every discount and the due amount.
    The customer as sent: the walk-in record may only be created by the sale itself."""
    return hash_request_payload(
        {
            "branch": str(branch_id),
            "location": str(cart.location_id),
            "customer": str(cart.customer_id),
            "due": str(quantize_money(cart.due_amount)),
            "lines": [
                [
                    str(ln.line.item_id), str(ln.line.quantity), ln.line.entered_unit_code,
                    str(quantize_money(ln.typed_price)),
                    str(quantize_money(ln.line_discount)), str(quantize_money(ln.bill_discount)),
                ]
                for ln in priced.lines
            ],
        }
    )


def price_preview(
    db: Session, payload: PriceRequest, *, actor: User, scope: BranchScope
) -> PricedCartOut:
    branch_id = scope.require_write_branch()
    session = require_own_session(db, actor.id, branch_id=branch_id)
    priced = price_cart(
        db, payload, actor=actor, branch_id=branch_id, on_date=session.business_date
    )
    _check_due(db, priced, payload.due_amount)
    return PricedCartOut(
        lines=[
            PricedLineOut(
                item_id=ln.line.item_id,
                sku=ln.sku,
                unit_price=ln.typed_price,
                subtotal=ln.line.line_subtotal,
                line_discount=ln.line_discount,
                bill_discount=ln.bill_discount,
                total=ln.line.line_total,
            )
            for ln in priced.lines
        ],
        subtotal=priced.subtotal,
        line_discount=priced.line_discount,
        bill_discount=priced.bill_discount,
        to_pay=priced.to_pay,
        needs_approval=_needs(priced, payload.due_amount, actor),
    )


def _assert_may_approve(
    db: Session, approver: User, priced: PricedCart, *, branch_id: uuid.UUID
) -> None:
    access = resolve_user_branch_access(db, approver)
    if not has_permission(approver, APPROVE) or not (
        access.can_view_all or any(b.id == branch_id for b in access.branches)
    ):
        raise ForbiddenError(
            f"{approver.full_name} cannot approve bills of this branch", code="approver_refused"
        )
    problems = discount_problems(priced, approver)
    if problems:
        raise ForbiddenError(
            f"{approver.full_name} cannot approve this discount either: {'; '.join(problems)}. "
            "Ask the owner",
            code="approver_refused",
        )


def approve_cart(
    db: Session,
    payload: ApprovalRequest,
    *,
    actor: User,
    scope: BranchScope,
    ip_address: str,
    user_agent: str | None,
) -> ApprovalOut:
    """The bill is priced again here, so the approver allows what will really be booked."""
    branch_id = scope.require_write_branch()
    approver = verify_approver(  # commits
        db,
        identifier=payload.username,
        password=payload.password.get_secret_value(),
        ip_address=ip_address,
        user_agent=user_agent,
    )
    if approver.id == actor.id:
        raise ForbiddenError("Another person must approve this", code="approver_refused")
    session = require_own_session(db, actor.id, branch_id=branch_id)
    priced = price_cart(
        db, payload, actor=actor, branch_id=branch_id, on_date=session.business_date
    )
    _check_due(db, priced, payload.due_amount)
    needs = _needs(priced, payload.due_amount, actor)
    if not needs:
        raise ConflictError("This bill needs no approval", code="no_approval_needed")
    _assert_may_approve(db, approver, priced, branch_id=branch_id)
    now = datetime.now(UTC)
    approval = PosApproval(
        branch_id=branch_id,
        requested_by=actor.id,
        approved_by=approver.id,
        cart_hash=_cart_hash(priced, payload, branch_id=branch_id),
        reasons=[need.model_dump() for need in needs],
        discount_amount=priced.discount,
        due_amount=payload.due_amount,
        created_at=now,
        expires_at=now + timedelta(minutes=APPROVAL_MINUTES),
    )
    db.add(approval)
    db.flush()
    record_audit(
        db,
        actor_id=approver.id,
        action="pos.approve",
        entity_type="pos_approval",
        entity_id=str(approval.id),
        details={
            "requested_by": actor.username,
            "reasons": [need.message for need in needs],
            "discount": str(priced.discount),
            "due": str(payload.due_amount),
            "total": str(priced.to_pay),
            "ip": ip_address,
        },
    )
    db.commit()
    return ApprovalOut(
        id=approval.id, approved_by_name=approver.full_name, expires_at=approval.expires_at
    )


def _take_approval(
    db: Session, payload: CheckoutRequest, *, actor: User, priced: PricedCart,
    branch_id: uuid.UUID,
) -> PosApproval:
    """The approval of exactly this bill, locked. The caller marks it as used."""
    approval = (
        db.scalar(
            select(PosApproval)
            .where(PosApproval.id == payload.approval_id, PosApproval.requested_by == actor.id)
            .with_for_update(of=PosApproval)
            .execution_options(populate_existing=True)
        )
        if payload.approval_id is not None
        else None
    )
    needs = "; ".join(need.message for need in _needs(priced, payload.due_amount, actor))
    if approval is None:
        raise ConflictError(f"A manager must approve this: {needs}", code="approval_required")
    if (
        approval.invoice_id is not None
        or approval.expires_at <= datetime.now(UTC)
        or approval.cart_hash != _cart_hash(priced, payload, branch_id=branch_id)
    ):
        raise ConflictError(
            f"The bill changed or the approval is too old. Ask again: {needs}",
            code="approval_required",
        )
    approver = approval.approver
    if not approver.is_active:
        raise ForbiddenError(f"{approver.full_name} can no longer approve this")
    _assert_may_approve(db, approver, priced, branch_id=branch_id)
    return approval


# ------------------------------------------------------------------------------- checkout


def _resolve_tenders(
    db: Session, payload: CheckoutRequest, *, branch_id: uuid.UUID, session: DrawerSession
) -> list[ResolvedMode]:
    resolved = [
        resolve_payment_mode(
            db, t.payment_mode_id, branch_id=branch_id, reference=t.reference, session=session
        )
        for t in payload.payments
    ]
    cash = [
        t.amount
        for t, r in zip(payload.payments, resolved, strict=True)
        if r.mode.kind == PaymentModeKind.CASH.value
    ]
    if len(cash) > 1:
        raise ValidationDomainError("Enter the cash as one amount")
    if payload.cash_tendered is not None and payload.cash_tendered < (cash[0] if cash else ZERO):
        raise ValidationDomainError(
            f"{money_text(payload.cash_tendered)} is less than the cash part of the bill "
            f"({money_text(cash[0])})"
        )
    return resolved


def checkout(
    db: Session,
    payload: CheckoutRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> CheckoutOut:
    key = require_key(idempotency_key)
    branch_id = scope.require_write_branch()
    guard = "pos_checkout"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "branch": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return CheckoutOut.model_validate(cached)

    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    session = require_own_session(db, actor.id, branch_id=branch_id)
    walk_in = walk_in_customer(db) if payload.customer_id is None else None
    priced = price_cart(
        db, payload, actor=actor, branch_id=branch_id, on_date=session.business_date
    )
    to_pay, due = priced.to_pay, payload.due_amount
    if to_pay <= ZERO:
        raise ValidationDomainError("The bill must be more than zero")
    _check_due(db, priced, due)
    paid = sum((t.amount for t in payload.payments), ZERO)
    if paid + due != to_pay:
        raise ConflictError(
            f"The bill is {money_text(to_pay)}, but {money_text(paid + due)} was entered. "
            "Check the payments",
            code="total_changed",
        )
    tenders = _resolve_tenders(db, payload, branch_id=branch_id, session=session)
    approval = (
        _take_approval(db, payload, actor=actor, priced=priced, branch_id=branch_id)
        if _needs(priced, due, actor)
        else None
    )

    customer_id = payload.customer_id or (walk_in.id if walk_in else None)
    assert customer_id is not None
    # Weighed goods give totals like 41.0410; the last payment settles the rest of a cent.
    amounts = [t.amount for t in payload.payments]
    if amounts:
        amounts[-1] += priced.total - to_pay
    created = create_sales_invoice(
        db,
        SalesInvoiceCreateRequest(
            customer_id=customer_id,
            location_id=payload.location_id,
            invoice_date=session.business_date,
            # A due bill takes the payment terms of the customer.
            due_date=None if due > ZERO else session.business_date,
            notes=payload.notes,
            post_immediately=True,
            allow_min_price_override=payload.allow_min_price_override,
            min_price_override_reason=payload.min_price_override_reason,
            lines=[_fixed(ln) for ln in priced.lines],
        ),
        actor_id=actor.id,
        actor_role=actor.role,
        scope=scope,
        also_lock=[a for r in tenders for a in (r.account_id, r.charge_account_id)],
        at_counter=True,
        paid_now=sum(amounts, ZERO),
        commit=False,
    )
    if created.total != priced.total:
        raise ConflictError("A price changed just now. Please try again", code="total_changed")
    invoice = db.get(SalesInvoice, created.id)
    assert invoice is not None
    invoice.bill_discount_total = priced.bill_discount
    for booked, ln in zip(invoice.lines, priced.lines, strict=True):
        booked.bill_discount_amount = ln.bill_discount
    db.flush()

    payments: list[CustomerPaymentOut] = [
        create_customer_payment(
            db,
            CustomerPaymentCreateRequest(
                customer_id=customer_id,
                payment_date=session.business_date,
                payment_mode_id=tender.payment_mode_id,
                reference_number=tender.reference,
                notes=f"Counter sale {created.invoice_number}",
                allocations=[
                    CustomerPaymentAllocationInput(invoice_id=created.id, amount_applied=amount)
                ],
            ),
            actor_id=actor.id,
            scope=scope,
            session=session,
            commit=False,
        )
        for tender, amount in zip(payload.payments, amounts, strict=True)
    ]
    if approval is not None:
        approval.invoice_id = created.id
    record_audit(
        db,
        actor_id=actor.id,
        action="pos.checkout",
        entity_type="sales_invoice",
        entity_id=str(created.id),
        details={
            "invoice_number": created.invoice_number,
            "drawer": session.number,
            "total": str(to_pay),
            "line_discount": str(priced.line_discount),
            "bill_discount": str(priced.bill_discount),
            "due": str(due),
            "typed_prices": [
                ln.sku for ln in priced.lines
                if (ln.raw.entry.price if ln.raw.entry is not None else ln.raw.unit_price)
                is not None
            ],
            "approval_id": str(approval.id) if approval is not None else None,
            "approved_by": approval.approver.username if approval is not None else None,
        },
    )
    db.flush()
    db.expire_all()
    cash = sum(
        (
            t.amount
            for t, r in zip(payload.payments, tenders, strict=True)
            if r.mode.kind == PaymentModeKind.CASH.value
        ),
        ZERO,
    )
    out = CheckoutOut(
        invoice=get_sales_invoice_detail(db, created.id),
        payments=payments,
        to_pay=to_pay,
        due_amount=due,
        cash_tendered=payload.cash_tendered,
        change_due=payload.cash_tendered - cash if payload.cash_tendered is not None else ZERO,
        approved_by_name=approval.approver.full_name if approval is not None else None,
        head=_receipt_head(db, actor=actor, session=session),
    )
    store_idempotency_result(
        db, scope=guard, key=key, request_hash=req_hash, status_code=201,
        response_body=out.model_dump(mode="json"), actor_id=actor.id,
    )
    db.commit()
    return out


def _receipt_head(db: Session, *, actor: User, session: DrawerSession) -> ReceiptHeadOut:
    branch = db.get(Branch, session.branch_id)
    counter = db.get(Counter, session.counter_id)
    assert branch is not None and counter is not None
    return ReceiptHeadOut(
        branch_name=branch.name,
        branch_name_bn=branch.name_bn,
        address=branch.address,
        phone=branch.phone,
        vat_bin=branch.vat_bin,
        counter_code=counter.code,
        cashier_name=actor.full_name,
        sold_at=datetime.now(UTC),
    )


def _fixed(priced: PricedLine) -> InvoiceLineInput:
    """The line with the price and the discounts that were calculated, approved and paid."""
    raw, price = priced.raw, priced.typed_price
    update: dict[str, object] = {
        "discount_percent": ZERO,
        "discount_amount": priced.line.discount_amount,
    }
    if raw.entry is not None:
        update["entry"] = raw.entry.model_copy(update={"unit_price": price})
    else:
        update["unit_price"] = price
    return raw.model_copy(update=update)
