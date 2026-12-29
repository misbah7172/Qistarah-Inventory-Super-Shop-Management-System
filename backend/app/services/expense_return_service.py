"""QuickBooks-style immediate Expenses and Purchase Returns service."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Select, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.batches import Part, remaining
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AttachmentEntityType,
    ExpenseStatus,
    ItemType,
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    PurchaseReturnStatus,
    SerialStatus,
    VendorBillStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.models.accounting import JournalEntry
from app.models.attachments import DocumentAttachment
from app.models.auth import User
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement
from app.models.manufacturing import SerialUnit
from app.models.payables import (
    Expense,
    ExpenseLine,
    PurchaseReturn,
    PurchaseReturnLine,
    VendorBill,
    VendorBillLine,
)
from app.models.purchasing import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptLine,
)
from app.models.shipment import Recipient
from app.schemas.accounting import JournalLineInput
from app.schemas.batches import BatchQuantityOut
from app.schemas.payables import (
    ExpenseCreateRequest,
    ExpenseLineOut,
    ExpenseOut,
    ExpenseReverseRequest,
    ExpenseUpdateRequest,
    PurchaseReturnCreateRequest,
    PurchaseReturnLineOut,
    PurchaseReturnOut,
    PurchaseReturnReverseRequest,
)
from app.services import batch_service
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    lock_accounts,
    quantize_money,
    resolve_open_period_for_date,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_document_in_branch,
    assert_location_in_scope,
    assert_record_in_scope,
    branch_codes,
    default_location_for_branch,
)
from app.services.cash_guard import cash_date, reversal_date
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    get_warehouse_unit_cost,
    lock_item_costs,
    lock_or_create_balance,
    pick_in_stock_serials_for_location,
    update_weighted_average_cost,
)
from app.services.payables_service import (
    _resolve_vendor,
    _validate_bank_account,
    _validate_non_control_account,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.unit_service import (
    ReturnedPart,
    hold_items,
    is_typed_credit,
    price_out,
    resolve_quantity,
    return_credit,
    snapshot_of,
    with_price,
)


def _to_expense_out(
    exp: Expense,
    users: dict[uuid.UUID, str],
    numbers: dict[uuid.UUID, str],
    codes: dict[uuid.UUID, str],
) -> ExpenseOut:
    return ExpenseOut(
        id=exp.id,
        branch_id=exp.branch_id,
        branch_code=codes.get(exp.branch_id, ""),
        expense_number=exp.expense_number,
        vendor_id=exp.vendor_id,
        payee_name=exp.payee_name,
        expense_date=exp.expense_date,
        payment_account_id=exp.payment_account_id,
        payment_account_code=exp.payment_account.code,
        payment_account_name=exp.payment_account.name,
        payment_method=exp.payment_method,
        reference_number=exp.reference_number,
        total_amount=exp.total_amount,
        status=exp.status,
        notes=exp.notes,
        journal_entry_id=exp.journal_entry_id,
        reversal_journal_entry_id=exp.reversal_journal_entry_id,
        reversed_by=exp.reversed_by,
        reversed_at=exp.reversed_at,
        reversal_reason=exp.reversal_reason,
        replaces_expense_id=exp.replaces_expense_id,
        replaces_expense_number=(
            numbers.get(exp.replaces_expense_id) if exp.replaces_expense_id else None
        ),
        replaced_by_expense_id=exp.replaced_by_expense_id,
        replaced_by_expense_number=(
            numbers.get(exp.replaced_by_expense_id) if exp.replaced_by_expense_id else None
        ),
        created_by=exp.created_by,
        created_by_username=users.get(exp.created_by, "unknown"),
        created_at=exp.created_at,
        lines=[
            ExpenseLineOut(
                id=ln.id,
                line_no=ln.line_no,
                account_id=ln.account_id,
                account_code=ln.account.code,
                account_name=ln.account.name,
                location_id=ln.location_id,
                location_code=ln.location.code if ln.location else None,
                description=ln.description,
                amount=ln.amount,
            )
            for ln in exp.lines
        ],
    )


def _linked_expense_numbers(db: Session, expenses: list[Expense]) -> dict[uuid.UUID, str]:
    ids = {
        linked
        for e in expenses
        for linked in (e.replaces_expense_id, e.replaced_by_expense_id)
        if linked is not None
    }
    if not ids:
        return {}
    rows = db.execute(select(Expense.id, Expense.expense_number).where(Expense.id.in_(ids)))
    return {row_id: number for row_id, number in rows}


def _expense_query() -> Select[Expense]:
    return select(Expense).options(
        selectinload(Expense.payment_account),
        selectinload(Expense.lines).selectinload(ExpenseLine.account),
        selectinload(Expense.lines).selectinload(ExpenseLine.location),
    )


def _assert_expense_in_scope(
    db: Session, scope: BranchScope, expense_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for expenses outside the scope; mutations act only in the expense's branch."""
    branch_id = db.scalar(select(Expense.branch_id).where(Expense.id == expense_id))
    assert_record_in_scope(scope, branch_id, for_write=for_write, message="Expense not found")


def get_expense(
    db: Session, expense_id: uuid.UUID, *, scope: BranchScope | None = None
) -> ExpenseOut:
    """One expense; with a scope (API reads) an expense of another branch is 404."""
    if scope is not None:
        _assert_expense_in_scope(db, scope, expense_id, for_write=False)
    exp = db.scalar(_expense_query().where(Expense.id == expense_id))
    if exp is None:
        raise NotFoundError("Expense not found")
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    return _to_expense_out(exp, users, _linked_expense_numbers(db, [exp]), branch_codes(db))


def list_expenses(
    db: Session,
    *,
    vendor_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    scope: BranchScope,
) -> list[ExpenseOut]:
    stmt = _expense_query().order_by(Expense.expense_date.desc(), Expense.created_at.desc())
    stmt = scope.filter(stmt, Expense.branch_id)
    if vendor_id is not None:
        stmt = stmt.where(Expense.vendor_id == vendor_id)
    if status_filter:
        stmt = stmt.where(Expense.status == status_filter)
    expenses = list(db.scalars(stmt).all())
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    numbers = _linked_expense_numbers(db, expenses)
    codes = branch_codes(db)
    return [_to_expense_out(e, users, numbers, codes) for e in expenses]


def _clean_notes(notes: str | None) -> str | None:
    cleaned = notes.strip() if notes else ""
    return cleaned or None


def _line_description(line_description: str | None, notes: str | None, account_name: str) -> str:
    """Per-line text: explicit line text, else the first line of the expense description."""
    if line_description and line_description.strip():
        return line_description.strip()[:500]
    if notes and notes.strip():
        return notes.strip().splitlines()[0].strip()[:500]
    return account_name[:500]


def _resolve_payee(db: Session, payload: ExpenseCreateRequest) -> tuple[Recipient | None, str]:
    vendor: Recipient | None = None
    if payload.vendor_id is not None:
        vendor = _resolve_vendor(db, payload.vendor_id)
    payee_name = (
        payload.payee_name.strip()
        if payload.payee_name and payload.payee_name.strip()
        else (vendor.name if vendor else "")
    )
    if not payee_name:
        raise ValidationDomainError("Payee name or vendor is required")
    return vendor, payee_name


