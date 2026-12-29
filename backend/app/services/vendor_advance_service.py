"""Vendor advances: prepayments against purchase orders, applied later to vendor bills.

Postings (all through ``create_and_post_journal_entry``):

* Record advance   Dr Advances to Vendors (1450)   / Cr Bank / Cash
* Apply to a bill  Dr Accounts Payable             / Cr Advances to Vendors
  (the bill's ``amount_paid`` grows by the applied amount, exactly like a payment, so
  balance due, AP aging, the bill-reversal guard and the AP reconciliation stay correct)
* Refund           Dr Bank / Cash                  / Cr Advances to Vendors
* Reverse          mirror of the original advance journal (only before any use)
* Un-apply         mirror of the application journal

Rules: a saved vendor is required; only Ordered / Partially Received / Received POs take
advances; advances net of refunds may not exceed the PO total. Lock order is always
purchase order -> vendor bill -> vendor advance(s) to avoid deadlocks.
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    JournalSourceType,
    JournalStatus,
    PurchaseOrderStatus,
    VendorAdvanceStatus,
    VendorBillStatus,
)
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.auth import User
from app.models.payables import VendorBill
from app.models.purchasing import PurchaseOrder, PurchaseOrderItem
from app.models.shipment import Recipient
from app.models.vendor_advances import VendorAdvance, VendorAdvanceApplication
from app.schemas.accounting import JournalLineInput
from app.schemas.vendor_advances import (
    PurchaseOrderAdvanceTotals,
    VendorAdvanceApplicationOut,
    VendorAdvanceApplicationReverseRequest,
    VendorAdvanceApplyRequest,
    VendorAdvanceCreateRequest,
    VendorAdvanceOut,
    VendorAdvanceRefundRequest,
    VendorAdvanceReverseRequest,
)
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_record_in_scope, branch_codes
from app.services.cash_guard import cash_date, reversal_date
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.sequence_service import next_sequence_codes

ADVANCE_PREFIX = "QST-ADV"
ZERO = Decimal("0")
ADVANCE_PO_STATUSES = {
    PurchaseOrderStatus.ORDERED.value,
    PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
    PurchaseOrderStatus.RECEIVED.value,
}
PAYABLE_BILL_STATUSES = {VendorBillStatus.POSTED.value, VendorBillStatus.PARTIALLY_PAID.value}


# ---------------------------------------------------------------------------- helpers


def _available(adv: VendorAdvance) -> Decimal:
    if adv.status == VendorAdvanceStatus.REVERSED.value:
        return ZERO
    return quantize_money(adv.amount - adv.amount_applied - adv.amount_refunded)


def _refresh_status(adv: VendorAdvance) -> None:
    if adv.status == VendorAdvanceStatus.REVERSED.value:
        return
    adv.status = (
        VendorAdvanceStatus.OPEN.value
        if _available(adv) > ZERO
        else VendorAdvanceStatus.SETTLED.value
    )


def _bill_balance_due(bill: VendorBill) -> Decimal:
    return quantize_money(max(ZERO, bill.total - bill.amount_paid - bill.amount_credited))


def _refresh_bill_status(bill: VendorBill) -> None:
    settled = bill.amount_paid + bill.amount_credited
    if settled >= bill.total:
        bill.status = VendorBillStatus.PAID.value
    elif bill.amount_paid > ZERO:
        bill.status = VendorBillStatus.PARTIALLY_PAID.value
    else:
        bill.status = VendorBillStatus.POSTED.value


def _advance_account(db: Session) -> Account:
    bootstrap_accounting_defaults(db)
    acc = db.scalar(
        select(Account)
        .where(
            Account.account_subtype == AccountSubtype.VENDOR_ADVANCE.value,
            Account.is_active.is_(True),
        )
        .order_by(Account.is_system.desc(), Account.code.asc())
        .limit(1)
    )
    if acc is None:
        raise ConflictError(
            "No active 'Advances to Vendors' account exists; create an asset account with "
            "the vendor_advance subtype in Chart of Accounts"
        )
    return acc


def _bank_account(db: Session, account_id: uuid.UUID | None) -> Account:
    if account_id is None:
        account_id = get_settings_for_account_resolution(db)["bank"]
        if account_id is None:
            raise ValidationDomainError("No default bank / cash account is configured")
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError("Payment account not found")
    if not acc.is_active:
        raise ConflictError(f"Account '{acc.code} - {acc.name}' is inactive")
    if acc.account_subtype != AccountSubtype.CASH_BANK.value:
        raise ValidationDomainError(
            f"Account '{acc.code} - {acc.name}' must be a Cash / Bank account"
        )
    return acc


def _po_total(db: Session, po_id: uuid.UUID) -> Decimal:
    raw = db.scalar(
        select(func.coalesce(func.sum(PurchaseOrderItem.line_total), 0)).where(
            PurchaseOrderItem.purchase_order_id == po_id
        )
    )
    return quantize_money(Decimal(raw or 0))


def _reverse_journal(
    db: Session,
    je_id: uuid.UUID,
    *,
    entry_date: date,
    memo: str,
    source_id: str,
    reference: str,
    actor_id: uuid.UUID,
) -> JournalEntry:
    orig_lines = db.scalars(
        select(JournalLine)
        .where(JournalLine.journal_entry_id == je_id)
        .order_by(JournalLine.line_no)
    ).all()
    orig_branch_id = db.scalar(select(JournalEntry.branch_id).where(JournalEntry.id == je_id))
    if orig_branch_id is None:
        raise NotFoundError("Journal entry being reversed was not found")
    rev = create_and_post_journal_entry(
        db,
        entry_date=entry_date,
        memo=memo,
        lines=[
            JournalLineInput(
                account_id=ln.account_id,
                debit=ln.credit,
                credit=ln.debit,
                recipient_id=ln.recipient_id,
                branch_id=ln.branch_id,
                description=f"Reversal: {ln.description or ''}".strip(),
            )
            for ln in orig_lines
        ],
        source_type=JournalSourceType.REVERSAL,
        source_id=source_id,
        source_reference=reference,
        reversed_entry_id=je_id,
        actor_id=actor_id,
        branch_id=orig_branch_id,
        commit=False,
    )
    orig = db.get(JournalEntry, je_id)
    if orig is not None:
        orig.status = JournalStatus.REVERSED.value
    return rev


# ----------------------------------------------------------------------------- output


def _usernames(db: Session) -> dict[uuid.UUID, str]:
    return {u.id: u.username for u in db.scalars(select(User)).all()}


def _application_out(
    app_row: VendorAdvanceApplication,
    *,
    advance_number: str,
    bill_number: str,
    users: dict[uuid.UUID, str],
) -> VendorAdvanceApplicationOut:
    return VendorAdvanceApplicationOut(
        id=app_row.id,
        advance_id=app_row.advance_id,
        advance_number=advance_number,
        bill_id=app_row.bill_id,
        bill_number=bill_number,
        application_date=app_row.application_date,
        amount=app_row.amount,
        is_reversed=app_row.is_reversed,
        journal_entry_id=app_row.journal_entry_id,
        reversal_journal_entry_id=app_row.reversal_journal_entry_id,
        created_by_username=users.get(app_row.created_by, "unknown"),
        created_at=app_row.created_at,
    )


def _assert_advance_in_scope(
    db: Session, scope: BranchScope, advance_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for advances outside the scope; mutations act only in the advance's branch."""
    branch_id = db.scalar(select(VendorAdvance.branch_id).where(VendorAdvance.id == advance_id))
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Vendor advance not found"
    )


