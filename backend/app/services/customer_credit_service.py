"""Credit of customers: what a sales return left over after it settled its own invoice.

The credit is money the shop owes (a negative receivable). It ends in one of two ways:

- ``give_refund``: the customer gets money. Dr receivables / Cr cash drawer, bKash, bank...
- ``use_credit``: it pays (a part of) a later bill of the same customer in the same branch. No
  journal, because both sides are receivables of this customer.

Both lock the return row first, so the same credit never goes out twice.
"""

import uuid
from collections.abc import Collection
from datetime import UTC, date, datetime
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.domain.branch_scope import BranchScope
from app.domain.enums import JournalSourceType, JournalStatus, SalesInvoiceStatus, SalesReturnStatus
from app.models.accounting import JournalEntry, JournalLine
from app.models.auth import User
from app.models.cash import DrawerSession
from app.models.sales import CustomerCreditUse, CustomerRefund, SalesInvoice, SalesReturn
from app.schemas.accounting import JournalLineInput
from app.schemas.sales import CustomerRefundRequest, SalesReturnOut
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    lock_accounts,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_record_in_scope
from app.services.cash_guard import cash_date, open_session_of, reversal_date
from app.services.drawer_service import require_key
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.payment_mode_service import ResolvedMode, resolve_payment_mode
from app.services.pricing_service import money_text
from app.services.sales_return_service import get_sales_return
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings

ZERO = Decimal("0")
POSTED = SalesReturnStatus.POSTED.value


def _lock_returns(db: Session, ids: Collection[uuid.UUID]) -> list[SalesReturn]:
    db.flush()
    return list(
        db.scalars(
            select(SalesReturn)
            .where(SalesReturn.id.in_(ids))
            .order_by(SalesReturn.id)
            .with_for_update(of=SalesReturn)
            .execution_options(populate_existing=True)
        )
    )


def available_credit(db: Session, customer_id: uuid.UUID, *, branch_id: uuid.UUID) -> Decimal:
    """What the customer can use in this branch, in whole paisa."""
    left = db.scalar(
        select(func.sum(SalesReturn.credit_left)).where(
            SalesReturn.customer_id == customer_id,
            SalesReturn.branch_id == branch_id,
            SalesReturn.status == POSTED,
        )
    )
    return Decimal(left or 0).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def hold_credit(
    db: Session, customer_id: uuid.UUID, amount: Decimal, *, branch_id: uuid.UUID
) -> list[tuple[SalesReturn, Decimal]]:
    """Lock credit of the customer for ``amount``, the oldest first. Before all other rows."""
    if amount <= ZERO:
        return []
    ids = db.scalars(
        select(SalesReturn.id).where(
            SalesReturn.customer_id == customer_id,
            SalesReturn.branch_id == branch_id,
            SalesReturn.status == POSTED,
            SalesReturn.credit_left > 0,
        )
    ).all()
    parts: list[tuple[SalesReturn, Decimal]] = []
    missing = amount
    for ret in sorted(_lock_returns(db, ids), key=lambda r: (r.return_date, r.created_at)):
        part = min(missing, ret.credit_left) if ret.status == POSTED else ZERO
        if part > ZERO:
            parts.append((ret, part))
            missing -= part
    if missing > ZERO:
        raise ConflictError(
            f"The customer has only {money_text(amount - missing)} credit in this branch",
            code="credit_changed",
        )
    return parts


def use_credit(
    db: Session,
    parts: Collection[tuple[SalesReturn, Decimal]],
    invoice: SalesInvoice,
    *,
    actor_id: uuid.UUID,
) -> None:
    """Pay a just posted invoice with held credit."""
    for ret, amount in parts:
        if (
            ret.customer_id != invoice.customer_id
            or ret.branch_id != invoice.branch_id
            or amount > ret.credit_left
        ):
            raise ConflictError("This credit cannot pay this bill", code="credit_changed")
        ret.credit_used = quantize_money(ret.credit_used + amount)
        db.add(
            CustomerCreditUse(
                sales_return_id=ret.id, invoice_id=invoice.id, amount=amount, created_by=actor_id
            )
        )
        invoice.amount_credited = quantize_money(invoice.amount_credited + amount)
    settled = invoice.amount_paid + invoice.amount_credited
    if settled >= invoice.total:
        invoice.status = SalesInvoiceStatus.PAID.value
    elif settled > ZERO:
        invoice.status = SalesInvoiceStatus.PARTIALLY_PAID.value
    db.flush()


