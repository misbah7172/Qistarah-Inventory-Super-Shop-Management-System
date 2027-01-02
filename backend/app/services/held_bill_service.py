"""Bills on hold at the counter, and finding or adding the customer there.

A held bill is a note, not a document: no stock is reserved and no price is kept. Every waiting
bill is visible in the whole branch, so another counter can finish it; taking it back closes it in
the same step, so two people never sell the same bill.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import RecipientType
from app.domain.pricing import WALK_IN_NAME
from app.models.auth import User
from app.models.catalogue import InventoryItem
from app.models.pos import PosHeldBill
from app.models.shipment import Recipient
from app.schemas.pos import (
    CounterCustomerIn,
    CounterCustomerOut,
    HeldBillOut,
    HeldCart,
    HoldRequest,
    RecalledBillOut,
)
from app.schemas.shipment import RecipientCreateRequest
from app.services.audit_service import record_audit
from app.services.cash_guard import shop_day
from app.services.catalogue_service import list_items_with_stock
from app.services.drawer_service import require_key
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.recipient_service import create_recipient

HELD, RECALLED, DISCARDED = "held", "recalled", "discarded"
MAX_WAITING = 50
MAX_FOUND = 8
GONE = "Somebody has already taken or removed this bill"
_BANGLA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


# --------------------------------------------------------------------------------- customers


def _digits(phone: str) -> str:
    """Digits of a phone number, without the country code: +880 1711-223344 -> 1711223344."""
    digits = "".join(ch for ch in phone.translate(_BANGLA_DIGITS) if ch in "0123456789")
    return digits.removeprefix("880").removeprefix("0")


# The same in the database.
_PHONE = func.regexp_replace(
    func.regexp_replace(
        func.translate(Recipient.phone, "০১২৩৪৫৬৭৮৯", "0123456789"), "[^0-9]", "", "g"
    ),
    "^(880)?0?",
    "",
)
_CUSTOMERS = select(Recipient).where(
    Recipient.recipient_type == RecipientType.CUSTOMER.value,
    Recipient.is_archived.is_(False),
    Recipient.name != WALK_IN_NAME,
)


def find_customers(db: Session, search: str) -> list[CounterCustomerOut]:
    term = search.replace("\x00", "").strip()
    if len(term) < 2:
        return []
    matches = [
        Recipient.name.icontains(term, autoescape=True),
        Recipient.company_name.icontains(term, autoescape=True),
    ]
    digits = _digits(term)
    is_phone = len(digits) >= 3 and not any(ch.isalpha() for ch in term)
    if is_phone:
        matches.append(_PHONE.contains(digits))
    stmt = _CUSTOMERS.where(or_(*matches)).order_by(Recipient.name, Recipient.id)
    return [CounterCustomerOut.model_validate(r) for r in db.scalars(stmt.limit(MAX_FOUND))]


def add_customer(db: Session, payload: CounterCustomerIn, *, actor: User) -> CounterCustomerOut:
    digits = _digits(payload.phone)
    if len(digits) < 6:
        raise ValidationDomainError("Enter the whole phone number")
    if payload.name.casefold() == WALK_IN_NAME.casefold():
        raise ValidationDomainError("This name is used for sales without a customer")
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_counter_customer'))"))
    known = db.scalar(_CUSTOMERS.where(_PHONE == digits).limit(1))
    if known is not None:
        raise ConflictError(f"{known.name} already has this phone number", code="phone_known")
    made = create_recipient(
        db,
        RecipientCreateRequest(
            recipient_type=RecipientType.CUSTOMER, name=payload.name, phone=payload.phone
        ),
        actor_id=actor.id,
        actor_role=actor.role,
    )
    return CounterCustomerOut.model_validate(made)


# ------------------------------------------------------------------------------ bills on hold


def _bills_out(db: Session, bills: list[PosHeldBill]) -> list[HeldBillOut]:
    first = {
        bill.id: [uuid.UUID(line["item_id"]) for line in bill.cart["lines"][:3]] for bill in bills
    }
    names = dict(
        db.execute(
            select(InventoryItem.id, InventoryItem.name).where(
                InventoryItem.id.in_({i for ids in first.values() for i in ids})
            )
        )
        .tuples()
        .all()
    )
    return [
        HeldBillOut(
            id=bill.id,
            number=bill.number,
            business_date=bill.business_date,
            label=bill.label,
            customer_name=bill.customer.name if bill.customer is not None else None,
            held_by_name=bill.holder.full_name,
            held_at=bill.held_at,
            line_count=len(bill.cart["lines"]),
            goods=[names[i] for i in first[bill.id] if i in names],
        )
        for bill in bills
    ]


def list_held(db: Session, *, scope: BranchScope) -> list[HeldBillOut]:
    stmt = (
        scope.filter(select(PosHeldBill), PosHeldBill.branch_id)
        .where(PosHeldBill.status == HELD)
        .options(joinedload(PosHeldBill.customer), joinedload(PosHeldBill.holder))
        .order_by(PosHeldBill.held_at.desc(), PosHeldBill.id)
        .limit(200)
    )
    return _bills_out(db, list(db.scalars(stmt)))


def hold_bill(
    db: Session,
    payload: HoldRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> HeldBillOut:
    key = require_key(idempotency_key)
    branch_id = scope.require_write_branch()
    guard = "pos_hold"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "branch": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return HeldBillOut.model_validate(cached)

    wanted = {line.item_id for line in payload.lines}
    known = db.scalar(
        select(func.count()).select_from(InventoryItem).where(InventoryItem.id.in_(wanted))
    )
    if known != len(wanted):
        raise ValidationDomainError("A product on this bill does not exist any more")
    if payload.customer_id is not None:
        customer = db.get(Recipient, payload.customer_id)
        if customer is None or customer.recipient_type != RecipientType.CUSTOMER.value:
            raise NotFoundError("Customer not found")

    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"pos_hold:{branch_id}"}
    )
    waiting = db.scalar(
        select(func.count())
        .select_from(PosHeldBill)
        .where(PosHeldBill.branch_id == branch_id, PosHeldBill.status == HELD)
    )
    if (waiting or 0) >= MAX_WAITING:
        raise ConflictError(
            f"{MAX_WAITING} bills are already on hold. Finish or remove some of them first"
        )
    day = shop_day(db)
    last = db.scalar(
        select(func.max(PosHeldBill.number)).where(
            PosHeldBill.branch_id == branch_id, PosHeldBill.business_date == day
        )
    )
    cart = HeldCart.model_validate(payload.model_dump(exclude={"customer_id", "label"}))
    bill = PosHeldBill(
        branch_id=branch_id,
        business_date=day,
        number=(last or 0) + 1,
        label=payload.label or None,
        customer_id=payload.customer_id,
        cart=cart.model_dump(mode="json"),
        status=HELD,
        held_by=actor.id,
    )
    db.add(bill)
    db.flush()
    record_audit(
        db, actor_id=actor.id, action="pos.hold", entity_type="pos_held_bill",
        entity_id=str(bill.id), details={"number": bill.number, "lines": len(payload.lines)},
    )
    out = _bills_out(db, [bill])[0]
    store_idempotency_result(
        db, scope=guard, key=key, request_hash=req_hash, status_code=201,
        response_body=out.model_dump(mode="json"), actor_id=actor.id,
    )
    db.commit()
    return out


def _close(
    db: Session, bill_id: uuid.UUID, status: str, *, actor: User, scope: BranchScope
) -> PosHeldBill:
    """Held -> ``status``, for exactly one of several people."""
    bill = db.get(PosHeldBill, bill_id)
    # Selling needs the branch of the bill, so seeing it from "All branches" is not enough.
    if bill is None or bill.branch_id != scope.require_write_branch():
        raise NotFoundError("This bill was not found")
    closed = db.execute(
        update(PosHeldBill)
        .where(PosHeldBill.id == bill_id, PosHeldBill.status == HELD)
        .values(status=status, closed_by=actor.id, closed_at=datetime.now(UTC))
        .returning(PosHeldBill.id)
    ).scalar()
    if closed is None:
        raise ConflictError(GONE, code="bill_taken")
    db.refresh(bill)
    record_audit(
        db, actor_id=actor.id, action=f"pos.hold_{status}", entity_type="pos_held_bill",
        entity_id=str(bill.id),
        details={
            "number": bill.number,
            "day": bill.business_date.isoformat(),
            "held_by": str(bill.held_by),
            # What was on it: a discarded bill leaves no other trace.
            **({"cart": bill.cart} if status == DISCARDED else {}),
        },
    )
    return bill


def recall_bill(
    db: Session,
    bill_id: uuid.UUID,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> RecalledBillOut:
    """With the same key the same person gets the bill again, so a lost answer loses nothing."""
    key = require_key(idempotency_key)
    guard = "pos_recall"
    req_hash = hash_request_payload({"actor": str(actor.id), "bill": str(bill_id)})
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is None:
        _close(db, bill_id, RECALLED, actor=actor, scope=scope)
        store_idempotency_result(
            db, scope=guard, key=key, request_hash=req_hash, status_code=200,
            response_body={"bill": str(bill_id)}, actor_id=actor.id,
        )
        db.commit()
    bill = db.get(PosHeldBill, bill_id)
    assert bill is not None
    cart = HeldCart.model_validate(bill.cart)
    ids = {line.item_id for line in cart.lines}
    items, _total = list_items_with_stock(
        db, item_ids=ids, include_archived=True, page_size=len(ids), scope=scope
    )
    customer = bill.customer
    return RecalledBillOut(
        id=bill.id,
        number=bill.number,
        customer=(
            CounterCustomerOut.model_validate(customer)
            if customer is not None and not customer.is_archived
            else None
        ),
        cart=cart,
        items=items,
    )


def discard_bill(db: Session, bill_id: uuid.UUID, *, actor: User, scope: BranchScope) -> None:
    _close(db, bill_id, DISCARDED, actor=actor, scope=scope)
    db.commit()