def _advances_out(db: Session, advances: list[VendorAdvance]) -> list[VendorAdvanceOut]:
    if not advances:
        return []
    users = _usernames(db)
    codes = branch_codes(db)
    acc_ids = {a.payment_account_id for a in advances} | {
        a.refund_account_id for a in advances if a.refund_account_id
    }
    accounts = {
        a.id: f"{a.code} - {a.name}"
        for a in db.scalars(select(Account).where(Account.id.in_(acc_ids))).all()
    }
    po_numbers = dict(
        db.execute(
            select(PurchaseOrder.id, PurchaseOrder.po_number).where(
                PurchaseOrder.id.in_({a.purchase_order_id for a in advances})
            )
        ).all()
    )
    bill_ids = {ap.bill_id for a in advances for ap in a.applications}
    bill_numbers = (
        dict(
            db.execute(
                select(VendorBill.id, VendorBill.bill_number).where(VendorBill.id.in_(bill_ids))
            ).all()
        )
        if bill_ids
        else {}
    )
    out: list[VendorAdvanceOut] = []
    for a in advances:
        out.append(
            VendorAdvanceOut(
                id=a.id,
                branch_id=a.branch_id,
                branch_code=codes.get(a.branch_id, ""),
                advance_number=a.advance_number,
                vendor_id=a.vendor_id,
                vendor_name=a.vendor.name,
                purchase_order_id=a.purchase_order_id,
                po_number=po_numbers.get(a.purchase_order_id, ""),
                advance_date=a.advance_date,
                payment_account_id=a.payment_account_id,
                payment_account_name=accounts.get(a.payment_account_id, ""),
                payment_method=a.payment_method,
                reference_number=a.reference_number,
                notes=a.notes,
                amount=a.amount,
                amount_applied=a.amount_applied,
                amount_refunded=a.amount_refunded,
                amount_available=_available(a),
                status=a.status,
                journal_entry_id=a.journal_entry_id,
                refund_date=a.refund_date,
                refund_account_name=(
                    accounts.get(a.refund_account_id) if a.refund_account_id else None
                ),
                refund_journal_entry_id=a.refund_journal_entry_id,
                refund_reference=a.refund_reference,
                reversal_journal_entry_id=a.reversal_journal_entry_id,
                reversal_reason=a.reversal_reason,
                reversed_at=a.reversed_at,
                created_by_username=users.get(a.created_by, "unknown"),
                created_at=a.created_at,
                applications=[
                    _application_out(
                        ap,
                        advance_number=a.advance_number,
                        bill_number=bill_numbers.get(ap.bill_id, ""),
                        users=users,
                    )
                    for ap in a.applications
                ],
            )
        )
    return out