def _next_expense_number(db: Session) -> str:
    """Take it after the account locks (see ``lock_accounts``)."""
    prefix = get_system_settings(db).expense_prefix
    return next_sequence_codes(db, prefix=prefix, count=1)[0]


def _post_expense(
    db: Session,
    payload: ExpenseCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    replaces: Expense | None = None,
    expense_number: str | None = None,
) -> Expense:
    """Create and post an expense (Dr expense lines / Cr bank). Flushes; caller commits.

    A new expense belongs to the active write branch; a correction stays on the branch of
    the expense it replaces (the caller checked that is the active branch). Line locations
    must be in that branch.
    """
    doc_branch_id = replaces.branch_id if replaces is not None else scope.require_write_branch()
    vendor, payee_name = _resolve_payee(db, payload)
    notes = _clean_notes(payload.notes)

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    pay_acc_id = payload.payment_account_id or acc_defaults["bank"]
    if pay_acc_id is None:
        raise ValidationDomainError("Payment bank/cash account is required")
    pay_acc = _validate_bank_account(db, pay_acc_id)

    expense_lines: list[ExpenseLine] = []
    je_lines: list[JournalLineInput] = []
    total_amount = Decimal("0")

    for idx, line_in in enumerate(payload.lines, start=1):
        exp_acc = _validate_non_control_account(db, line_in.account_id)
        if line_in.location_id is not None:
            loc = assert_location_in_scope(
                db,
                scope,
                line_in.location_id,
                for_write=True,
                message=f"Location {line_in.location_id} not found",
            )
            if loc.branch_id != doc_branch_id:
                raise ValidationDomainError(
                    f"Location '{loc.code}' belongs to another branch than this expense"
                )
        amt = quantize_money(line_in.amount)
        total_amount += amt
        description = _line_description(line_in.description, notes, exp_acc.name)
        expense_lines.append(
            ExpenseLine(
                line_no=idx,
                account_id=exp_acc.id,
                location_id=line_in.location_id,
                description=description,
                amount=amt,
            )
        )
        je_lines.append(
            JournalLineInput(
                account_id=exp_acc.id,
                debit=amt,
                credit=Decimal("0"),
                recipient_id=vendor.id if vendor else None,
                location_id=line_in.location_id,
                description=description,
            )
        )

    total_amount = quantize_money(total_amount)
    exp_date = cash_date(db, pay_acc.id, payload.expense_date)
    if expense_number is None:
        lock_accounts(db, [pay_acc.id, *(ln.account_id for ln in expense_lines)])
        expense_number = _next_expense_number(db)
    expense_id = uuid.uuid4()

    je_lines.append(
        JournalLineInput(
            account_id=pay_acc.id,
            debit=Decimal("0"),
            credit=total_amount,
            recipient_id=vendor.id if vendor else None,
            description=f"Paid {payee_name} via {pay_acc.name} ({payload.payment_method.value})",
        )
    )
    memo = f"Expense {expense_number} — {payee_name}"
    if replaces is not None:
        memo += f" (corrects {replaces.expense_number})"
    je = create_and_post_journal_entry(
        db,
        entry_date=exp_date,
        memo=memo,
        lines=je_lines,
        source_type=JournalSourceType.EXPENSE,
        source_id=str(expense_id),
        source_reference=expense_number,
        actor_id=actor_id,
        branch_id=doc_branch_id,
        commit=False,
    )

    exp = Expense(
        branch_id=doc_branch_id,
        id=expense_id,
        expense_number=expense_number,
        vendor_id=vendor.id if vendor else None,
        payee_name=payee_name,
        expense_date=exp_date,
        payment_account_id=pay_acc.id,
        payment_method=payload.payment_method.value,
        reference_number=(payload.reference_number.strip() if payload.reference_number else None),
        total_amount=total_amount,
        status=ExpenseStatus.POSTED.value,
        notes=notes,
        journal_entry_id=je.id,
        replaces_expense_id=replaces.id if replaces is not None else None,
        created_by=actor_id,
        lines=expense_lines,
    )
    db.add(exp)
    record_audit(
        db,
        actor_id=actor_id,
        action="expense.create",
        entity_type="expense",
        entity_id=str(expense_id),
        details={
            "expense_number": expense_number,
            "payee_name": payee_name,
            "total_amount": str(total_amount),
            "replaces": replaces.expense_number if replaces is not None else None,
        },
    )
    db.flush()
    return exp