def lock_credit_of_invoice(
    db: Session, invoice_id: uuid.UUID
) -> list[tuple[CustomerCreditUse, SalesReturn]]:
    """Credit that paid this invoice, with its returns locked."""
    uses = db.scalars(
        select(CustomerCreditUse).where(
            CustomerCreditUse.invoice_id == invoice_id, CustomerCreditUse.released_at.is_(None)
        )
    ).all()
    returns = {ret.id: ret for ret in _lock_returns(db, {u.sales_return_id for u in uses})}
    return [(use, returns[use.sales_return_id]) for use in uses]


def release_credit(
    db: Session,
    uses: Collection[tuple[CustomerCreditUse, SalesReturn]],
    invoice: SalesInvoice,
    *,
    actor_id: uuid.UUID,
) -> Decimal:
    """The bill is cancelled: the customer has the credit again."""
    total = ZERO
    for use, ret in uses:
        ret.credit_used = quantize_money(ret.credit_used - use.amount)
        invoice.amount_credited = quantize_money(invoice.amount_credited - use.amount)
        use.released_by = actor_id
        use.released_at = datetime.now(UTC)
        total += use.amount
    db.flush()
    return total


# -------------------------------------------------------------------------------- refunds


def _refuse_used_txn_ref(db: Session, resolved: ResolvedMode) -> None:
    if resolved.txn_ref is not None and db.scalar(
        select(CustomerRefund.id).where(
            CustomerRefund.payment_mode_id == resolved.mode.id,
            CustomerRefund.mfs_txn_ref == resolved.txn_ref,
            CustomerRefund.status == "posted",
        )
    ):
        raise ConflictError(
            f"The {resolved.mode.name} transaction id {resolved.txn_ref} was already used for "
            "a refund",
            code="txn_ref_used",
        )


def give_refund(
    db: Session,
    ret: SalesReturn,
    resolved: ResolvedMode,
    amount: Decimal,
    *,
    reference: str | None,
    day: date,
    actor_id: uuid.UUID,
) -> CustomerRefund:
    """Pay back credit of a locked return. The provider's charge for sending money, if there is
    one, is an expense of its own. Does not commit."""
    amount = quantize_money(amount)
    if ret.status != POSTED or amount <= ZERO or amount > ret.credit_left:
        raise ConflictError(
            f"Only {money_text(max(ZERO, ret.credit_left))} of {ret.return_number} can be "
            "given back",
            code="credit_changed",
        )
    ar_account_id = get_settings_for_account_resolution(db)["ar"]
    lock_accounts(db, [ar_account_id, resolved.account_id])
    _refuse_used_txn_ref(db, resolved)
    number = next_sequence_codes(
        db, prefix=get_system_settings(db).customer_refund_prefix, count=1
    )[0]
    refund_id = uuid.uuid4()
    entry = create_and_post_journal_entry(
        db,
        entry_date=day,
        memo=f"Refund {number} for {ret.return_number}",
        lines=[
            JournalLineInput(
                account_id=ar_account_id,
                debit=amount,
                credit=ZERO,
                recipient_id=ret.customer_id,
                description=f"Credit of {ret.return_number} paid back",
            ),
            JournalLineInput(
                account_id=resolved.account_id,
                debit=ZERO,
                credit=amount,
                recipient_id=ret.customer_id,
                description=f"Refund {number} ({resolved.mode.name})",
            ),
        ],
        source_type=JournalSourceType.CUSTOMER_REFUND,
        source_id=str(refund_id),
        source_reference=number,
        actor_id=actor_id,
        branch_id=ret.branch_id,
        commit=False,
    )
    refund = CustomerRefund(
        id=refund_id,
        branch_id=ret.branch_id,
        refund_number=number,
        sales_return_id=ret.id,
        customer_id=ret.customer_id,
        refund_date=day,
        payment_mode_id=resolved.mode.id,
        account_id=resolved.account_id,
        amount=amount,
        reference_number=(reference or "").strip() or None,
        mfs_txn_ref=resolved.txn_ref,
        drawer_session_id=db.scalar(
            select(JournalLine.drawer_session_id).where(
                JournalLine.journal_entry_id == entry.id,
                JournalLine.drawer_session_id.is_not(None),
            )
        ),
        status="posted",
        journal_entry_id=entry.id,
        created_by=actor_id,
    )
    db.add(refund)
    ret.credit_used = quantize_money(ret.credit_used + amount)
    record_audit(
        db,
        actor_id=actor_id,
        action="customer_refund.create",
        entity_type="customer_refund",
        entity_id=str(refund_id),
        details={
            "refund_number": number,
            "return_number": ret.return_number,
            "amount": str(amount),
            "method": resolved.mode.name,
        },
    )
    db.flush()
    return refund