def _load_advances(db: Session, *conditions: object) -> list[VendorAdvance]:
    return list(
        db.scalars(
            select(VendorAdvance)
            .options(
                selectinload(VendorAdvance.applications), selectinload(VendorAdvance.vendor)
            )
            .where(*conditions)  # type: ignore[arg-type]
            .order_by(VendorAdvance.advance_date.asc(), VendorAdvance.created_at.asc())
        ).all()
    )


def get_advance(
    db: Session, advance_id: uuid.UUID, *, scope: BranchScope | None = None
) -> VendorAdvanceOut:
    """One advance; with a scope (API reads) an advance of another branch is 404."""
    if scope is not None:
        _assert_advance_in_scope(db, scope, advance_id, for_write=False)
    rows = _load_advances(db, VendorAdvance.id == advance_id)
    if not rows:
        raise NotFoundError("Vendor advance not found")
    return _advances_out(db, rows)[0]


def list_advances(
    db: Session,
    *,
    vendor_id: uuid.UUID | None = None,
    purchase_order_id: uuid.UUID | None = None,
    available_only: bool = False,
    scope: BranchScope | None = None,
) -> list[VendorAdvanceOut]:
    """Advances, filtered to the scope's branches when a scope is given (API lists)."""
    conds: list[object] = []
    if scope is not None:
        conds.append(scope.clause(VendorAdvance.branch_id))
    if vendor_id is not None:
        conds.append(VendorAdvance.vendor_id == vendor_id)
    if purchase_order_id is not None:
        conds.append(VendorAdvance.purchase_order_id == purchase_order_id)
    if available_only:
        conds.append(VendorAdvance.status == VendorAdvanceStatus.OPEN.value)
    out = _advances_out(db, _load_advances(db, *conds))
    if available_only:
        out = [a for a in out if a.amount_available > ZERO]
    return out


def list_bill_applications(db: Session, bill_id: uuid.UUID) -> list[VendorAdvanceApplicationOut]:
    rows = db.scalars(
        select(VendorAdvanceApplication)
        .options(selectinload(VendorAdvanceApplication.advance))
        .where(VendorAdvanceApplication.bill_id == bill_id)
        .order_by(VendorAdvanceApplication.created_at.asc())
    ).all()
    if not rows:
        return []
    users = _usernames(db)
    bill_number = db.scalar(select(VendorBill.bill_number).where(VendorBill.id == bill_id)) or ""
    return [
        _application_out(
            r, advance_number=r.advance.advance_number, bill_number=bill_number, users=users
        )
        for r in rows
    ]