def create_expense(
    db: Session,
    payload: ExpenseCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> ExpenseOut:
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="expense_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return ExpenseOut.model_validate(cached)

    exp = _post_expense(db, payload, actor_id=actor_id, scope=scope)
    expense_id = exp.id
    db.expire_all()
    out = get_expense(db, expense_id, scope=scope)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="expense_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return out


def _lock_expense(db: Session, expense_id: uuid.UUID) -> Expense:
    exp = db.scalar(
        select(Expense)
        .options(selectinload(Expense.lines))
        .where(Expense.id == expense_id)
        .with_for_update(of=Expense)
    )
    if exp is None:
        raise NotFoundError("Expense not found")
    return exp


def _reverse_locked(
    db: Session,
    exp: Expense,
    *,
    reason: str,
    reversal_date: date,
    actor_id: uuid.UUID,
) -> None:
    """Post the mirror journal of a locked, posted expense and mark it reversed. No commit."""
    if exp.status == ExpenseStatus.REVERSED.value:
        raise ConflictError("Expense is already reversed")

    rev_lines: list[JournalLineInput] = [
        JournalLineInput(
            account_id=exp.payment_account_id,
            debit=exp.total_amount,
            credit=Decimal("0"),
            recipient_id=exp.vendor_id,
            description=f"Refund/reversal to payment account for {exp.expense_number}",
        )
    ]
    for ln in exp.lines:
        rev_lines.append(
            JournalLineInput(
                account_id=ln.account_id,
                debit=Decimal("0"),
                credit=ln.amount,
                recipient_id=exp.vendor_id,
                location_id=ln.location_id,
                description=f"Reverse expense: {ln.description}"[:500],
            )
        )

    rev_je = create_and_post_journal_entry(
        db,
        entry_date=reversal_date,
        memo=f"Reverse Expense {exp.expense_number}: {reason}"[:500],
        lines=rev_lines,
        source_type=JournalSourceType.REVERSAL,
        source_id=str(exp.id),
        source_reference=exp.expense_number,
        reversed_entry_id=exp.journal_entry_id,
        actor_id=actor_id,
        branch_id=exp.branch_id,
        commit=False,
    )
    orig_je = db.get(JournalEntry, exp.journal_entry_id)
    if orig_je is not None:
        orig_je.status = JournalStatus.REVERSED.value

    exp.status = ExpenseStatus.REVERSED.value
    exp.reversal_journal_entry_id = rev_je.id
    exp.reversed_by = actor_id
    exp.reversed_at = datetime.now(UTC)
    exp.reversal_reason = reason[:500]


def reverse_expense(
    db: Session,
    expense_id: uuid.UUID,
    payload: ExpenseReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> ExpenseOut:
    _assert_expense_in_scope(db, scope, expense_id, for_write=True)
    exp = _lock_expense(db, expense_id)
    _reverse_locked(
        db,
        exp,
        reason=payload.reason.strip(),
        reversal_date=reversal_date(db, exp.journal_entry_id, payload.reversal_date),
        actor_id=actor_id,
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="expense.reverse",
        entity_type="expense",
        entity_id=str(exp.id),
        details={"expense_number": exp.expense_number, "reason": exp.reversal_reason},
    )
    db.commit()
    return get_expense(db, exp.id, scope=scope)


def _financial_signature(
    vendor_id: uuid.UUID | None,
    expense_date: date,
    payment_account_id: uuid.UUID,
    lines: list[tuple[uuid.UUID, uuid.UUID | None, Decimal]],
) -> tuple[object, ...]:
    return (vendor_id, expense_date, payment_account_id, tuple(lines))


def _reversal_date_for(db: Session, original: date, fallback: date) -> date:
    """Reverse on the original date while its period is open, else on the corrected date."""
    try:
        resolve_open_period_for_date(db, original)
    except (ConflictError, ValidationDomainError):
        return fallback
    return original


def update_expense(
    db: Session,
    expense_id: uuid.UUID,
    payload: ExpenseUpdateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> ExpenseOut:
    """Edit a posted expense.

    Descriptive-only changes are saved in place. Changes to vendor, date, payment account or
    category lines (account / warehouse / amount) reverse the original and post a corrected
    expense linked to it, so posted journals are never modified. The correction keeps the
    original expense's branch.
    """
    _assert_expense_in_scope(db, scope, expense_id, for_write=True)
    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    exp = _lock_expense(db, expense_id)
    if exp.status != ExpenseStatus.POSTED.value:
        raise ConflictError(
            f"Expense {exp.expense_number} is reversed and can no longer be edited"
        )

    vendor, payee_name = _resolve_payee(db, payload)
    new_date = payload.expense_date or exp.expense_date
    new_pay_acc = payload.payment_account_id or exp.payment_account_id
    old_sig = _financial_signature(
        exp.vendor_id,
        exp.expense_date,
        exp.payment_account_id,
        [(ln.account_id, ln.location_id, quantize_money(ln.amount)) for ln in exp.lines],
    )
    new_sig = _financial_signature(
        vendor.id if vendor else None,
        new_date,
        new_pay_acc,
        [(ln.account_id, ln.location_id, quantize_money(ln.amount)) for ln in payload.lines],
    )
    notes = _clean_notes(payload.notes)

    if old_sig == new_sig:
        before = {
            "payee_name": exp.payee_name,
            "payment_method": exp.payment_method,
            "reference_number": exp.reference_number,
            "notes": exp.notes,
        }
        exp.payee_name = payee_name
        exp.payment_method = payload.payment_method.value
        exp.reference_number = (
            payload.reference_number.strip() if payload.reference_number else None
        )
        exp.notes = notes
        for ln, line_in in zip(exp.lines, payload.lines, strict=True):
            ln.description = _line_description(line_in.description, notes, ln.account.name)
        after = {
            "payee_name": exp.payee_name,
            "payment_method": exp.payment_method,
            "reference_number": exp.reference_number,
            "notes": exp.notes,
        }
        record_audit(
            db,
            actor_id=actor_id,
            action="expense.update_details",
            entity_type="expense",
            entity_id=str(exp.id),
            details={"expense_number": exp.expense_number, "before": before, "after": after},
        )
        db.commit()
        return get_expense(db, exp.id, scope=scope)

    # The old money comes back first: a cash drawer never goes below zero, not even in between.
    lock_accounts(
        db,
        [
            exp.payment_account_id,
            new_pay_acc,
            # A closed drawer gives the money back through the safe.
            db.scalar(select(Branch.safe_account_id).where(Branch.id == exp.branch_id)),
            *(ln.account_id for ln in exp.lines),
            *(ln.account_id for ln in payload.lines),
        ],
    )
    new_number = _next_expense_number(db)
    reason = f"Edited: replaced by {new_number}"
    if payload.edit_reason and payload.edit_reason.strip():
        reason += f" ({payload.edit_reason.strip()})"
    _reverse_locked(
        db,
        exp,
        reason=reason,
        reversal_date=_reversal_date_for(db, exp.expense_date, new_date),
        actor_id=actor_id,
    )
    corrected = _post_expense(
        db,
        payload.model_copy(update={"expense_date": new_date, "payment_account_id": new_pay_acc}),
        actor_id=actor_id,
        scope=scope,
        replaces=exp,
        expense_number=new_number,
    )
    exp.replaced_by_expense_id = corrected.id
    # Uploaded invoice images follow the live expense.
    for att in db.scalars(
        select(DocumentAttachment).where(
            DocumentAttachment.entity_type == AttachmentEntityType.EXPENSE.value,
            DocumentAttachment.entity_id == exp.id,
        )
    ):
        att.entity_id = corrected.id
        att.document_number = corrected.expense_number
    record_audit(
        db,
        actor_id=actor_id,
        action="expense.edit_replace",
        entity_type="expense",
        entity_id=str(exp.id),
        details={
            "expense_number": exp.expense_number,
            "replaced_by": corrected.expense_number,
            "old_total": str(exp.total_amount),
            "new_total": str(corrected.total_amount),
            "reason": payload.edit_reason,
        },
    )
    corrected_id = corrected.id
    db.commit()
    return get_expense(db, corrected_id, scope=scope)


# ─────────────────────────────────────────────────────────────────────────────
# Purchase Returns (Stock deduction + Serial RETURNED_TO_VENDOR + AP/GRNI GL)
# ─────────────────────────────────────────────────────────────────────────────


def _to_return_out(
    ret: PurchaseReturn,
    users: dict[uuid.UUID, str],
    codes: dict[uuid.UUID, str],
    batches: dict[uuid.UUID, list[BatchQuantityOut]],
) -> PurchaseReturnOut:
    return PurchaseReturnOut(
        id=ret.id,
        branch_id=ret.branch_id,
        branch_code=codes.get(ret.branch_id, ""),
        return_number=ret.return_number,
        vendor_id=ret.vendor_id,
        vendor_name=ret.vendor.name,
        purchase_order_id=ret.purchase_order_id,
        po_number=ret.purchase_order.po_number if ret.purchase_order else None,
        vendor_bill_id=ret.vendor_bill_id,
        bill_number=ret.vendor_bill.bill_number if ret.vendor_bill else None,
        location_id=ret.location_id,
        location_code=ret.location.code,
        return_date=ret.return_date,
        reason=ret.reason,
        total_amount=ret.total_amount,
        status=ret.status,
        journal_entry_id=ret.journal_entry_id,
        reversal_journal_entry_id=ret.reversal_journal_entry_id,
        reversed_by=ret.reversed_by,
        reversed_at=ret.reversed_at,
        reversal_reason=ret.reversal_reason,
        created_by=ret.created_by,
        created_by_username=users.get(ret.created_by, "unknown"),
        created_at=ret.created_at,
        lines=[
            PurchaseReturnLineOut(
                id=ln.id,
                line_no=ln.line_no,
                item_id=ln.item_id,
                item_sku=ln.item.sku,
                item_name=ln.item.name,
                po_receipt_line_id=ln.po_receipt_line_id,
                vendor_bill_line_id=ln.vendor_bill_line_id,
                stock_movement_id=ln.stock_movement_id,
                unit_of_measure=ln.item.unit_of_measure,
                quantity=ln.quantity,
                return_unit_cost=ln.return_unit_cost,
                inventory_unit_cost=ln.inventory_unit_cost,
                line_total=ln.line_total,
                entry=price_out(ln),
                credit_target=ln.credit_target,
                serial_numbers=list(ln.serial_numbers or []),
                batches=batches.get(ln.stock_movement_id, []),
            )
            for ln in ret.lines
        ],
    )


def _assert_return_in_scope(
    db: Session, scope: BranchScope, return_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for purchase returns outside the scope; mutations act only in the return's branch."""
    branch_id = db.scalar(select(PurchaseReturn.branch_id).where(PurchaseReturn.id == return_id))
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Purchase return not found"
    )


def get_purchase_return(
    db: Session, return_id: uuid.UUID, *, scope: BranchScope | None = None
) -> PurchaseReturnOut:
    """One purchase return; with a scope (API reads) another branch's return is 404."""
    if scope is not None:
        _assert_return_in_scope(db, scope, return_id, for_write=False)
    ret = db.scalar(
        select(PurchaseReturn)
        .options(
            selectinload(PurchaseReturn.vendor),
            selectinload(PurchaseReturn.purchase_order),
            selectinload(PurchaseReturn.vendor_bill),
            selectinload(PurchaseReturn.location),
            selectinload(PurchaseReturn.lines).selectinload(PurchaseReturnLine.item),
        )
        .where(PurchaseReturn.id == return_id)
    )
    if ret is None:
        raise NotFoundError("Purchase return not found")
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    batches = batch_service.describe_movements(db, (ln.stock_movement_id for ln in ret.lines))
    return _to_return_out(ret, users, branch_codes(db), batches)


def list_purchase_returns(
    db: Session, *, vendor_id: uuid.UUID | None = None, scope: BranchScope
) -> list[PurchaseReturnOut]:
    stmt = (
        select(PurchaseReturn)
        .options(
            selectinload(PurchaseReturn.vendor),
            selectinload(PurchaseReturn.purchase_order),
            selectinload(PurchaseReturn.vendor_bill),
            selectinload(PurchaseReturn.location),
            selectinload(PurchaseReturn.lines).selectinload(PurchaseReturnLine.item),
        )
        .order_by(PurchaseReturn.return_date.desc(), PurchaseReturn.created_at.desc())
    )
    stmt = scope.filter(stmt, PurchaseReturn.branch_id)
    if vendor_id is not None:
        stmt = stmt.where(PurchaseReturn.vendor_id == vendor_id)
    rows = db.scalars(stmt).all()
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    codes = branch_codes(db)
    batches = batch_service.describe_movements(
        db, (ln.stock_movement_id for r in rows for ln in r.lines)
    )
    return [_to_return_out(r, users, codes, batches) for r in rows]


def _bill_line_item_id(db: Session, bl: VendorBillLine) -> uuid.UUID | None:
    if bl.item_id is not None:
        return bl.item_id
    if bl.po_receipt_line_id is not None:
        rl = db.get(PurchaseOrderReceiptLine, bl.po_receipt_line_id)
        return rl.item_id if rl is not None else None
    if bl.po_item_id is not None:
        pi = db.get(PurchaseOrderItem, bl.po_item_id)
        return pi.item_id if pi is not None else None
    return None


def _match_bill_lines(
    db: Session,
    bill: VendorBill,
    *,
    item: InventoryItem,
    rl_id: uuid.UUID | None,
) -> tuple[list[VendorBillLine], uuid.UUID | None]:
    """Bill lines a returned item can be credited against (and their receipt line)."""
    if rl_id is not None:
        rl = db.get(PurchaseOrderReceiptLine, rl_id)
        candidates = [bl for bl in bill.lines if bl.po_receipt_line_id == rl_id] or [
            bl
            for bl in bill.lines
            if rl is not None and bl.po_item_id is not None and bl.po_item_id == rl.po_item_id
        ]
    else:
        candidates = [bl for bl in bill.lines if _bill_line_item_id(db, bl) == item.id]
    if not candidates:
        raise ValidationDomainError(
            f"Bill '{bill.bill_number}' has no line for '{item.sku}' to credit"
        )
    if rl_id is None:
        rl_ids = {bl.po_receipt_line_id for bl in candidates if bl.po_receipt_line_id}
        if len(rl_ids) > 1:
            raise ValidationDomainError(
                f"Bill '{bill.bill_number}' has several receipt lines for '{item.sku}'; "
                "specify po_receipt_line_id"
            )
        return candidates, next(iter(rl_ids), None)
    return candidates, None


def _choose_bill_line(
    db: Session,
    bill: VendorBill,
    candidates: list[VendorBillLine],
    *,
    item: InventoryItem,
    quantity: Decimal,
    pending: list[PurchaseReturnLine],
) -> tuple[VendorBillLine, Decimal, list[ReturnedPart]]:
    """The first bill line with enough left to return, what was returned on it, and how.

    ``pending`` are the lines of the return being made. Returns from before phase 33 may not
    name their bill line: they count against the item's only line, or else against the total
    billed for the item.
    """
    earlier: list[tuple[uuid.UUID | None, ReturnedPart]] = [
        (line_id, ReturnedPart(qty, credit, typed))
        for line_id, qty, credit, typed in db.execute(
            select(
                PurchaseReturnLine.vendor_bill_line_id,
                PurchaseReturnLine.quantity,
                PurchaseReturnLine.line_total,
                PurchaseReturnLine.price_typed,
            )
            .join(PurchaseReturn, PurchaseReturn.id == PurchaseReturnLine.purchase_return_id)
            .where(
                PurchaseReturn.vendor_bill_id == bill.id,
                PurchaseReturn.status == PurchaseReturnStatus.POSTED.value,
                PurchaseReturnLine.item_id == item.id,
            )
        ).tuples()
    ]
    earlier += [
        (ln.vendor_bill_line_id, ReturnedPart(ln.quantity, ln.line_total, ln.price_typed))
        for ln in pending
        if ln.item_id == item.id
    ]
    item_lines = [bl for bl in bill.lines if _bill_line_item_id(db, bl) == item.id]
    only_line_id = item_lines[0].id if len(item_lines) == 1 else None
    left_in_total = sum((bl.quantity for bl in item_lines), Decimal("0")) - sum(
        (part.quantity for _line_id, part in earlier), Decimal("0")
    )

    most_left = Decimal("0")
    for line in candidates:
        parts = [part for line_id, part in earlier if (line_id or only_line_id) == line.id]
        returned = sum((part.quantity for part in parts), Decimal("0"))
        left = min(line.quantity - returned, left_in_total)
        if quantity <= left:
            return line, returned, parts
        most_left = max(most_left, left)
    if most_left <= Decimal("0"):
        raise ConflictError(
            f"Everything billed of '{item.sku}' on '{bill.bill_number}' was returned already"
        )
    split = "; split the return" if left_in_total > most_left else ""
    raise ConflictError(
        f"Only {most_left.normalize():f} of '{item.sku}' left on this bill line{split}"
    )


def _receipt_batches(
    db: Session, rl: PurchaseOrderReceiptLine, pending: list[PurchaseReturnLine]
) -> tuple[dict[uuid.UUID, Decimal] | None, set[uuid.UUID]]:
    """What can still go back of each batch of a receipt line, and which of these batches got
    goods of the line later, by "Move between batches". None = any batch: the receipt is older
    than the batch tracking, or tracking was off in between."""
    if rl.stock_movement_id is None:
        return None, set()
    received = batch_service.parts_of_movements(db, [rl.stock_movement_id])
    movement = db.get(StockMovement, rl.stock_movement_id)
    if not received or movement is None or batch_service.restarted_since(db, movement):
        return None, set()
    earlier = [
        *db.scalars(
            select(PurchaseReturnLine.stock_movement_id)
            .join(PurchaseReturn, PurchaseReturn.id == PurchaseReturnLine.purchase_return_id)
            .where(
                PurchaseReturnLine.po_receipt_line_id == rl.id,
                PurchaseReturn.status != PurchaseReturnStatus.REVERSED.value,
            )
        ),
        *(ln.stock_movement_id for ln in pending if ln.po_receipt_line_id == rl.id),
    ]
    back = batch_service.parts_of_movements(db, earlier)
    held, gained = batch_service.follow_moves(
        db,
        rl.item,
        {part.batch_id: part.quantity for part in received[rl.stock_movement_id]},
        since=movement.created_at,
        branch_id=movement.branch_id,
    )
    limits = remaining(
        (Part(batch_id, quantity) for batch_id, quantity in held.items()),
        (part for parts in back.values() for part in parts),
    )
    return limits, gained


def _infer_receipt_line(
    db: Session,
    po: PurchaseOrder,
    *,
    item: InventoryItem,
    quantity: Decimal,
    chosen: list[Part] | None,
    location_id: uuid.UUID,
    pending: list[PurchaseReturnLine],
) -> uuid.UUID | None:
    """Pick the oldest receipt line of ``po`` for ``item`` that can absorb the return; for goods
    in batches the oldest one whose batches fit, if there is one. When the user chose a batch
    that several fit because goods were moved into it, nobody knows whose price applies: then the
    user says. Without a choice the oldest one gives back its own share."""
    first: uuid.UUID | None = None
    fitting: list[uuid.UUID] = []
    unclear = False
    here = (
        batch_service.batch_stock(db, location_id, [item.id]).get(item.id, {})
        if item.tracks_batches
        else {}
    )
    for rl in db.scalars(
        select(PurchaseOrderReceiptLine)
        .join(PurchaseOrderReceipt, PurchaseOrderReceipt.id == PurchaseOrderReceiptLine.receipt_id)
        .where(
            PurchaseOrderReceipt.purchase_order_id == po.id,
            PurchaseOrderReceiptLine.item_id == item.id,
        )
        .order_by(PurchaseOrderReceipt.receipt_date.asc(), PurchaseOrderReceipt.created_at.asc())
    ).all():
        if rl.quantity_received - rl.quantity_returned - rl.quantity_billed < quantity:
            continue
        if not item.tracks_batches:
            return rl.id
        limits, gained = _receipt_batches(db, rl, pending)
        if limits is None:
            fits = True
        elif chosen is not None:
            fits = all(p.quantity <= limits.get(p.batch_id, Decimal("0")) for p in chosen)
        else:
            left = (min(q, here[b].quantity) for b, q in limits.items() if b in here)
            fits = sum(left, Decimal("0")) >= quantity
        if fits:
            fitting.append(rl.id)
            unclear = unclear or any(p.batch_id in gained for p in chosen or ())
        first = first or rl.id
    if unclear and len(fitting) > 1:
        raise ValidationDomainError(
            f"Goods of '{item.sku}' were moved between batches, so they can be from several "
            f"receipts of {po.po_number}. Choose the delivery (receipt line) they came with"
        )
    return fitting[0] if fitting else first


def create_purchase_return(
    db: Session,
    payload: PurchaseReturnCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
) -> PurchaseReturnOut:
    """Return goods to a vendor from the active write branch. The PO, bill and receipt lines
    it returns against, and the return location, must all belong to that branch."""
    doc_branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(doc_branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="purchase_return_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return PurchaseReturnOut.model_validate(cached)

    vendor = _resolve_vendor(db, payload.vendor_id)
    po: PurchaseOrder | None = None
    if payload.purchase_order_id is not None:
        po = db.get(PurchaseOrder, payload.purchase_order_id)
        if po is None:
            raise NotFoundError("Purchase order not found")
        assert_document_in_branch(
            scope, po.branch_id, doc_branch_id, not_found="Purchase order not found",
            label=f"Purchase order {po.po_number}",
        )
        if po.vendor_id != vendor.id:
            raise ValidationDomainError("PO belongs to a different vendor")

    bill: VendorBill | None = None
    if payload.vendor_bill_id is not None:
        bill = db.scalar(
            select(VendorBill)
            .where(VendorBill.id == payload.vendor_bill_id)
            .with_for_update()
        )
        if bill is None:
            raise NotFoundError("Vendor bill not found")
        assert_document_in_branch(
            scope, bill.branch_id, doc_branch_id, not_found="Vendor bill not found",
            label=f"Vendor bill '{bill.bill_number}'",
        )
        if bill.vendor_id != vendor.id:
            raise ValidationDomainError("Vendor bill belongs to a different vendor")
        if bill.status not in {
            VendorBillStatus.POSTED.value,
            VendorBillStatus.PARTIALLY_PAID.value,
        }:
            raise ConflictError(
                f"Cannot apply purchase return credit to bill '{bill.bill_number}' "
                f"with status '{bill.status}'"
            )

    if payload.location_id is not None:
        loc = assert_location_in_scope(
            db, scope, payload.location_id, for_write=True, message="Return location not found"
        )
    elif po is not None:
        loc = assert_location_in_scope(
            db,
            scope,
            po.destination_location_id,
            for_write=True,
            message="Return location not found",
        )
    else:
        loc = default_location_for_branch(db, doc_branch_id)

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ap_acc_id = acc_defaults["ap"]
    grni_acc_id = acc_defaults["grni"]
    ppv_acc_id = acc_defaults["ppv"]
    assert ap_acc_id and grni_acc_id and ppv_acc_id

    # Lock balances deterministically by item_id
    item_ids = sorted({ln.item_id for ln in payload.lines}, key=str)
    items_by_id: dict[uuid.UUID, InventoryItem] = {}
    hold_items(db, item_ids)
    for iid in item_ids:
        item = db.get(InventoryItem, iid)
        if item is None:
            raise NotFoundError(f"Inventory item {iid} not found")
        if item.item_type == ItemType.SERVICE.value:
            raise ValidationDomainError(
                f"Service item '{item.sku}' cannot be returned through physical purchase return"
            )
        lock_or_create_balance(db, item_id=item.id, location_id=loc.id)
        items_by_id[iid] = item
    lock_item_costs(db, item_ids)

    sys_settings = get_system_settings(db)
    return_number = next_sequence_codes(db, prefix=sys_settings.purchase_return_prefix, count=1)[0]
    ret_id = uuid.uuid4()
    ret_date = payload.return_date or date.today()

    je_lines: list[JournalLineInput] = []
    ret_lines: list[PurchaseReturnLine] = []
    created_movements = []
    total_ap_credit = Decimal("0")
    total_return_amount = Decimal("0")

    can_price_ap = actor_role is None or has_permission(actor_role, "payables:post")

    # Lines with chosen batches first, so that an automatic line cannot take their batch.
    for idx, ln_in in sorted(
        enumerate(payload.lines, start=1), key=lambda numbered: numbered[1].batches is None
    ):
        item = items_by_id[ln_in.item_id]

        rl_id = ln_in.po_receipt_line_id
        bill_line: VendorBillLine | None = None
        candidates: list[VendorBillLine] = []
        if bill is not None:
            candidates, inferred_rl_id = _match_bill_lines(db, bill, item=item, rl_id=rl_id)
            rl_id = rl_id or inferred_rl_id
        # A pack unit of the documents being returned keeps the factor used there.
        source_rl = db.get(PurchaseOrderReceiptLine, rl_id) if rl_id is not None else None
        source_po_item: PurchaseOrderItem | None = None
        if source_rl is not None:
            source_po_item = db.get(PurchaseOrderItem, source_rl.po_item_id)
        elif po is not None:
            source_po_item = db.scalar(
                select(PurchaseOrderItem).where(
                    PurchaseOrderItem.purchase_order_id == po.id,
                    PurchaseOrderItem.item_id == item.id,
                )
            )
        sources = [snapshot_of(x) for x in (*candidates, source_rl, source_po_item)]
        entered = resolve_quantity(
            db, item, quantity=ln_in.quantity, entry=ln_in.entry, sources=sources
        )
        quantity = entered.quantity
        chosen = batch_service.chosen_parts(db, item, ln_in.batches, entered)
        returned_before = Decimal("0")
        earlier: list[ReturnedPart] = []
        if bill is not None:
            bill_line, returned_before, earlier = _choose_bill_line(
                db, bill, candidates, item=item, quantity=quantity, pending=ret_lines
            )
        if bill is None and rl_id is None and po is not None:
            rl_id = _infer_receipt_line(
                db,
                po,
                item=item,
                quantity=quantity,
                chosen=chosen,
                location_id=loc.id,
                pending=ret_lines,
            )

        rl: PurchaseOrderReceiptLine | None = None
        po_item: PurchaseOrderItem | None = None
        if rl_id is not None:
            # Read again under the lock: the line was already loaded to find its pack unit.
            db.flush()
            rl = db.scalar(
                select(PurchaseOrderReceiptLine)
                .options(selectinload(PurchaseOrderReceiptLine.receipt))
                .where(PurchaseOrderReceiptLine.id == rl_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if rl is None:
                raise NotFoundError(f"Receipt line {rl_id} not found")
            assert_document_in_branch(
                scope,
                rl.receipt.branch_id,
                doc_branch_id,
                not_found=f"Receipt line {rl_id} not found",
                label=f"Receipt '{rl.receipt.receipt_number}'",
            )
            if rl.item_id != item.id:
                raise ValidationDomainError(f"Receipt line does not match item '{item.sku}'")
            rl_po = db.get(PurchaseOrder, rl.receipt.purchase_order_id)
            if rl_po is None or rl_po.vendor_id != vendor.id:
                raise ValidationDomainError(
                    f"Receipt line for '{item.sku}' belongs to a different vendor"
                )
            if po is not None and rl_po.id != po.id:
                raise ValidationDomainError(
                    f"Receipt line for '{item.sku}' belongs to a different purchase order"
                )
            returnable = max(Decimal("0"), rl.quantity_received - rl.quantity_returned)
            if quantity > returnable:
                raise ConflictError(
                    f"Cannot return {quantity} of '{item.sku}': "
                    f"only {returnable} returnable on receipt line"
                )
            po_item = db.scalar(
                select(PurchaseOrderItem)
                .where(PurchaseOrderItem.id == rl.po_item_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )

        inv_unit_cost = get_warehouse_unit_cost(db, item=item, location_id=loc.id)
        billed_qty_released = Decimal("0")
        if bill is not None:
            # Credit against a posted bill: valued at the billed price, never client input.
            assert bill_line is not None
            credit_target = "ap"
            derived_cost = bill_line.unit_price
            if rl is not None:
                if quantity > rl.quantity_billed:
                    raise ConflictError(
                        f"Only {rl.quantity_billed} billed unit(s) of '{item.sku}' on this "
                        "receipt line can be credited against the bill"
                    )
                billed_qty_released = quantity
        elif rl is not None:
            avail_unbilled = max(
                Decimal("0"), rl.quantity_received - rl.quantity_returned - rl.quantity_billed
            )
            if avail_unbilled >= quantity:
                credit_target = "grni"
                derived_cost = rl.unit_cost
            elif avail_unbilled == Decimal("0"):
                raise ValidationDomainError(
                    f"'{item.sku}' on this receipt line is already billed; select the vendor "
                    "bill to credit (vendor_bill_id)"
                )
            else:
                raise ConflictError(
                    f"Receipt line '{item.sku}' has {avail_unbilled} unbilled and "
                    f"{rl.quantity_billed} billed; "
                    "split into unbilled vs billed purchase returns."
                )
        else:
            # Unreferenced vendor credit: changes AP without a source document.
            if not can_price_ap:
                raise ForbiddenError(
                    "A purchase return not linked to a PO receipt or vendor bill credits "
                    "Accounts Payable directly and requires payables:post"
                )
            credit_target = "ap"
            derived_cost = inv_unit_cost

        priced = with_price(
            entered,
            None,
            default_base_price=derived_cost,
            sources=[snapshot_of(bill_line if bill is not None else rl), *sources],
        )
        if bill_line is not None:
            # The credit is the returned share of the billed total, so cartons returned piece
            # by piece add up to the bill.
            credit = return_credit(
                total=bill_line.line_total,
                quantity=bill_line.quantity,
                returned_before=returned_before,
                returning=quantity,
                earlier=earlier,
            )
        else:
            credit = priced.gross
        price_typed = False
        typed_price = ln_in.entry.price if ln_in.entry is not None else ln_in.return_unit_cost
        if typed_price is not None:
            typed = with_price(entered, typed_price, default_base_price=derived_cost)
            unchanged = typed.unit_price == priced.unit_price and (
                credit_target == "grni" or typed.entered_price == priced.entered_price
            )
            if not unchanged:
                if credit_target == "grni":
                    raise ValidationDomainError(
                        "Unbilled returns clear GRNI at the receipt cost; "
                        "the credit price cannot be changed"
                    )
                if not can_price_ap:
                    raise ForbiddenError(
                        "Overriding the purchase return credit price requires payables:post"
                    )
                priced, credit = typed, typed.gross
                price_typed = bill_line is not None and is_typed_credit(
                    credit,
                    total=bill_line.line_total,
                    quantity=bill_line.quantity,
                    returning=quantity,
                )
        ret_unit_cost = priced.unit_price
        # GRNI was credited at base quantity x receipt cost and is cleared the same way.
        clear_target_val = (
            quantize_money(quantity * ret_unit_cost) if credit_target == "grni" else credit
        )

        inv_val = quantize_money(quantity * inv_unit_cost)
        line_total = clear_target_val
        total_return_amount += line_total
        if credit_target == "ap":
            total_ap_credit += clear_target_val

        picked_serials = pick_in_stock_serials_for_location(
            db,
            item=item,
            location=loc,
            quantity=quantity,
            requested_serials=ln_in.serial_numbers,
        )
        serial_strs = [su.serial_number for su in picked_serials]
        batches = batch_service.plan_out(
            db,
            location_id=loc.id,
            demands=[
                batch_service.Demand(
                    key=idx,
                    item=item,
                    quantity=quantity,
                    chosen=chosen,
                    expired=batch_service.Expired.ALSO,
                    limits=(
                        _receipt_batches(db, rl, ret_lines)[0]
                        if rl is not None and item.tracks_batches
                        else None
                    ),
                )
            ],
        ).get(idx)

        movement = apply_stock_movement(
            db,
            item=item,
            location_id=loc.id,
            quantity_delta=-quantity,
            movement_type=MovementType.PURCHASE_RETURN_OUT,
            performed_by=actor_id,
            source_location_id=loc.id,
            reference_type=MovementReferenceType.PURCHASE_RETURN,
            reference_id=return_number,
            unit_cost=inv_unit_cost,
            total_cost=inv_val,
            reason=payload.reason.strip(),
            lock_already_held=True,
            batches=batches,
        )
        db.flush()
        created_movements.append(movement)

        for su in picked_serials:
            su.status = SerialStatus.RETURNED_TO_VENDOR.value
            su.current_location_id = None
            su.notes = f"Returned via {return_number}: {payload.reason.strip()}"

        if rl is not None:
            rl.quantity_returned += quantity
            # Returned billed units are no longer "billed & held": release them so the
            # remaining unbilled quantity matches the GRNI still outstanding.
            rl.quantity_billed -= billed_qty_released
        if po_item is not None:
            po_item.quantity_returned += quantity
            po_item.quantity_billed = max(
                Decimal("0"), po_item.quantity_billed - billed_qty_released
            )

        ret_lines.append(
            PurchaseReturnLine(
                line_no=idx,
                item_id=item.id,
                po_receipt_line_id=rl.id if rl else None,
                vendor_bill_line_id=bill_line.id if bill_line is not None else None,
                stock_movement_id=movement.id,
                quantity=quantity,
                return_unit_cost=ret_unit_cost,
                **priced.columns("entered_unit_price"),
                inventory_unit_cost=inv_unit_cost,
                line_total=line_total,
                price_typed=price_typed,
                billed_qty_released=billed_qty_released,
                credit_target=credit_target,
                serial_numbers=serial_strs,
            )
        )

        # GL posting lines for this returned SKU
        inv_acc_id = (
            item.inventory_account_id
            or loc.inventory_account_id
            or acc_defaults["inventory"]
        )
        assert inv_acc_id is not None
        debit_acc = ap_acc_id if credit_target == "ap" else grni_acc_id
        if clear_target_val > Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=debit_acc,
                    debit=clear_target_val,
                    credit=Decimal("0"),
                    recipient_id=vendor.id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=(
                        f"Return credit ({credit_target.upper()}) "
                        f"{item.sku} on {return_number}"
                    ),
                )
            )
        if inv_val > Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=inv_acc_id,
                    debit=Decimal("0"),
                    credit=inv_val,
                    recipient_id=vendor.id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Deduct inventory on {return_number} ({item.sku})",
                )
            )
        ppv = quantize_money(inv_val - clear_target_val)
        if ppv != Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=ppv_acc_id,
                    debit=ppv if ppv > 0 else Decimal("0"),
                    credit=abs(ppv) if ppv < 0 else Decimal("0"),
                    recipient_id=vendor.id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Return price variance on {return_number} ({item.sku})",
                )
            )

    if bill is not None:
        bill_remaining = max(Decimal("0"), bill.total - bill.amount_paid - bill.amount_credited)
        if total_ap_credit > bill_remaining:
            raise ConflictError(
                f"Purchase return credit {total_ap_credit} exceeds remaining unpaid "
                f"bill balance {bill_remaining} on '{bill.bill_number}'"
            )
        bill.amount_credited = quantize_money(bill.amount_credited + total_ap_credit)
        if (bill.amount_paid + bill.amount_credited) >= bill.total:
            bill.status = VendorBillStatus.PAID.value

    je_id: uuid.UUID | None = None
    if je_lines:
        je = create_and_post_journal_entry(
            db,
            entry_date=ret_date,
            memo=f"Purchase Return {return_number} to {vendor.name}: {payload.reason.strip()}",
            lines=je_lines,
            source_type=JournalSourceType.PURCHASE_RETURN,
            source_id=str(ret_id),
            source_reference=return_number,
            actor_id=actor_id,
            branch_id=doc_branch_id,
            commit=False,
        )
        je_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je_id

    ret = PurchaseReturn(
        branch_id=doc_branch_id,
        id=ret_id,
        return_number=return_number,
        vendor_id=vendor.id,
        purchase_order_id=po.id if po else None,
        vendor_bill_id=bill.id if bill else None,
        location_id=loc.id,
        return_date=ret_date,
        reason=payload.reason.strip(),
        total_amount=quantize_money(total_return_amount),
        status=PurchaseReturnStatus.POSTED.value,
        journal_entry_id=je_id,
        created_by=actor_id,
        lines=ret_lines,
    )
    db.add(ret)
    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_return.create",
        entity_type="purchase_return",
        entity_id=str(ret_id),
        details={
            "return_number": return_number,
            "vendor_id": str(vendor.id),
            "total_amount": str(ret.total_amount),
        },
    )
    db.flush()
    db.expire_all()
    out = get_purchase_return(db, ret_id, scope=scope)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="purchase_return_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return out


