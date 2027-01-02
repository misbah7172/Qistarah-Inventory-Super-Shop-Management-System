"""Goods that come back at the counter, exchange, and cancelling a bill of today.

- Goods come back against a line of the bill, at the price that was paid for them. First they
  lower what the customer still owes for that bill; the rest is credit: paid back, kept for a
  later bill (named customers), or used at once for the new goods of an exchange.
- Every return needs somebody with ``pos:approve`` (owner decision): the person at the counter, or
  a second person with their own password. After ``return_days`` it takes ``sales:return_late``.
- Cancelling is for mistakes of the same shop day. It reverses the payments the way they came in,
  then the invoice. Later the goods come back with a return instead.

Everything of one action is one transaction. Lock order: session, payments, sales returns, invoice,
invoice number, balances, item costs, return number, accounts, journal and receipt numbers.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import SecretStr
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import ItemType, PaymentMethod, SalesInvoiceStatus
from app.domain.permissions import has_permission
from app.domain.pricing import WALK_IN_NAME
from app.models.accounting import JournalLine
from app.models.auth import User
from app.models.branch import Branch
from app.models.cash import DrawerSession
from app.models.catalogue import InventoryItem, Location
from app.models.pos import PosApproval
from app.models.sales import (
    CustomerPayment,
    CustomerPaymentAllocation,
    SalesInvoice,
    SalesInvoiceLine,
    SalesReturn,
    SalesReturnLine,
)
from app.models.shipment import Recipient
from app.schemas.pos import (
    ApprovalNeedOut,
    ApprovalOut,
    BillPaymentOut,
    CancelBillRequest,
    CancelledBillOut,
    CheckoutOut,
    CheckoutRequest,
    CounterBillDetailOut,
    CounterBillOut,
    CounterReturnOut,
    CounterReturnRequest,
    ReturnApprovalRequest,
    ReturnedLineOut,
    ReturnPricedOut,
    ReturnPriceRequest,
)
from app.schemas.sales import (
    CustomerPaymentReverseRequest,
    SalesInvoiceReverseRequest,
    SalesReturnCreateRequest,
    SalesReturnLineInput,
)
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    get_settings_for_account_resolution,
    lock_accounts,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_document_in_branch
from app.services.cash_guard import require_own_session, shop_day
from app.services.customer_credit_service import (
    give_refund,
    lock_credit_of_invoice,
    release_credit,
)
from app.services.drawer_service import require_key
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import lock_item_costs, lock_or_create_balance
from app.services.pos_service import (
    APPROVE,
    PricedCart,
    assert_approver,
    assert_may_approve,
    bill_needs,
    book_sale,
    cart_hash,
    check_due,
    other_person,
    price_cart,
    priced_out,
    resolve_tenders,
    save_approval,
    take_approval,
    whole_cents,
)
from app.services.pricing_service import money_text
from app.services.sales_return_service import (
    LATE,
    create_sales_return,
    credit_of_line,
    days_late,
    get_sales_return,
    lost_offer,
)
from app.services.sales_service import (
    _resolve_location_opt,
    get_sales_invoice_detail,
    reverse_customer_payment,
    reverse_sales_invoice,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.unit_service import hold_items, resolve_quantity, snapshot_of

CANCEL = "sales:cancel"
ZERO = Decimal("0")
MAX_FOUND = 15
LIVE = (
    SalesInvoiceStatus.POSTED.value,
    SalesInvoiceStatus.PARTIALLY_PAID.value,
    SalesInvoiceStatus.PAID.value,
)
_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


# ------------------------------------------------------------------------------ find a bill


def matches_bill(search: str, number: Any) -> ColumnElement[bool] | None:
    """Documents by the end of their number, or by the name or phone of the joined customer;
    None = no search."""
    term = search.replace("\x00", "").translate(_BANGLA_DIGITS).strip()
    if not term:
        return None
    matches = [
        number.iendswith(term, autoescape=True),
        Recipient.name.icontains(term, autoescape=True),
    ]
    if len(term) >= 5:
        matches.append(Recipient.phone.contains(term, autoescape=True))
    return or_(*matches)


def find_bills(db: Session, search: str, *, scope: BranchScope) -> list[CounterBillOut]:
    """Bills of the branch by the end of their number, customer or phone; without a search the
    latest ones."""
    branch_id = scope.require_write_branch()
    lines = (
        select(func.count())
        .where(SalesInvoiceLine.invoice_id == SalesInvoice.id)
        .correlate(SalesInvoice)
        .scalar_subquery()
    )
    stmt = (
        select(SalesInvoice, Recipient.name, lines)
        .join(Recipient, Recipient.id == SalesInvoice.customer_id)
        .where(SalesInvoice.branch_id == branch_id, SalesInvoice.status.in_(LIVE))
        .order_by(SalesInvoice.created_at.desc())
        .limit(MAX_FOUND)
    )
    found = matches_bill(search, SalesInvoice.invoice_number)
    if found is not None:
        stmt = stmt.where(found)
    return [
        CounterBillOut(
            id=inv.id,
            invoice_number=inv.invoice_number,
            invoice_date=inv.invoice_date,
            customer_name=name,
            total=inv.total,
            balance_due=max(ZERO, inv.total - inv.amount_paid - inv.amount_credited),
            line_count=count,
        )
        for inv, name, count in db.execute(stmt).tuples()
    ]


def _bill(
    db: Session, invoice_id: uuid.UUID, *, scope: BranchScope, lock: bool = False
) -> SalesInvoice:
    branch_id = scope.require_write_branch()
    stmt = (
        select(SalesInvoice)
        .options(selectinload(SalesInvoice.lines).selectinload(SalesInvoiceLine.item))
        .where(SalesInvoice.id == invoice_id)
        .execution_options(populate_existing=True)
    )
    db.flush()
    if lock:
        stmt = stmt.with_for_update(of=SalesInvoice)
    inv = db.scalar(stmt)
    if inv is None:
        raise NotFoundError("This bill was not found")
    assert_document_in_branch(
        scope, inv.branch_id, branch_id, not_found="This bill was not found",
        label=f"Bill {inv.invoice_number}",
    )
    return inv


def _payments_of(
    db: Session, invoice_id: uuid.UUID, *, lock: bool = False
) -> list[CustomerPayment]:
    ids = select(CustomerPaymentAllocation.payment_id).where(
        CustomerPaymentAllocation.invoice_id == invoice_id
    )
    stmt = (
        select(CustomerPayment)
        .options(
            selectinload(CustomerPayment.allocations),
            selectinload(CustomerPayment.payment_mode),
        )
        .where(CustomerPayment.id.in_(ids), CustomerPayment.status == "posted")
        .order_by(CustomerPayment.id)
        .execution_options(populate_existing=True)
    )
    if lock:
        db.flush()
        stmt = stmt.with_for_update(of=CustomerPayment)
    return list(db.scalars(stmt))


def _payment_out(payment: CustomerPayment) -> BillPaymentOut:
    name = (
        payment.payment_mode.name
        if payment.payment_mode is not None
        else PaymentMethod(payment.payment_method).value.replace("_", " ").capitalize()
    )
    return BillPaymentOut(
        name=name, amount=payment.total_amount, reference=payment.reference_number
    )


def _cancel_problem(
    db: Session, inv: SalesInvoice, payments: Sequence[CustomerPayment], day: date
) -> str | None:
    """Why this bill cannot be cancelled."""
    if inv.status not in LIVE:
        return "This bill is not open any more"
    if inv.invoice_date != day:
        return "Only a bill of today can be cancelled. Take the goods back instead"
    if any(line.quantity_returned > ZERO for line in inv.lines):
        return "Goods of this bill came back already. Take the other goods back as well"
    if inv.shipment_id is not None or inv.quotation_id is not None:
        return "This bill was made in the office. Cancel it under Sales Invoices"
    if db.scalar(select(SalesReturn.id).where(SalesReturn.exchange_invoice_id == inv.id).limit(1)):
        return "This bill belongs to an exchange. Take the goods back instead"
    if any(a.invoice_id != inv.id for p in payments for a in p.allocations):
        return "One payment covers this bill and others. The office must cancel it"
    return None


def get_bill(db: Session, invoice_id: uuid.UUID, *, scope: BranchScope) -> CounterBillDetailOut:
    inv = _bill(db, invoice_id, scope=scope)
    if inv.status not in LIVE:
        raise ConflictError(f"Bill {inv.invoice_number} is {inv.status}")
    payments = _payments_of(db, inv.id)
    day = shop_day(db)
    return CounterBillDetailOut(
        invoice=get_sales_invoice_detail(db, inv.id),
        payments=[_payment_out(p) for p in payments],
        days_since=max(0, (day - inv.invoice_date).days),
        is_late=days_late(db, inv, day) is not None,
        return_days=get_system_settings(db).return_days,
        cancel_problem=_cancel_problem(db, inv, payments, day),
    )


# --------------------------------------------------------------------- what a return is worth


@dataclass(frozen=True)
class Quote:
    invoice: SalesInvoice
    is_walk_in: bool
    amounts: list[Decimal]  # per line of the request, exact
    lost_offers: list[str | None]
    settles_due: Decimal
    cart: CheckoutRequest | None
    priced: PricedCart | None
    late: int | None  # days since the sale, when too many

    @property
    def goods(self) -> Decimal:
        return quantize_money(sum(self.amounts, ZERO))

    @property
    def credit(self) -> Decimal:
        return self.goods - self.settles_due

    @property
    def for_new_goods(self) -> Decimal:
        return min(self.credit, self.priced.total) if self.priced is not None else ZERO

    @property
    def rest(self) -> Decimal:
        """Exact: what the customer still pays for the new goods."""
        return self.priced.total - self.for_new_goods if self.priced is not None else ZERO

    @property
    def back(self) -> Decimal:
        """Exact: what the customer gets back."""
        return self.credit - self.for_new_goods


def _quote(
    db: Session,
    payload: ReturnPriceRequest,
    *,
    actor: User,
    scope: BranchScope,
    session: DrawerSession,
    lock: bool = False,
) -> Quote:
    inv = _bill(db, payload.invoice_id, scope=scope, lock=lock)
    if inv.status not in LIVE:
        raise ConflictError(f"Bill {inv.invoice_number} is {inv.status}")
    customer = db.get(Recipient, inv.customer_id)
    assert customer is not None
    by_id = {line.id: line for line in inv.lines}
    amounts: list[Decimal] = []
    lost_offers = []
    pending: list[SalesReturnLine] = []  # never saved: lines of one offer count together
    for wanted in payload.lines:
        line = by_id.get(wanted.sales_invoice_line_id)
        if line is None:
            raise NotFoundError(f"This product is not on bill {inv.invoice_number}")
        entered = resolve_quantity(
            db, line.item, quantity=wanted.quantity, entry=wanted.entry,
            sources=(snapshot_of(line),),
        )
        amount = credit_of_line(db, inv, line, entered, pending)
        amounts.append(amount)
        lost_offers.append(lost_offer(inv, line, entered.quantity, amount))
        pending.append(
            SalesReturnLine(
                sales_invoice_line_id=line.id, quantity=entered.quantity, line_total=amount,
                price_typed=False,
            )
        )
    cart = priced = None
    if payload.new_bill is not None:
        if customer.is_archived:
            raise ConflictError(f"{customer.name} is archived, so a new bill is not possible")
        cart = CheckoutRequest(
            **{**payload.new_bill.model_dump(), "customer_id": customer.id},
            due_amount=payload.due_amount,
        )
        priced = price_cart(
            db, cart, actor=actor, branch_id=inv.branch_id, on_date=session.business_date
        )
        check_due(db, priced, payload.due_amount)
    still_open = max(ZERO, inv.total - inv.amount_paid - inv.amount_credited)
    return Quote(
        invoice=inv,
        is_walk_in=customer.name == WALK_IN_NAME,
        amounts=amounts,
        lost_offers=lost_offers,
        settles_due=quantize_money(min(sum(amounts, ZERO), still_open)),
        cart=cart,
        priced=priced,
        late=days_late(db, inv, session.business_date),
    )


def _return_needs(quote: Quote, due: Decimal, actor: User) -> list[ApprovalNeedOut]:
    out = []
    if quote.late is not None and not has_permission(actor, LATE):
        out.append(
            ApprovalNeedOut(
                kind="late",
                message=f"The bill is {quote.late} days old; the owner must approve this",
            )
        )
    if not has_permission(actor, APPROVE):
        out.append(
            ApprovalNeedOut(
                kind="return", message=f"Goods for {money_text(quote.goods)} come back"
            )
        )
    if quote.priced is not None:
        out.extend(bill_needs(quote.priced, due, actor))
    return out


def _return_hash(quote: Quote, payload: ReturnPriceRequest) -> str:
    """What an approval covers: the goods, their condition and value, and the whole new bill."""
    return hash_request_payload(
        {
            "return_of": str(quote.invoice.id),
            "lines": [
                [
                    *line.model_dump(mode="json", exclude={"return_unit_price"}).items(),
                    str(quantize_money(amount)),
                ]
                for line, amount in zip(payload.lines, quote.amounts, strict=True)
            ],
            "settles_due": str(quote.settles_due),
            "new_bill": (
                cart_hash(quote.priced, quote.cart, branch_id=quote.invoice.branch_id)
                if quote.priced is not None and quote.cart is not None
                else None
            ),
        }
    )


def _assert_may_approve_return(db: Session, approver: User, quote: Quote) -> None:
    branch_id = quote.invoice.branch_id
    assert_approver(db, approver, branch_id=branch_id)
    if quote.late is not None and not has_permission(approver, LATE):
        raise ForbiddenError(
            f"The bill is {quote.late} days old. {approver.full_name} cannot approve that; ask "
            "the owner",
            code="approver_refused",
        )
    if quote.priced is not None:
        assert_may_approve(db, approver, quote.priced, branch_id=branch_id)


def price_return(
    db: Session, payload: ReturnPriceRequest, *, actor: User, scope: BranchScope
) -> ReturnPricedOut:
    session = require_own_session(db, actor.id, branch_id=scope.require_write_branch())
    quote = _quote(db, payload, actor=actor, scope=scope, session=session)
    return ReturnPricedOut(
        lines=[
            ReturnedLineOut(
                sales_invoice_line_id=line.sales_invoice_line_id, amount=amount, lost_offer=lost
            )
            for line, amount, lost in zip(
                payload.lines, quote.amounts, quote.lost_offers, strict=True
            )
        ],
        goods=quote.goods,
        settles_due=quote.settles_due,
        new_bill=(
            priced_out(quote.priced, payload.due_amount, actor)
            if quote.priced is not None
            else None
        ),
        to_pay=whole_cents(quote.rest),
        to_give_back=whole_cents(quote.back),
        may_keep_credit=not quote.is_walk_in,
        needs_approval=_return_needs(quote, payload.due_amount, actor),
    )


def approve_return(
    db: Session,
    payload: ReturnApprovalRequest,
    *,
    actor: User,
    scope: BranchScope,
    ip_address: str,
    user_agent: str | None,
) -> ApprovalOut:
    branch_id = scope.require_write_branch()
    approver = other_person(
        db, payload.username, payload.password, actor=actor, ip_address=ip_address,
        user_agent=user_agent,
    )
    session = require_own_session(db, actor.id, branch_id=branch_id)
    quote = _quote(db, payload, actor=actor, scope=scope, session=session)
    needs = _return_needs(quote, payload.due_amount, actor)
    if not needs:
        raise ConflictError("This needs no approval", code="no_approval_needed")
    _assert_may_approve_return(db, approver, quote)
    return save_approval(
        db,
        actor=actor,
        approver=approver,
        branch_id=branch_id,
        cart_hash=_return_hash(quote, payload),
        needs=needs,
        discount=quote.priced.discount if quote.priced is not None else ZERO,
        due=payload.due_amount,
        details={
            "return_of": quote.invoice.invoice_number,
            "goods": str(quote.goods),
            "ip": ip_address,
        },
    )


# ------------------------------------------------------------------------------- the return


def _accounts(
    db: Session, item_ids: Iterable[uuid.UUID], location_ids: Iterable[uuid.UUID]
) -> set[uuid.UUID | None]:
    """Every account a document about these goods can post to."""
    found: set[uuid.UUID | None] = set(get_settings_for_account_resolution(db).values())
    for row in db.execute(
        select(
            InventoryItem.inventory_account_id,
            InventoryItem.cogs_account_id,
            InventoryItem.sales_account_id,
        ).where(InventoryItem.id.in_(set(item_ids)))
    ):
        found.update(row)
    found.update(
        db.scalars(
            select(Location.inventory_account_id).where(Location.id.in_(set(location_ids)))
        )
    )
    return found


def _lock_goods(db: Session, goods: Iterable[tuple[uuid.UUID, uuid.UUID]]) -> None:
    """Balances of (item, location), then the item costs, in the order of every document."""
    pairs = set(goods)
    stocked = set(
        db.scalars(
            select(InventoryItem.id).where(
                InventoryItem.id.in_({item for item, _ in pairs}),
                InventoryItem.item_type != ItemType.SERVICE.value,
            )
        )
    )
    for item_id, location_id in sorted(pairs, key=lambda p: (str(p[0]), str(p[1]))):
        if item_id in stocked:
            lock_or_create_balance(db, item_id=item_id, location_id=location_id)
    lock_item_costs(db, stocked)


def take_back(
    db: Session,
    payload: CounterReturnRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> CounterReturnOut:
    """Book the return, the new bill of an exchange, and the money, together or not at all."""
    key = require_key(idempotency_key)
    branch_id = scope.require_write_branch()
    guard = "pos_return"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "branch": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return CounterReturnOut.model_validate(cached)

    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    session = require_own_session(db, actor.id, branch_id=branch_id)
    day = session.business_date
    quote = _quote(db, payload, actor=actor, scope=scope, session=session, lock=True)
    inv = quote.invoice
    if quote.cart is not None:
        quote.cart.payments = payload.payments
        quote.cart.cash_tendered = payload.cash_tendered
        quote.cart.notes = f"Exchange for goods of {inv.invoice_number}"
    elif payload.payments or payload.cash_tendered is not None:
        raise ValidationDomainError("The customer only gets money back here")
    back = whole_cents(quote.back)
    given = sum((r.amount for r in payload.refunds), ZERO)
    if given + payload.keep_credit != back:
        raise ConflictError(
            f"The customer gets {money_text(back)} back, but "
            f"{money_text(given + payload.keep_credit)} was entered",
            code="total_changed",
        )
    if payload.keep_credit > ZERO and quote.is_walk_in:
        raise ValidationDomainError("Credit is only kept for a customer with a name")
    refunds = resolve_tenders(db, payload.refunds, branch_id=branch_id, session=session)
    tenders = resolve_tenders(db, payload.payments, branch_id=branch_id, session=session)

    needs = _return_needs(quote, payload.due_amount, actor)
    approval: PosApproval | None = None
    if needs:
        approval = take_approval(
            db, payload.approval_id, actor=actor, needs=needs,
            cart_hash=_return_hash(quote, payload),
        )
        _assert_may_approve_return(db, approval.approver, quote)

    by_id = {line.id: line for line in inv.lines}
    goods = {(by_id[w.sales_invoice_line_id].item_id, inv.location_id) for w in payload.lines}
    if quote.priced is not None and quote.cart is not None:
        sale_location = _resolve_location_opt(db, scope, quote.cart.location_id).id
        quote.cart.location_id = sale_location
        goods |= {(ln.line.item_id, sale_location) for ln in quote.priced.lines}
        hold_items(db, (item for item, _ in goods))
        # Locks the number, as every sale does before its goods; takes none.
        next_sequence_codes(db, prefix=get_system_settings(db).invoice_prefix, count=0)
    _lock_goods(db, goods)
    accounts = [
        *_accounts(db, (i for i, _ in goods), (loc for _, loc in goods)),
        *(a for r in (*refunds, *tenders) for a in (r.account_id, r.charge_account_id)),
    ]

    made = create_sales_return(
        db,
        SalesReturnCreateRequest(
            customer_id=inv.customer_id,
            sales_invoice_id=inv.id,
            return_date=day,
            reason=payload.reason,
            lines=[SalesReturnLineInput(**line.model_dump()) for line in payload.lines],
        ),
        actor_id=actor.id,
        scope=scope,
        late_allowed=True,
        also_lock=accounts,
        commit=False,
    )
    if (made.total_amount, made.credit_applied_to_invoice) != (quote.goods, quote.settles_due):
        raise ConflictError("The bill changed just now. Please try again", code="total_changed")
    ret = db.get(SalesReturn, made.id)
    assert ret is not None
    ret.drawer_session_id = session.id

    sale: CheckoutOut | None = None
    if quote.priced is not None and quote.cart is not None:
        used = quote.for_new_goods
        sale = book_sale(
            db, quote.cart, actor=actor, scope=scope, session=session, priced=quote.priced,
            customer_id=inv.customer_id, credit=[(ret, used)] if used > ZERO else [],
            approval=None,  # it belongs to the return
            approved_by=approval.approver if approval is not None else None,
        )
        ret.exchange_invoice_id = sale.invoice.id
        db.flush()

    # The last part takes the rest of a cent, as payments do.
    amounts = [r.amount for r in payload.refunds]
    if amounts and payload.keep_credit == ZERO:
        amounts[-1] += quote.back - back
    for part, mode, amount in zip(payload.refunds, refunds, amounts, strict=True):
        give_refund(
            db, ret, mode, amount, reference=part.reference, day=day, actor_id=actor.id
        )
    if approval is not None:
        approval.sales_return_id = ret.id
    record_audit(
        db,
        actor_id=actor.id,
        action="pos.return",
        entity_type="sales_return",
        entity_id=str(ret.id),
        details={
            "return_number": ret.return_number,
            "return_of": inv.invoice_number,
            "drawer": session.number,
            "goods": str(quote.goods),
            "settles_due": str(quote.settles_due),
            "given_back": str(given),
            "kept_credit": str(payload.keep_credit),
            "new_bill": sale.invoice.invoice_number if sale is not None else None,
            "days_late": quote.late,
            "approved_by": approval.approver.username if approval is not None else None,
        },
    )
    db.flush()
    approver_name = approval.approver.full_name if approval is not None else None
    db.expire_all()
    final = get_sales_return(db, made.id)
    out = CounterReturnOut(
        sales_return=final,
        refunds=final.refunds,
        given_back=given,
        kept_credit=payload.keep_credit,
        sale=sale,
        approved_by_name=approver_name,
    )
    store_idempotency_result(
        db, scope=guard, key=key, request_hash=req_hash, status_code=201,
        response_body=out.model_dump(mode="json"), actor_id=actor.id,
    )
    db.commit()
    return out


# ------------------------------------------------------------------------------- cancelling


def _cancel_hash(inv: SalesInvoice, payments: Sequence[CustomerPayment]) -> str:
    return hash_request_payload(
        {
            "cancel": str(inv.id),
            "paid": str(quantize_money(inv.amount_paid)),
            "payments": [str(p.id) for p in payments],
        }
    )


def _cancel_needs(inv: SalesInvoice, actor: User) -> list[ApprovalNeedOut]:
    if has_permission(actor, CANCEL):
        return []
    return [
        ApprovalNeedOut(
            kind="cancel",
            message=f"Bill {inv.invoice_number} over {money_text(inv.total)} is cancelled",
        )
    ]


def _assert_may_cancel(db: Session, approver: User, branch_id: uuid.UUID) -> None:
    assert_approver(db, approver, branch_id=branch_id)
    if not has_permission(approver, CANCEL):
        raise ForbiddenError(
            f"{approver.full_name} cannot cancel bills", code="approver_refused"
        )


def approve_cancel(
    db: Session,
    invoice_id: uuid.UUID,
    username: str,
    password: SecretStr,
    *,
    actor: User,
    scope: BranchScope,
    ip_address: str,
    user_agent: str | None,
) -> ApprovalOut:
    approver = other_person(
        db, username, password, actor=actor, ip_address=ip_address, user_agent=user_agent
    )
    inv = _bill(db, invoice_id, scope=scope)
    payments = _payments_of(db, inv.id)
    problem = _cancel_problem(db, inv, payments, shop_day(db))
    if problem is not None:
        raise ConflictError(problem, code="cannot_cancel")
    needs = _cancel_needs(inv, actor)
    if not needs:
        raise ConflictError("This needs no approval", code="no_approval_needed")
    _assert_may_cancel(db, approver, inv.branch_id)
    return save_approval(
        db,
        actor=actor,
        approver=approver,
        branch_id=inv.branch_id,
        cart_hash=_cancel_hash(inv, payments),
        needs=needs,
        details={
            "cancel": inv.invoice_number, "total": str(inv.total), "ip": ip_address,
        },
    )


def cancel_bill(
    db: Session,
    invoice_id: uuid.UUID,
    payload: CancelBillRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> CancelledBillOut:
    """Undo a bill of today: payments back the way they came, credit free again, goods back."""
    key = require_key(idempotency_key)
    scope.require_write_branch()
    guard = "pos_cancel"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "bill": str(invoice_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return CancelledBillOut.model_validate(cached)

    bootstrap_accounting_defaults(db)
    day = shop_day(db)
    _bill(db, invoice_id, scope=scope)  # 404 before anything is locked
    payments = _payments_of(db, invoice_id, lock=True)
    uses = lock_credit_of_invoice(db, invoice_id)
    inv = _bill(db, invoice_id, scope=scope, lock=True)
    if {p.id for p in _payments_of(db, invoice_id)} != {p.id for p in payments} or len(
        lock_credit_of_invoice(db, invoice_id)
    ) != len(uses):
        raise ConflictError("The bill changed just now. Please try again", code="total_changed")
    problem = _cancel_problem(db, inv, payments, day)
    if problem is not None:
        raise ConflictError(problem, code="cannot_cancel")

    needs = _cancel_needs(inv, actor)
    approval: PosApproval | None = None
    if needs:
        approval = take_approval(
            db, payload.approval_id, actor=actor, needs=needs,
            cart_hash=_cancel_hash(inv, payments),
        )
        _assert_may_cancel(db, approval.approver, inv.branch_id)

    number, total = inv.invoice_number, inv.total
    _lock_goods(db, {(line.item_id, inv.location_id) for line in inv.lines})
    journals = [inv.journal_entry_id, *(p.journal_entry_id for p in payments)]
    lock_accounts(
        db,
        [
            *_accounts(db, (line.item_id for line in inv.lines), [inv.location_id]),
            *db.scalars(
                select(JournalLine.account_id).where(JournalLine.journal_entry_id.in_(journals))
            ),
            # Cash of a drawer that was closed since comes out of the safe.
            db.scalar(select(Branch.safe_account_id).where(Branch.id == inv.branch_id)),
        ],
    )
    given_back = [_payment_out(p) for p in payments]
    for payment in payments:
        reverse_customer_payment(
            db,
            payment.id,
            CustomerPaymentReverseRequest(reversal_date=day, reason=payload.reason),
            actor_id=actor.id,
            scope=scope,
            commit=False,
        )
    inv = _bill(db, invoice_id, scope=scope)
    credit_back = release_credit(db, uses, inv, actor_id=actor.id)
    reverse_sales_invoice(
        db,
        invoice_id,
        SalesInvoiceReverseRequest(reversal_date=day, reason=payload.reason),
        actor_id=actor.id,
        scope=scope,
        commit=False,
    )
    if approval is not None:
        approval.cancelled_invoice_id = invoice_id
    record_audit(
        db,
        actor_id=actor.id,
        action="pos.cancel",
        entity_type="sales_invoice",
        entity_id=str(invoice_id),
        details={
            "invoice_number": number,
            "total": str(total),
            "given_back": [[p.name, str(p.amount)] for p in given_back],
            "credit_back": str(credit_back),
            "reason": payload.reason,
            "approved_by": approval.approver.username if approval is not None else None,
        },
    )
    out = CancelledBillOut(
        invoice_number=number,
        total=total,
        given_back=given_back,
        credit_back=credit_back,
        approved_by_name=approval.approver.full_name if approval is not None else None,
    )
    store_idempotency_result(
        db, scope=guard, key=key, request_hash=req_hash, status_code=200,
        response_body=out.model_dump(mode="json"), actor_id=actor.id,
    )
    db.commit()
    return out