def po_advance_totals(
    db: Session, po_totals: dict[uuid.UUID, Decimal]
) -> dict[uuid.UUID, PurchaseOrderAdvanceTotals]:
    """Advance and settlement position per purchase order.

    ``po_totals`` maps PO id -> PO total. Due = total - (unused advances + amounts paid or
    credited on the PO's posted bills). Applied advances already sit in the bills'
    ``amount_paid``, so only the unused part of each advance is added separately.
    """
    if not po_totals:
        return {}
    po_ids = list(po_totals)
    advance_rows = {
        po_id: (paid, refunded, applied)
        for po_id, paid, refunded, applied in db.execute(
            select(
                VendorAdvance.purchase_order_id,
                func.sum(VendorAdvance.amount),
                func.sum(VendorAdvance.amount_refunded),
                func.sum(VendorAdvance.amount_applied),
            )
            .where(
                VendorAdvance.purchase_order_id.in_(po_ids),
                VendorAdvance.status != VendorAdvanceStatus.REVERSED.value,
            )
            .group_by(VendorAdvance.purchase_order_id)
        ).all()
    }
    bill_rows: dict[uuid.UUID | None, Decimal | None] = {
        po_id: settled
        for po_id, settled in db.execute(
            select(
                VendorBill.purchase_order_id,
                func.sum(VendorBill.amount_paid + VendorBill.amount_credited),
            )
            .where(
                VendorBill.purchase_order_id.in_(po_ids),
                VendorBill.status.in_(
                    [
                        VendorBillStatus.POSTED.value,
                        VendorBillStatus.PARTIALLY_PAID.value,
                        VendorBillStatus.PAID.value,
                    ]
                ),
            )
            .group_by(VendorBill.purchase_order_id)
        ).all()
    }
    result: dict[uuid.UUID, PurchaseOrderAdvanceTotals] = {}
    for po_id, total in po_totals.items():
        paid, refunded, applied = advance_rows.get(po_id, (0, 0, 0))
        paid_d = quantize_money(Decimal(paid or 0))
        refunded_d = quantize_money(Decimal(refunded or 0))
        applied_d = quantize_money(Decimal(applied or 0))
        available = quantize_money(paid_d - refunded_d - applied_d)
        settled_on_bills = quantize_money(Decimal(bill_rows.get(po_id) or 0))
        due = quantize_money(Decimal(total) - available - settled_on_bills)
        result[po_id] = PurchaseOrderAdvanceTotals(
            advance_paid=paid_d,
            advance_refunded=refunded_d,
            advance_applied=applied_d,
            advance_available=available,
            bills_settled=settled_on_bills,
            amount_due=max(due, Decimal("0.00")),
        )
    return result


def vendor_open_advances(
    db: Session, *, scope: BranchScope | None = None
) -> dict[uuid.UUID, Decimal]:
    """Open advance balance per vendor; company-wide unless a scope (user-facing list) is
    given. The subledger reconciliation always uses the company-wide figure."""
    stmt = (
        select(
            VendorAdvance.vendor_id,
            func.sum(
                VendorAdvance.amount - VendorAdvance.amount_applied - VendorAdvance.amount_refunded
            ),
        )
        .where(VendorAdvance.status != VendorAdvanceStatus.REVERSED.value)
        .group_by(VendorAdvance.vendor_id)
    )
    if scope is not None:
        stmt = scope.filter(stmt, VendorAdvance.branch_id)
    rows = db.execute(stmt).all()
    return {vid: quantize_money(Decimal(v or 0)) for vid, v in rows}


def advances_reconciliation(db: Session) -> tuple[Decimal, Decimal]:
    """(GL balance of all vendor_advance accounts, open advances subledger)."""
    gl_raw = db.scalar(
        select(func.coalesce(func.sum(Account.current_balance), 0)).where(
            Account.account_subtype == AccountSubtype.VENDOR_ADVANCE.value
        )
    )
    sub = sum(vendor_open_advances(db).values(), ZERO)
    return quantize_money(Decimal(gl_raw or 0)), quantize_money(sub)