def _return_of(
    db: Session, scope: BranchScope, return_id: uuid.UUID | None, message: str
) -> SalesReturn:
    """The locked return, in the active branch."""
    branch_id = db.scalar(select(SalesReturn.branch_id).where(SalesReturn.id == return_id))
    assert_record_in_scope(scope, branch_id, for_write=True, message=message)
    assert return_id is not None
    return _lock_returns(db, [return_id])[0]


def refund_sales_return(
    db: Session,
    return_id: uuid.UUID,
    payload: CustomerRefundRequest,
    *,
    actor: User,
    scope: BranchScope,
    idempotency_key: str | None,
) -> SalesReturnOut:
    """Office: pay back credit that was kept. Cash comes from the own open drawer, else the
    safe."""
    key = require_key(idempotency_key)
    guard = "customer_refund"
    req_hash = hash_request_payload(
        {"actor": str(actor.id), "return": str(return_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(db, scope=guard, key=key, request_hash=req_hash)
    if cached is not None:
        return SalesReturnOut.model_validate(cached)
    bootstrap_accounting_defaults(db)
    branch_id = scope.require_write_branch()
    session: DrawerSession | None = open_session_of(db, actor.id, branch_id=branch_id, lock=True)
    ret = _return_of(db, scope, return_id, "Sales return not found")
    resolved = resolve_payment_mode(
        db, payload.payment_mode_id, branch_id=ret.branch_id, reference=payload.reference,
        session=session,
    )
    give_refund(
        db, ret, resolved, payload.amount, reference=payload.reference,
        day=cash_date(db, resolved.account_id, None), actor_id=actor.id,
    )
    db.expire_all()
    out = get_sales_return(db, return_id)
    store_idempotency_result(
        db, scope=guard, key=key, request_hash=req_hash, status_code=201,
        response_body=out.model_dump(mode="json"), actor_id=actor.id,
    )
    db.commit()
    return out


def reverse_refund(
    db: Session, refund_id: uuid.UUID, reason: str, *, actor: User, scope: BranchScope
) -> SalesReturnOut:
    """The refund was entered by mistake: the money is back and the customer has the credit."""
    return_id = db.scalar(
        select(CustomerRefund.sales_return_id).where(CustomerRefund.id == refund_id)
    )
    ret = _return_of(db, scope, return_id, "Refund not found")
    refund = db.scalar(
        select(CustomerRefund)
        .where(CustomerRefund.id == refund_id)
        .with_for_update(of=CustomerRefund)
        .execution_options(populate_existing=True)
    )
    if refund is None:
        raise NotFoundError("Refund not found")
    if refund.status != "posted":
        raise ConflictError("This refund is already reversed")
    lines = db.scalars(
        select(JournalLine)
        .where(JournalLine.journal_entry_id == refund.journal_entry_id)
        .order_by(JournalLine.line_no.desc())
    ).all()
    entry = create_and_post_journal_entry(
        db,
        entry_date=reversal_date(db, refund.journal_entry_id, None),
        memo=f"Reverse Refund {refund.refund_number}: {reason}",
        lines=[
            JournalLineInput(
                account_id=line.account_id,
                debit=line.credit,
                credit=line.debit,
                recipient_id=line.recipient_id,
                branch_id=line.branch_id,
                description=f"Reverse {refund.refund_number}",
            )
            for line in lines
        ],
        source_type=JournalSourceType.REVERSAL,
        source_id=str(refund.id),
        source_reference=refund.refund_number,
        reversed_entry_id=refund.journal_entry_id,
        actor_id=actor.id,
        branch_id=refund.branch_id,
        commit=False,
    )
    original = db.get(JournalEntry, refund.journal_entry_id)
    if original is not None:
        original.status = JournalStatus.REVERSED.value
    refund.status = "reversed"
    refund.reversal_journal_entry_id = entry.id
    refund.reversed_by = actor.id
    refund.reversed_at = datetime.now(UTC)
    refund.reversal_reason = reason
    ret.credit_used = quantize_money(ret.credit_used - refund.amount)
    record_audit(
        db,
        actor_id=actor.id,
        action="customer_refund.reverse",
        entity_type="customer_refund",
        entity_id=str(refund.id),
        details={"refund_number": refund.refund_number, "reason": reason},
    )
    db.commit()
    db.expire_all()
    return get_sales_return(db, ret.id)