def reverse_purchase_return(
    db: Session,
    return_id: uuid.UUID,
    payload: PurchaseReturnReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
) -> PurchaseReturnOut:
    _assert_return_in_scope(db, scope, return_id, for_write=True)
    ret = db.scalar(
        select(PurchaseReturn)
        .options(selectinload(PurchaseReturn.lines).selectinload(PurchaseReturnLine.item))
        .where(PurchaseReturn.id == return_id)
        .with_for_update(of=PurchaseReturn)
    )
    if ret is None:
        raise NotFoundError("Purchase return not found")
    if ret.status == PurchaseReturnStatus.REVERSED.value:
        raise ConflictError("Purchase return is already reversed")
    if (
        actor_role is not None
        and any(ln.credit_target == "ap" for ln in ret.lines)
        and not has_permission(actor_role, "payables:post")
    ):
        raise ForbiddenError(
            "Reversing a purchase return that credited Accounts Payable requires payables:post"
        )

    loc = db.get(Location, ret.location_id)
    assert loc is not None

    bill: VendorBill | None = None
    if ret.vendor_bill_id is not None:
        bill = db.scalar(
            select(VendorBill)
            .where(VendorBill.id == ret.vendor_bill_id)
            .with_for_update()
        )

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ap_acc_id = acc_defaults["ap"]
    grni_acc_id = acc_defaults["grni"]
    ppv_acc_id = acc_defaults["ppv"]
    assert ap_acc_id and grni_acc_id and ppv_acc_id

    rev_je_lines: list[JournalLineInput] = []
    # Cost differences of goods that arrive for stock below zero; posted in the same journal.
    settlement_lines: list[JournalLineInput] = []
    total_ap_restore = Decimal("0")

    # One order for all documents (by item), so that two of them cannot wait for each other.
    for item_id in sorted({ln.item_id for ln in ret.lines}, key=str):
        lock_or_create_balance(db, item_id=item_id, location_id=loc.id)
    lock_item_costs(db, (ln.item_id for ln in ret.lines))
    restored: list[StockMovement] = []

    for ln in ret.lines:
        item = ln.item
        update_weighted_average_cost(
            db,
            item=item,
            added_qty=ln.quantity,
            incoming_unit_cost=ln.inventory_unit_cost,
            location_id=loc.id,
        )
        inv_val = quantize_money(ln.quantity * ln.inventory_unit_cost)
        mv = apply_stock_movement(
            db,
            item=item,
            location_id=loc.id,
            quantity_delta=ln.quantity,
            movement_type=MovementType.REVERSAL,
            performed_by=actor_id,
            dest_location_id=loc.id,
            reference_type=MovementReferenceType.REVERSAL,
            reference_id=ret.return_number,
            reversed_movement_id=ln.stock_movement_id,
            unit_cost=ln.inventory_unit_cost,
            total_cost=inv_val,
            reason=f"Reverse return {ret.return_number}: {payload.reason.strip()}",
            lock_already_held=True,
            settlement_lines=settlement_lines,
        )

        if ln.serial_numbers:
            returned_sus = list(
                db.scalars(
                    select(SerialUnit)
                    .where(SerialUnit.serial_number.in_(list(ln.serial_numbers)))
                    .with_for_update()
                ).all()
            )
            for su in returned_sus:
                if su.status != SerialStatus.RETURNED_TO_VENDOR.value:
                    raise ConflictError(
                        f"Serial '{su.serial_number}' status changed from "
                        "returned_to_vendor and cannot be restored"
                    )
                su.status = SerialStatus.IN_STOCK.value
                su.current_location_id = loc.id
                su.notes = f"Restored from reversed return {ret.return_number}"

        if ln.po_receipt_line_id is not None:
            rl = db.scalar(
                select(PurchaseOrderReceiptLine)
                .where(PurchaseOrderReceiptLine.id == ln.po_receipt_line_id)
                .with_for_update()
            )
            if rl is not None:
                rl.quantity_returned = max(Decimal("0"), rl.quantity_returned - ln.quantity)
                rl.quantity_billed += ln.billed_qty_released
                pi = db.scalar(
                    select(PurchaseOrderItem)
                    .where(PurchaseOrderItem.id == rl.po_item_id)
                    .with_for_update()
                )
                if pi is not None:
                    pi.quantity_returned = max(Decimal("0"), pi.quantity_returned - ln.quantity)
                    pi.quantity_billed += ln.billed_qty_released

        if ln.credit_target == "ap":
            total_ap_restore += ln.line_total
            credit_acc = ap_acc_id
        else:
            credit_acc = grni_acc_id

        inv_acc_id = (
            item.inventory_account_id
            or loc.inventory_account_id
            or acc_defaults["inventory"]
        )
        assert inv_acc_id is not None
        if inv_val > Decimal("0"):
            rev_je_lines.append(
                JournalLineInput(
                    account_id=inv_acc_id,
                    debit=inv_val,
                    credit=Decimal("0"),
                    recipient_id=ret.vendor_id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Restore inventory from reversed return {ret.return_number}",
                )
            )
        if ln.line_total > Decimal("0"):
            rev_je_lines.append(
                JournalLineInput(
                    account_id=credit_acc,
                    debit=Decimal("0"),
                    credit=ln.line_total,
                    recipient_id=ret.vendor_id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=(
                        f"Restore {ln.credit_target.upper()} "
                        f"on reversed return {ret.return_number}"
                    ),
                )
            )
        ppv = quantize_money(inv_val - ln.line_total)
        if ppv != Decimal("0"):
            rev_je_lines.append(
                JournalLineInput(
                    account_id=ppv_acc_id,
                    debit=abs(ppv) if ppv < 0 else Decimal("0"),
                    credit=ppv if ppv > 0 else Decimal("0"),
                    recipient_id=ret.vendor_id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Reverse return PPV on {ret.return_number}",
                )
            )
        restored.append(mv)

    if bill is not None and total_ap_restore > Decimal("0"):
        bill.amount_credited = quantize_money(
            max(Decimal("0"), bill.amount_credited - total_ap_restore)
        )
        settled = bill.amount_paid + bill.amount_credited
        if settled >= bill.total:
            bill.status = VendorBillStatus.PAID.value
        elif settled > Decimal("0"):
            bill.status = VendorBillStatus.PARTIALLY_PAID.value
        else:
            bill.status = VendorBillStatus.POSTED.value

    rev_je_lines.extend(settlement_lines)
    # Without a return journal (goods of no value) only a cost difference is posted.
    if rev_je_lines and (ret.journal_entry_id is not None or settlement_lines):
        rev_je = create_and_post_journal_entry(
            db,
            entry_date=payload.reversal_date or date.today(),
            memo=f"Reverse Purchase Return {ret.return_number}: {payload.reason.strip()}",
            lines=rev_je_lines,
            source_type=JournalSourceType.REVERSAL,
            source_id=str(ret.id),
            source_reference=ret.return_number,
            reversed_entry_id=ret.journal_entry_id,
            actor_id=actor_id,
            branch_id=ret.branch_id,
            commit=False,
        )
        orig_je = (
            db.get(JournalEntry, ret.journal_entry_id) if ret.journal_entry_id else None
        )
        if orig_je is not None:
            orig_je.status = JournalStatus.REVERSED.value
        ret.reversal_journal_entry_id = rev_je.id
        for mv in restored:
            mv.journal_entry_id = rev_je.id

    ret.status = PurchaseReturnStatus.REVERSED.value
    ret.reversed_by = actor_id
    ret.reversed_at = datetime.now(UTC)
    ret.reversal_reason = payload.reason.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_return.reverse",
        entity_type="purchase_return",
        entity_id=str(ret.id),
        details={"return_number": ret.return_number, "reason": ret.reversal_reason},
    )
    db.commit()
    return get_purchase_return(db, ret.id, scope=scope)