def open_po_advance_balance(db: Session, po_id: uuid.UUID) -> Decimal:
    return po_advance_totals(db, {po_id: ZERO})[po_id].advance_available


# ----------------------------------------------------------------------------- record


def record_advance_locked(
    db: Session,
    po: PurchaseOrder,
    payload: VendorAdvanceCreateRequest,
    *,
    actor_id: uuid.UUID,
) -> VendorAdvance:
    """Post an advance for a PO already locked by the caller. Does not commit.

    The advance belongs to the PO's branch (the caller has checked the PO is in scope)."""
    if po.status not in ADVANCE_PO_STATUSES:
        raise ConflictError(
            f"Advances can only be recorded on ordered or received purchase orders "
            f"('{po.po_number}' is {po.status})"
        )
    if po.vendor_id is None:
        raise ValidationDomainError(
            "Advance payments need a saved vendor on the purchase order "
            "(manual supplier names cannot carry a balance)"
        )
    vendor = db.get(Recipient, po.vendor_id)
    if vendor is None:
        raise NotFoundError("Vendor not found")

    amount = quantize_money(payload.amount)
    total = _po_total(db, po.id)
    position = po_advance_totals(db, {po.id: total})[po.id]
    already = quantize_money(position.advance_paid - position.advance_refunded)
    # Cap 1: net advances never exceed the PO total. Cap 2: never pay more than is still
    # due, i.e. what bill payments/credits and unused advances have not settled yet.
    max_now = max(min(quantize_money(total - already), position.amount_due), Decimal("0.00"))
    if amount > max_now:
        raise ConflictError(
            f"Advance {amount} exceeds what is left on {po.po_number}: order total {total}, "
            f"already advanced {already}, settled on bills {position.bills_settled}, "
            f"maximum now {max_now}"
        )

    adv_acc = _advance_account(db)
    bank = _bank_account(db, payload.payment_account_id)
    adv_date = cash_date(db, bank.id, payload.advance_date)
    number = next_sequence_codes(db, prefix=ADVANCE_PREFIX, count=1)[0]
    adv_id = uuid.uuid4()
    doc_branch_id = po.branch_id
    je = create_and_post_journal_entry(
        db,
        entry_date=adv_date,
        memo=f"Vendor advance {number} to {vendor.name} for {po.po_number}",
        lines=[
            JournalLineInput(
                account_id=adv_acc.id,
                debit=amount,
                credit=ZERO,
                recipient_id=vendor.id,
                description=f"Advance on {po.po_number}",
            ),
            JournalLineInput(
                account_id=bank.id,
                debit=ZERO,
                credit=amount,
                recipient_id=vendor.id,
                description=f"Paid via {bank.name} ({payload.payment_method.value})",
            ),
        ],
        source_type=JournalSourceType.VENDOR_ADVANCE,
        source_id=str(adv_id),
        source_reference=number,
        actor_id=actor_id,
        branch_id=doc_branch_id,
        commit=False,
    )
    adv = VendorAdvance(
        branch_id=doc_branch_id,
        id=adv_id,
        advance_number=number,
        vendor_id=vendor.id,
        purchase_order_id=po.id,
        advance_date=adv_date,
        payment_account_id=bank.id,
        advance_account_id=adv_acc.id,
        payment_method=payload.payment_method.value,
        reference_number=(payload.reference_number or "").strip() or None,
        notes=payload.notes,
        amount=amount,
        amount_applied=ZERO,
        amount_refunded=ZERO,
        status=VendorAdvanceStatus.OPEN.value,
        journal_entry_id=je.id,
        created_by=actor_id,
    )
    db.add(adv)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_advance.create",
        entity_type="vendor_advance",
        entity_id=str(adv_id),
        details={
            "advance_number": number,
            "po_number": po.po_number,
            "vendor_id": str(vendor.id),
            "amount": str(amount),
        },
    )
    db.flush()
    return adv


