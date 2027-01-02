"""Papers of bills and returns, and the count of their prints (phase 47).

Print number 1 is the original; every later one says COPY. Owner decision: a cashier prints papers
of today, ``sales:print`` (branch manager and above) those of any day. The server counts before the
browser prints, so an original can never come out twice. Nothing here changes a document.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import cast

from sqlalchemy import func, select, text
from sqlalchemy.orm import InstrumentedAttribute, Session, selectinload

from app.core.exceptions import ConflictError, ForbiddenError
from app.domain.branch_scope import BranchScope
from app.domain.enums import PaymentMethod, SalesInvoiceStatus, SalesReturnStatus
from app.domain.permissions import has_permission
from app.domain.pricing import WALK_IN_NAME
from app.models.auth import User
from app.models.branch import Branch
from app.models.cash import Counter, DrawerSession
from app.models.printing import DocumentPrint
from app.models.sales import (
    CustomerCreditUse,
    CustomerPayment,
    CustomerPaymentAllocation,
    CustomerRefund,
    SalesInvoice,
    SalesInvoiceLine,
    SalesReturn,
    SalesReturnLine,
)
from app.models.shipment import Recipient, RecipientAddress
from app.schemas.prints import (
    AnyPaper,
    PaperBillOut,
    PaperGoodsBackOut,
    PaperLineOut,
    PaperMoneyOut,
    PaperOut,
    PaperReturnLineOut,
    PaperReturnOut,
    PaperSize,
    PrintableOut,
    PrintKind,
    PrintLanguage,
    PrintOut,
)
from app.services.branch_guard import assert_record_in_scope
from app.services.cash_guard import open_session_of, shop_day
from app.services.pos_return_service import matches_bill
from app.services.pos_service import whole_cents
from app.services.settings_service import get_system_settings
from app.services.unit_service import price_out

PRINT_ANY = "sales:print"
ZERO = Decimal("0")
CENT = Decimal("0.01")
MAX_FOUND = 20
MAX_HISTORY = 20


# ------------------------------------------------------------------------------ who and what


def _days_allowed(db: Session, actor: User) -> set[date] | None:
    """Days whose papers this person may print; None = every day."""
    if has_permission(actor, PRINT_ANY):
        return None
    days = {shop_day(db)}
    session = open_session_of(db, actor.id)
    if session is not None:
        # Past the end of the shop day, until the drawer is closed.
        days.add(session.business_date)
    return days


def _assert_day(db: Session, actor: User, day: date) -> None:
    days = _days_allowed(db, actor)
    if days is not None and day not in days:
        raise ForbiddenError("This is from an earlier day. Ask a manager to print it")


def _load_bill(db: Session, invoice_id: uuid.UUID) -> SalesInvoice:
    inv = db.scalar(
        select(SalesInvoice)
        .options(
            selectinload(SalesInvoice.customer),
            selectinload(SalesInvoice.lines).selectinload(SalesInvoiceLine.item),
        )
        .where(SalesInvoice.id == invoice_id)
        .execution_options(populate_existing=True)
    )
    assert inv is not None
    return inv


def _load_return(db: Session, return_id: uuid.UUID) -> SalesReturn:
    ret = db.scalar(
        select(SalesReturn)
        .options(
            selectinload(SalesReturn.customer),
            selectinload(SalesReturn.sales_invoice),
            selectinload(SalesReturn.refunds).selectinload(CustomerRefund.payment_mode),
            selectinload(SalesReturn.lines).selectinload(SalesReturnLine.item),
            selectinload(SalesReturn.lines)
            .selectinload(SalesReturnLine.sales_invoice_line)
            .selectinload(SalesInvoiceLine.item),
        )
        .where(SalesReturn.id == return_id)
        .execution_options(populate_existing=True)
    )
    assert ret is not None
    return ret


def _open(
    db: Session, kind: PrintKind, document_id: uuid.UUID, *, actor: User, scope: BranchScope
) -> SalesInvoice | SalesReturn:
    """The document, when this person may print it."""
    model = SalesInvoice if kind is PrintKind.BILL else SalesReturn
    branch_id = db.scalar(select(model.branch_id).where(model.id == document_id))
    what = "bill" if kind is PrintKind.BILL else "return"
    assert_record_in_scope(scope, branch_id, for_write=False, message=f"This {what} was not found")
    doc: SalesInvoice | SalesReturn
    if kind is PrintKind.BILL:
        doc = _load_bill(db, document_id)
        if doc.status == SalesInvoiceStatus.DRAFT.value:
            raise ConflictError("This invoice is a draft. Post it before you print it")
        _assert_day(db, actor, doc.invoice_date)
    else:
        doc = _load_return(db, document_id)
        _assert_day(db, actor, doc.return_date)
    return doc


# ------------------------------------------------------------------------------ the paper


def _cents(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def _names(line: SalesInvoiceLine) -> tuple[str, str | None]:
    """As it was called on the day of the sale, and in Bangla. A line without words of its own is
    described as "SKU - name"; other words were typed in the office and have no Bangla form."""
    start = f"{line.item.sku} - "
    if line.description.startswith(start):
        return line.description[len(start):], line.item.name_bn
    return line.description, line.item.name_bn if line.description == line.item.name else None


def _bill_line(line: SalesInvoiceLine) -> PaperLineOut:
    offer = line.offer or {}
    own = line.discount_amount - line.bill_discount_amount - line.offer_discount_amount
    entry = price_out(line)
    name, name_bn = _names(line)
    return PaperLineOut(
        name=name,
        name_bn=name_bn,
        quantity=line.quantity,
        unit_of_measure=line.item.unit_of_measure,
        entry=entry,
        unit_price=entry.unit_price if entry is not None else line.unit_price,
        discount=own,
        offer_name=offer.get("name"),
        offer_name_bn=offer.get("name_bn"),
        offer_discount=line.offer_discount_amount,
        amount=line.line_subtotal - own - line.offer_discount_amount,
        serial_numbers=list(line.serial_numbers or []),
    )


def _bill_part(db: Session, inv: SalesInvoice) -> PaperBillOut:
    cancelled = inv.status == SalesInvoiceStatus.REVERSED.value
    paid = (
        []
        if cancelled
        else db.execute(
            select(CustomerPayment, CustomerPaymentAllocation.amount_applied)
            .join(
                CustomerPaymentAllocation,
                CustomerPaymentAllocation.payment_id == CustomerPayment.id,
            )
            .options(selectinload(CustomerPayment.payment_mode))
            .where(
                CustomerPaymentAllocation.invoice_id == inv.id,
                CustomerPayment.status == "posted",
            )
            .order_by(CustomerPayment.payment_date, CustomerPayment.payment_number)
        )
        .tuples()
        .all()
    )
    credit_used = (
        ZERO
        if cancelled
        else db.scalar(
            select(func.sum(CustomerCreditUse.amount)).where(
                CustomerCreditUse.invoice_id == inv.id, CustomerCreditUse.released_at.is_(None)
            )
        )
        or ZERO
    )
    returns = db.execute(
        select(SalesReturn.return_number, SalesReturn.return_date, SalesReturn.total_amount)
        .where(
            SalesReturn.sales_invoice_id == inv.id,
            SalesReturn.status == SalesReturnStatus.POSTED.value,
        )
        .order_by(SalesReturn.return_date, SalesReturn.return_number)
    ).all()
    open_amount = max(ZERO, inv.total - inv.amount_paid - inv.amount_credited)
    return PaperBillOut(
        number=inv.invoice_number,
        due_date=inv.due_date,
        lines=[_bill_line(line) for line in inv.lines],
        bill_discount=inv.bill_discount_total,
        offer_discount=inv.offer_discount_total,
        total=whole_cents(inv.total),
        credit_used=credit_used,
        payments=[
            PaperMoneyOut(
                name=p.payment_mode.name if p.payment_mode is not None else _method(p),
                name_bn=p.payment_mode.name_bn if p.payment_mode is not None else None,
                amount=amount,
                reference=p.reference_number,
                day=p.payment_date,
            )
            for p, amount in paid
        ],
        cash_tendered=None if cancelled else inv.cash_tendered,
        change=None if cancelled else inv.change_given,
        goods_back=[PaperGoodsBackOut(return_number=n, day=d, amount=a) for n, d, a in returns],
        taken_off=ZERO if cancelled else max(ZERO, inv.amount_credited - credit_used),
        due=ZERO if cancelled else whole_cents(open_amount),
    )


def _method(payment: CustomerPayment) -> str:
    return PaymentMethod(payment.payment_method).value.replace("_", " ").capitalize()


def _return_part(db: Session, ret: SalesReturn) -> PaperReturnOut:
    refunds = [r for r in ret.refunds if r.status == "posted"]
    for_exchange = (
        db.scalar(
            select(func.sum(CustomerCreditUse.amount)).where(
                CustomerCreditUse.sales_return_id == ret.id,
                CustomerCreditUse.invoice_id == ret.exchange_invoice_id,
            )
        )
        or ZERO
    )
    kept = ret.total_amount - ret.credit_applied_to_invoice - for_exchange
    return PaperReturnOut(
        number=ret.return_number,
        of_bill=ret.sales_invoice.invoice_number,
        lines=[
            PaperReturnLineOut(
                name=name,
                name_bn=name_bn,
                quantity=line.quantity,
                unit_of_measure=line.item.unit_of_measure,
                entry=price_out(line),
                amount=line.line_total,
            )
            for line in ret.lines
            for name, name_bn in [_names(line.sales_invoice_line)]
        ],
        total=whole_cents(ret.total_amount),
        taken_off=ret.credit_applied_to_invoice,
        refunds=[
            PaperMoneyOut(
                name=r.payment_mode.name,
                name_bn=r.payment_mode.name_bn,
                amount=r.amount,
                reference=r.reference_number,
                day=r.refund_date,
            )
            for r in refunds
        ],
        kept_credit=_cents(kept - sum((r.amount for r in refunds), ZERO)),
    )


def _counter_of(db: Session, doc: SalesInvoice | SalesReturn) -> str | None:
    session_id = doc.drawer_session_id
    if session_id is None:
        return None
    return db.scalar(
        select(Counter.code)
        .join(DrawerSession, DrawerSession.counter_id == Counter.id)
        .where(DrawerSession.id == session_id)
    )


def _address_of(db: Session, customer_id: uuid.UUID) -> str | None:
    found = db.scalar(
        select(RecipientAddress)
        .where(
            RecipientAddress.recipient_id == customer_id,
            RecipientAddress.is_archived.is_(False),
        )
        .order_by(RecipientAddress.is_default.desc(), RecipientAddress.created_at)
        .limit(1)
    )
    if found is None:
        return None
    return ", ".join(p for p in (found.address_line, found.city, found.postal_code) if p)


def _column(
    doc: SalesInvoice | SalesReturn,
) -> InstrumentedAttribute[uuid.UUID | None]:
    return (
        DocumentPrint.sales_invoice_id
        if isinstance(doc, SalesInvoice)
        else DocumentPrint.sales_return_id
    )


def _paper(
    db: Session, kind: PrintKind, doc: SalesInvoice | SalesReturn, *, now: datetime | None = None
) -> PaperOut:
    settings = get_system_settings(db)
    branch = db.get(Branch, doc.branch_id)
    assert branch is not None
    bill: PaperBillOut | None = None
    back: PaperReturnOut | None = None
    if isinstance(doc, SalesInvoice):
        bill = _bill_part(db, doc)
        number, day, maker = doc.invoice_number, doc.invoice_date, doc.posted_by or doc.created_by
        made_at = doc.posted_at or doc.created_at
        cancelled = doc.status == SalesInvoiceStatus.REVERSED.value
    else:
        back = _return_part(db, doc)
        if doc.exchange_invoice_id is not None:
            bill = _bill_part(db, _load_bill(db, doc.exchange_invoice_id))
        number, day, maker = doc.return_number, doc.return_date, doc.created_by
        made_at = doc.created_at
        cancelled = doc.status == SalesReturnStatus.REVERSED.value
    column = _column(doc)
    count = (
        db.scalar(select(func.max(DocumentPrint.number)).where(column == doc.id)) or 0
    )
    prints = db.execute(
        select(DocumentPrint, User.full_name)
        .outerjoin(User, User.id == DocumentPrint.printed_by)
        .where(column == doc.id)
        .order_by(DocumentPrint.number.desc())
        .limit(MAX_HISTORY)
    ).tuples()
    named = doc.customer.name != WALK_IN_NAME
    return PaperOut(
        kind=kind,
        id=doc.id,
        number=number,
        language=cast(PrintLanguage, settings.print_language),
        company_name=settings.company_name,
        company_name_bn=settings.company_name_bn,
        logo_id=branch.logo_id or settings.logo_id,
        branch_name=branch.name,
        branch_name_bn=branch.name_bn,
        address=branch.address,
        phone=branch.phone,
        vat_bin=branch.vat_bin,
        counter_code=_counter_of(db, doc),
        served_by=db.scalar(select(User.full_name).where(User.id == maker)) or "",
        made_at=made_at,
        day=day,
        customer_name=doc.customer.name if named else None,
        customer_phone=doc.customer.phone if named else None,
        customer_address=_address_of(db, doc.customer_id) if named else None,
        is_cancelled=cancelled,
        bill=bill,
        goods_back=back,
        print_count=count,
        is_copy=count > 1 if now is not None else count > 0,
        printed_at=now,
        prints=[
            PrintOut(
                number=p.number,
                paper=cast(AnyPaper, p.paper),
                printed_by=name,
                printed_at=p.printed_at,
            )
            for p, name in prints
        ],
    )


def get_paper(
    db: Session, kind: PrintKind, document_id: uuid.UUID, *, actor: User, scope: BranchScope
) -> PaperOut:
    return _paper(db, kind, _open(db, kind, document_id, actor=actor, scope=scope))


# ------------------------------------------------------------------------------ printing


def _count(
    db: Session, column: str, document_id: uuid.UUID, *, paper: PaperSize, actor: User,
    now: datetime,
) -> None:
    # Two prints at once: one of them is the copy. Only this function takes these locks.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 47))"),
        {"key": str(document_id)},
    )
    field = getattr(DocumentPrint, column)
    last = db.scalar(select(func.max(DocumentPrint.number)).where(field == document_id)) or 0
    db.add(
        DocumentPrint(
            **{column: document_id}, number=last + 1, paper=paper, printed_by=actor.id,
            printed_at=now,
        )
    )
    db.flush()


def print_paper(
    db: Session,
    kind: PrintKind,
    document_id: uuid.UUID,
    *,
    paper: PaperSize,
    actor: User,
    scope: BranchScope,
) -> PaperOut:
    """Count this print and return its paper. A lost answer leaves a counted print behind: the
    next one is a copy, never a second original."""
    doc = _open(db, kind, document_id, actor=actor, scope=scope)
    now = datetime.now(UTC)
    if isinstance(doc, SalesInvoice):
        _count(db, "sales_invoice_id", doc.id, paper=paper, actor=actor, now=now)
    else:
        _count(db, "sales_return_id", doc.id, paper=paper, actor=actor, now=now)
        if doc.exchange_invoice_id is not None:
            # The new bill is on the same paper.
            _count(
                db, "sales_invoice_id", doc.exchange_invoice_id, paper=paper, actor=actor, now=now
            )
    out = _paper(db, kind, doc, now=now)
    db.commit()
    return out


# ------------------------------------------------------------------------------ find one


def _counts(
    db: Session, bills: Iterable[uuid.UUID], returns: Iterable[uuid.UUID]
) -> dict[uuid.UUID, int]:
    out: dict[uuid.UUID, int] = {}
    for column, ids in (
        (DocumentPrint.sales_invoice_id, list(bills)),
        (DocumentPrint.sales_return_id, list(returns)),
    ):
        if ids:
            rows = db.execute(
                select(column, func.max(DocumentPrint.number))
                .where(column.in_(ids))
                .group_by(column)
            ).tuples()
            out.update({doc_id: number for doc_id, number in rows if doc_id is not None})
    return out


def find_printable(
    db: Session, search: str, *, actor: User, scope: BranchScope
) -> list[PrintableOut]:
    """By the end of the number, customer or phone; without a search the latest ones."""
    days = _days_allowed(db, actor)
    bills = scope.filter(
        select(SalesInvoice, Recipient.name)
        .join(Recipient, Recipient.id == SalesInvoice.customer_id)
        .where(SalesInvoice.status != SalesInvoiceStatus.DRAFT.value)
        .order_by(SalesInvoice.created_at.desc())
        .limit(MAX_FOUND),
        SalesInvoice.branch_id,
    )
    returns = scope.filter(
        select(SalesReturn, Recipient.name)
        .join(Recipient, Recipient.id == SalesReturn.customer_id)
        .order_by(SalesReturn.created_at.desc())
        .limit(MAX_FOUND),
        SalesReturn.branch_id,
    )
    if days is not None:
        bills = bills.where(SalesInvoice.invoice_date.in_(days))
        returns = returns.where(SalesReturn.return_date.in_(days))
    by_number = matches_bill(search, SalesInvoice.invoice_number)
    if by_number is not None:
        bills = bills.where(by_number)
    by_return = matches_bill(search, SalesReturn.return_number)
    if by_return is not None:
        returns = returns.where(by_return)
    found_bills = db.execute(bills).tuples().all()
    found_returns = db.execute(returns).tuples().all()
    counts = _counts(db, (i.id for i, _ in found_bills), (r.id for r, _ in found_returns))
    out = [
        PrintableOut(
            kind=PrintKind.BILL, id=inv.id, number=inv.invoice_number, day=inv.invoice_date,
            made_at=inv.posted_at or inv.created_at, customer_name=name,
            total=whole_cents(inv.total),
            is_cancelled=inv.status == SalesInvoiceStatus.REVERSED.value,
            print_count=counts.get(inv.id, 0),
        )
        for inv, name in found_bills
    ] + [
        PrintableOut(
            kind=PrintKind.RETURN, id=ret.id, number=ret.return_number, day=ret.return_date,
            made_at=ret.created_at, customer_name=name, total=whole_cents(ret.total_amount),
            is_cancelled=ret.status == SalesReturnStatus.REVERSED.value,
            print_count=counts.get(ret.id, 0),
        )
        for ret, name in found_returns
    ]
    out.sort(key=lambda p: p.made_at, reverse=True)
    return out[:MAX_FOUND]