def create_advance(
    db: Session,
    po_id: uuid.UUID,
    payload: VendorAdvanceCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> VendorAdvanceOut:
    # Scope first, so a replayed key cannot return another branch's advance.
    po_branch_id = db.scalar(select(PurchaseOrder.branch_id).where(PurchaseOrder.id == po_id))
    assert_record_in_scope(
        scope, po_branch_id, for_write=True, message="Purchase order not found"
    )
    req_hash = hash_request_payload({"po": str(po_id), **payload.model_dump(mode="json")})
    cached = acquire_idempotency_guard(
        db, scope="vendor_advance_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return VendorAdvanceOut.model_validate(cached)

    po = db.scalar(select(PurchaseOrder).where(PurchaseOrder.id == po_id).with_for_update())
    if po is None:
        raise NotFoundError("Purchase order not found")
    adv = record_advance_locked(db, po, payload, actor_id=actor_id)
    out = get_advance(db, adv.id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="vendor_advance_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return out


# ------------------------------------------------------------------------------ apply


def _apply_locked(
    db: Session,
    adv: VendorAdvance,
    bill: VendorBill,
    amount: Decimal,
    *,
    application_date: date,
    actor_id: uuid.UUID,
) -> VendorAdvanceApplication:
    if adv.status != VendorAdvanceStatus.OPEN.value:
        raise ConflictError(f"Advance {adv.advance_number} has nothing left to apply")
    if bill.branch_id != adv.branch_id:
        raise ValidationDomainError(
            f"Bill {bill.bill_number} belongs to another branch than {adv.advance_number}"
        )
    if bill.vendor_id != adv.vendor_id:
        raise ValidationDomainError(
            f"Bill {bill.bill_number} belongs to another vendor than {adv.advance_number}"
        )
    if bill.status not in PAYABLE_BILL_STATUSES:
        raise ConflictError(
            f"Bill {bill.bill_number} with status '{bill.status}' cannot take an advance"
        )
    amount = quantize_money(amount)
    available = _available(adv)
    due = _bill_balance_due(bill)
    if amount > available:
        raise ConflictError(
            f"Only {available} of advance {adv.advance_number} is available to apply"
        )
    if amount > due:
        raise ConflictError(f"Bill {bill.bill_number} only has {due} left to pay")

    ap_acc_id = get_settings_for_account_resolution(db)["ap"]
    if ap_acc_id is None:
        raise ValidationDomainError("Default Accounts Payable account is not configured")
    app_id = uuid.uuid4()
    je = create_and_post_journal_entry(
        db,
        entry_date=application_date,
        memo=f"Apply advance {adv.advance_number} to bill {bill.bill_number}",
        lines=[
            JournalLineInput(
                account_id=ap_acc_id,
                debit=amount,
                credit=ZERO,
                recipient_id=adv.vendor_id,
                description=f"Clear AP {bill.bill_number} with {adv.advance_number}",
            ),
            JournalLineInput(
                account_id=adv.advance_account_id,
                debit=ZERO,
                credit=amount,
                recipient_id=adv.vendor_id,
                description=f"Use advance {adv.advance_number}",
            ),
        ],
        source_type=JournalSourceType.VENDOR_ADVANCE,
        source_id=str(app_id),
        source_reference=adv.advance_number,
        actor_id=actor_id,
        branch_id=adv.branch_id,
        commit=False,
    )
    row = VendorAdvanceApplication(
        id=app_id,
        advance_id=adv.id,
        bill_id=bill.id,
        application_date=application_date,
        amount=amount,
        journal_entry_id=je.id,
        created_by=actor_id,
    )
    db.add(row)
    bill.amount_paid = quantize_money(bill.amount_paid + amount)
    _refresh_bill_status(bill)
    adv.amount_applied = quantize_money(adv.amount_applied + amount)
    _refresh_status(adv)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_advance.apply",
        entity_type="vendor_advance",
        entity_id=str(adv.id),
        details={
            "advance_number": adv.advance_number,
            "bill_number": bill.bill_number,
            "amount": str(amount),
        },
    )
    db.flush()
    return row


def auto_apply_po_advances(
    db: Session, bill: VendorBill, *, actor_id: uuid.UUID
) -> Decimal:
    """Apply the bill's PO advances (oldest first) to a just-posted, locked bill.

    Only advances of the bill's branch are used. Does not commit. Returns the total applied.
    """
    if bill.purchase_order_id is None or bill.status not in PAYABLE_BILL_STATUSES:
        return ZERO
    advances = db.scalars(
        select(VendorAdvance)
        .where(
            VendorAdvance.purchase_order_id == bill.purchase_order_id,
            VendorAdvance.vendor_id == bill.vendor_id,
            VendorAdvance.branch_id == bill.branch_id,
            VendorAdvance.status == VendorAdvanceStatus.OPEN.value,
        )
        .order_by(VendorAdvance.advance_date.asc(), VendorAdvance.created_at.asc())
        .with_for_update()
    ).all()
    applied_total = ZERO
    for adv in advances:
        amount = min(_available(adv), _bill_balance_due(bill))
        if amount <= ZERO:
            continue
        _apply_locked(
            db, adv, bill, amount, application_date=bill.bill_date, actor_id=actor_id
        )
        applied_total += amount
        if _bill_balance_due(bill) == ZERO:
            break
    return quantize_money(applied_total)


def apply_advance(
    db: Session,
    advance_id: uuid.UUID,
    payload: VendorAdvanceApplyRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> VendorAdvanceOut:
    _assert_advance_in_scope(db, scope, advance_id, for_write=True)
    bill_branch_id = db.scalar(select(VendorBill.branch_id).where(VendorBill.id == payload.bill_id))
    assert_record_in_scope(
        scope, bill_branch_id, for_write=True, message="Vendor bill not found"
    )
    bill = db.scalar(select(VendorBill).where(VendorBill.id == payload.bill_id).with_for_update())
    if bill is None:
        raise NotFoundError("Vendor bill not found")
    adv = db.scalar(
        select(VendorAdvance).where(VendorAdvance.id == advance_id).with_for_update()
    )
    if adv is None:
        raise NotFoundError("Vendor advance not found")
    amount = payload.amount or min(_available(adv), _bill_balance_due(bill))
    if amount <= ZERO:
        raise ConflictError("Nothing to apply: the advance or the bill is fully settled")
    _apply_locked(
        db,
        adv,
        bill,
        amount,
        application_date=payload.application_date or date.today(),
        actor_id=actor_id,
    )
    db.commit()
    return get_advance(db, advance_id, scope=scope)


def reverse_application(
    db: Session,
    application_id: uuid.UUID,
    payload: VendorAdvanceApplicationReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> VendorAdvanceOut:
    row = db.get(VendorAdvanceApplication, application_id)
    if row is None:
        raise NotFoundError("Advance application not found")
    adv_branch_id = db.scalar(
        select(VendorAdvance.branch_id).where(VendorAdvance.id == row.advance_id)
    )
    assert_record_in_scope(
        scope, adv_branch_id, for_write=True, message="Advance application not found"
    )
    bill = db.scalar(select(VendorBill).where(VendorBill.id == row.bill_id).with_for_update())
    adv = db.scalar(
        select(VendorAdvance).where(VendorAdvance.id == row.advance_id).with_for_update()
    )
    row = db.scalar(
        select(VendorAdvanceApplication)
        .where(VendorAdvanceApplication.id == application_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert bill is not None and adv is not None and row is not None
    if row.is_reversed:
        raise ConflictError("This advance application was already reversed")
    if bill.status == VendorBillStatus.REVERSED.value:
        raise ConflictError(f"Bill {bill.bill_number} is reversed")

    rev = _reverse_journal(
        db,
        row.journal_entry_id,
        entry_date=payload.reversal_date or date.today(),
        memo=f"Un-apply advance {adv.advance_number} from bill {bill.bill_number}",
        source_id=str(row.id),
        reference=adv.advance_number,
        actor_id=actor_id,
    )
    row.is_reversed = True
    row.reversal_journal_entry_id = rev.id
    row.reversed_by = actor_id
    row.reversed_at = datetime.now(UTC)
    bill.amount_paid = quantize_money(max(ZERO, bill.amount_paid - row.amount))
    _refresh_bill_status(bill)
    adv.amount_applied = quantize_money(max(ZERO, adv.amount_applied - row.amount))
    _refresh_status(adv)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_advance.unapply",
        entity_type="vendor_advance",
        entity_id=str(adv.id),
        details={
            "advance_number": adv.advance_number,
            "bill_number": bill.bill_number,
            "amount": str(row.amount),
        },
    )
    db.commit()
    return get_advance(db, adv.id, scope=scope)


# ------------------------------------------------------------------ refund / reverse


def refund_advance(
    db: Session,
    advance_id: uuid.UUID,
    payload: VendorAdvanceRefundRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> VendorAdvanceOut:
    _assert_advance_in_scope(db, scope, advance_id, for_write=True)
    adv = db.scalar(
        select(VendorAdvance).where(VendorAdvance.id == advance_id).with_for_update()
    )
    if adv is None:
        raise NotFoundError("Vendor advance not found")
    if adv.status == VendorAdvanceStatus.REVERSED.value:
        raise ConflictError(f"Advance {adv.advance_number} is reversed")
    if adv.refund_journal_entry_id is not None:
        raise ConflictError(f"Advance {adv.advance_number} was already refunded")
    amount = _available(adv)
    if amount <= ZERO:
        raise ConflictError(f"Advance {adv.advance_number} has no unused balance to refund")

    bank = _bank_account(db, payload.refund_account_id or adv.payment_account_id)
    refund_date = cash_date(db, bank.id, payload.refund_date)
    je = create_and_post_journal_entry(
        db,
        entry_date=refund_date,
        memo=f"Refund of unused advance {adv.advance_number}",
        lines=[
            JournalLineInput(
                account_id=bank.id,
                debit=amount,
                credit=ZERO,
                recipient_id=adv.vendor_id,
                description=f"Refund received for {adv.advance_number}",
            ),
            JournalLineInput(
                account_id=adv.advance_account_id,
                debit=ZERO,
                credit=amount,
                recipient_id=adv.vendor_id,
                description=f"Close unused advance {adv.advance_number}",
            ),
        ],
        source_type=JournalSourceType.VENDOR_ADVANCE,
        source_id=str(adv.id),
        source_reference=adv.advance_number,
        actor_id=actor_id,
        branch_id=adv.branch_id,
        commit=False,
    )
    adv.amount_refunded = quantize_money(adv.amount_refunded + amount)
    adv.refund_date = refund_date
    adv.refund_account_id = bank.id
    adv.refund_journal_entry_id = je.id
    adv.refund_reference = (payload.reference_number or "").strip() or None
    adv.refunded_by = actor_id
    _refresh_status(adv)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_advance.refund",
        entity_type="vendor_advance",
        entity_id=str(adv.id),
        details={"advance_number": adv.advance_number, "amount": str(amount)},
    )
    db.commit()
    return get_advance(db, adv.id, scope=scope)


def reverse_advance(
    db: Session,
    advance_id: uuid.UUID,
    payload: VendorAdvanceReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> VendorAdvanceOut:
    _assert_advance_in_scope(db, scope, advance_id, for_write=True)
    adv = db.scalar(
        select(VendorAdvance).where(VendorAdvance.id == advance_id).with_for_update()
    )
    if adv is None:
        raise NotFoundError("Vendor advance not found")
    if adv.status == VendorAdvanceStatus.REVERSED.value:
        raise ConflictError(f"Advance {adv.advance_number} is already reversed")
    if adv.amount_applied > ZERO or adv.amount_refunded > ZERO:
        raise ConflictError(
            f"Advance {adv.advance_number} has been applied to bills or refunded; "
            "un-apply it from the bills first, or record a refund instead"
        )
    rev = _reverse_journal(
        db,
        adv.journal_entry_id,
        entry_date=reversal_date(db, adv.journal_entry_id, payload.reversal_date),
        memo=f"Reverse vendor advance {adv.advance_number}: {payload.reason.strip()}",
        source_id=str(adv.id),
        reference=adv.advance_number,
        actor_id=actor_id,
    )
    adv.status = VendorAdvanceStatus.REVERSED.value
    adv.reversal_journal_entry_id = rev.id
    adv.reversal_reason = payload.reason.strip()
    adv.reversed_by = actor_id
    adv.reversed_at = datetime.now(UTC)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_advance.reverse",
        entity_type="vendor_advance",
        entity_id=str(adv.id),
        details={"advance_number": adv.advance_number, "reason": adv.reversal_reason},
    )
    db.commit()
    return get_advance(db, adv.id, scope=scope)

