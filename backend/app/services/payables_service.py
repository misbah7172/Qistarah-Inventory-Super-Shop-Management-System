"""Payables service: Vendors AP, Vendor Bills (3-way match), Payments, Reconciliation."""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    ItemType,
    JournalSourceType,
    JournalStatus,
    RecipientType,
    VendorBillStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.models.accounting import Account, JournalEntry
from app.models.auth import User
from app.models.catalogue import InventoryItem
from app.models.payables import (
    PurchaseReturn,
    PurchaseReturnLine,
    VendorBill,
    VendorBillLine,
    VendorPayment,
    VendorPaymentAllocation,
)
from app.models.purchasing import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptLine,
)
from app.models.shipment import Recipient
from app.schemas.accounting import JournalLineInput
from app.schemas.payables import (
    PayablesReconciliationOut,
    VendorBillCreateRequest,
    VendorBillDetailOut,
    VendorBillLineInput,
    VendorBillLineOut,
    VendorBillPostRequest,
    VendorBillReverseRequest,
    VendorBillSummaryOut,
    VendorBillUpdateDraftRequest,
    VendorPaymentAllocationOut,
    VendorPaymentCreateRequest,
    VendorPaymentOut,
    VendorPaymentReverseRequest,
    VendorSummaryOut,
)
from app.schemas.shipment import RecipientOut
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_document_in_branch,
    assert_record_in_scope,
    branch_codes,
)
from app.services.cash_guard import cash_date, reversal_date
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    lock_item_costs,
    lock_or_create_balance,
    quantize_cost,
    sync_item_blended_unit_cost,
)
from app.services.purchasing_service import prebilled_by_po_item, prebilled_outstanding
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.unit_service import (
    KeptUnits,
    LineEntry,
    Snapshot,
    assert_fits,
    hold_item,
    hold_items,
    kept_unit,
    kept_units,
    price_out,
    resolve_entry,
    snapshot_of,
    value_of_part,
    with_price,
)
from app.services.vendor_advance_service import (
    advances_reconciliation,
    auto_apply_po_advances,
    list_bill_applications,
    vendor_open_advances,
)

CONTROL_ACCOUNT_SUBTYPES = frozenset(
    {
        AccountSubtype.INVENTORY.value,
        AccountSubtype.ACCOUNTS_RECEIVABLE.value,
        AccountSubtype.ACCOUNTS_PAYABLE.value,
        AccountSubtype.GRNI.value,
        AccountSubtype.PREPAID_UNRECEIVED.value,
        AccountSubtype.VENDOR_ADVANCE.value,
        AccountSubtype.OPENING_BALANCE_EQUITY.value,
        AccountSubtype.INTERBRANCH_CLEARING.value,
    }
)


def _validate_non_control_account(db: Session, account_id: uuid.UUID) -> Account:
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError(f"Account {account_id} not found")
    if not acc.is_active:
        raise ConflictError(f"Account '{acc.code} - {acc.name}' is inactive")
    if acc.account_subtype in CONTROL_ACCOUNT_SUBTYPES:
        raise ValidationDomainError(
            f"Account '{acc.code} - {acc.name}' is a system control account and cannot be "
            "assigned directly on manual expense or bill lines"
        )
    return acc


def _validate_bank_account(db: Session, account_id: uuid.UUID) -> Account:
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError(f"Payment account {account_id} not found")
    if not acc.is_active:
        raise ConflictError(f"Payment account '{acc.code} - {acc.name}' is inactive")
    if acc.account_subtype != AccountSubtype.CASH_BANK.value:
        raise ValidationDomainError(
            f"Payment account '{acc.code} - {acc.name}' must be a Cash / Bank account"
        )
    return acc


def _resolve_vendor(db: Session, vendor_id: uuid.UUID) -> Recipient:
    vendor = db.get(Recipient, vendor_id)
    if vendor is None:
        raise NotFoundError("Vendor not found")
    if vendor.is_archived:
        raise ConflictError(f"Vendor '{vendor.name}' is archived")
    return vendor


def _compute_bill_balance_due(bill: VendorBill) -> Decimal:
    if bill.status == VendorBillStatus.REVERSED.value:
        return Decimal("0")
    return quantize_money(max(Decimal("0"), bill.total - bill.amount_paid - bill.amount_credited))


def _assert_bill_in_scope(
    db: Session, scope: BranchScope, bill_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for vendor bills outside the scope; mutations act only in the bill's branch."""
    branch_id = db.scalar(select(VendorBill.branch_id).where(VendorBill.id == bill_id))
    assert_record_in_scope(scope, branch_id, for_write=for_write, message="Vendor bill not found")


def _assert_payment_in_scope(
    db: Session, scope: BranchScope, payment_id: uuid.UUID, *, for_write: bool
) -> None:
    branch_id = db.scalar(select(VendorPayment.branch_id).where(VendorPayment.id == payment_id))
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Vendor payment not found"
    )


def _assert_po_in_bill_branch(
    scope: BranchScope, po: PurchaseOrder, branch_id: uuid.UUID
) -> None:
    """A bill may only reference purchase orders (and their receipts) of its own branch."""
    assert_document_in_branch(
        scope, po.branch_id, branch_id, not_found="Purchase order not found",
        label=f"Purchase order {po.po_number}",
    )


def _to_bill_summary(
    bill: VendorBill,
    vendor_name: str,
    po_number: str | None,
    codes: dict[uuid.UUID, str],
) -> VendorBillSummaryOut:
    return VendorBillSummaryOut(
        id=bill.id,
        branch_id=bill.branch_id,
        branch_code=codes.get(bill.branch_id, ""),
        bill_number=bill.bill_number,
        vendor_id=bill.vendor_id,
        vendor_name=vendor_name,
        purchase_order_id=bill.purchase_order_id,
        po_number=po_number,
        vendor_invoice_number=bill.vendor_invoice_number,
        bill_date=bill.bill_date,
        due_date=bill.due_date,
        status=bill.status,
        subtotal=bill.subtotal,
        total=bill.total,
        amount_paid=bill.amount_paid,
        amount_credited=bill.amount_credited,
        balance_due=_compute_bill_balance_due(bill),
        has_discrepancy=bill.has_discrepancy,
        discrepancy_notes=bill.discrepancy_notes,
        journal_entry_id=bill.journal_entry_id,
        created_at=bill.created_at,
    )


def get_vendor_bill_detail(
    db: Session, bill_id: uuid.UUID, *, scope: BranchScope | None = None
) -> VendorBillDetailOut:
    """One bill; with a scope (API reads) a bill of another branch is 404."""
    if scope is not None:
        _assert_bill_in_scope(db, scope, bill_id, for_write=False)
    bill = db.scalar(
        select(VendorBill)
        .options(
            selectinload(VendorBill.vendor),
            selectinload(VendorBill.purchase_order),
            selectinload(VendorBill.lines).selectinload(VendorBillLine.item),
            selectinload(VendorBill.lines).selectinload(VendorBillLine.account),
        )
        .where(VendorBill.id == bill_id)
    )
    if bill is None:
        raise NotFoundError("Vendor bill not found")

    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    summary = _to_bill_summary(
        bill,
        vendor_name=bill.vendor.name,
        po_number=bill.purchase_order.po_number if bill.purchase_order else None,
        codes=branch_codes(db),
    )
    return VendorBillDetailOut(
        **summary.model_dump(),
        discrepancy_approved_by=bill.discrepancy_approved_by,
        discrepancy_override_reason=bill.discrepancy_override_reason,
        reversal_journal_entry_id=bill.reversal_journal_entry_id,
        reversed_by=bill.reversed_by,
        reversed_at=bill.reversed_at,
        reversal_reason=bill.reversal_reason,
        notes=bill.notes,
        created_by=bill.created_by,
        created_by_username=users.get(bill.created_by, "unknown"),
        posted_by=bill.posted_by,
        posted_by_username=users.get(bill.posted_by) if bill.posted_by else None,
        posted_at=bill.posted_at,
        lines=[
            VendorBillLineOut(
                id=ln.id,
                line_no=ln.line_no,
                po_receipt_line_id=ln.po_receipt_line_id,
                po_item_id=ln.po_item_id,
                item_id=ln.item_id,
                item_sku=ln.item.sku if ln.item else None,
                item_name=ln.item.name if ln.item else None,
                unit_of_measure=ln.item.unit_of_measure if ln.item else None,
                account_id=ln.account_id,
                account_code=ln.account.code if ln.account else None,
                account_name=ln.account.name if ln.account else None,
                description=ln.description,
                quantity=ln.quantity,
                unit_price=ln.unit_price,
                line_total=ln.line_total,
                entry=price_out(ln),
                matched_receipt_qty=ln.matched_receipt_qty,
                unreceived_excess_qty=ln.unreceived_excess_qty,
                unreceived_excess_value=ln.unreceived_excess_value,
                qty_discrepancy=ln.qty_discrepancy,
                price_discrepancy=ln.price_discrepancy,
                expected_unit_cost=ln.expected_unit_cost,
                price_variance_amount=ln.price_variance_amount,
                inventory_reval_amount=ln.inventory_reval_amount,
                ppv_amount=ln.ppv_amount,
            )
            for ln in bill.lines
        ],
        advance_applications=list_bill_applications(db, bill.id),
    )


def list_vendors_with_ap(
    db: Session,
    *,
    search: str | None = None,
    include_archived: bool = False,
    scope: BranchScope,
) -> list[VendorSummaryOut]:
    """Vendors are shared master data; their AP/advance figures cover the scope's branches."""
    stmt = (
        select(Recipient)
        .options(selectinload(Recipient.addresses))
        .where(Recipient.recipient_type == RecipientType.VENDOR.value)
        .order_by(Recipient.name.asc())
    )
    if not include_archived:
        stmt = stmt.where(Recipient.is_archived.is_(False))
    vendors = db.scalars(stmt).all()
    if search and search.strip():
        q = search.strip().lower()
        vendors = [
            v
            for v in vendors
            if q in v.name.lower()
            or (v.company_name and q in v.company_name.lower())
            or (v.email and q in v.email.lower())
        ]

    bills = db.scalars(
        scope.filter(
            select(VendorBill).where(
                VendorBill.status.in_(
                    [
                        VendorBillStatus.POSTED.value,
                        VendorBillStatus.PARTIALLY_PAID.value,
                        VendorBillStatus.PAID.value,
                    ]
                )
            ),
            VendorBill.branch_id,
        )
    ).all()
    stats: dict[uuid.UUID, dict[str, Decimal | int]] = {}
    for b in bills:
        s = stats.setdefault(
            b.vendor_id,
            {
                "open_bill_count": 0,
                "total_billed": Decimal("0"),
                "total_paid": Decimal("0"),
                "total_credited": Decimal("0"),
                "open_ap": Decimal("0"),
            },
        )
        s["total_billed"] = Decimal(s["total_billed"]) + b.total
        s["total_paid"] = Decimal(s["total_paid"]) + b.amount_paid
        s["total_credited"] = Decimal(s["total_credited"]) + b.amount_credited
        due = _compute_bill_balance_due(b)
        if due > Decimal("0"):
            s["open_bill_count"] = int(s["open_bill_count"]) + 1
            s["open_ap"] = Decimal(s["open_ap"]) + due

    open_advances = vendor_open_advances(db, scope=scope)
    out: list[VendorSummaryOut] = []
    for v in vendors:
        v_stats = stats.get(v.id)
        out.append(
            VendorSummaryOut(
                recipient=RecipientOut.model_validate(v),
                open_bill_count=int(v_stats["open_bill_count"]) if v_stats else 0,
                total_billed=(
                    quantize_money(Decimal(v_stats["total_billed"]))
                    if v_stats
                    else Decimal("0")
                ),
                total_paid=(
                    quantize_money(Decimal(v_stats["total_paid"]))
                    if v_stats
                    else Decimal("0")
                ),
                total_credited=(
                    quantize_money(Decimal(v_stats["total_credited"]))
                    if v_stats
                    else Decimal("0")
                ),
                open_ap_balance=(
                    quantize_money(Decimal(v_stats["open_ap"]))
                    if v_stats
                    else Decimal("0")
                ),
                open_advance_balance=open_advances.get(v.id, Decimal("0")),
            )
        )
    return out


def list_vendor_bills(
    db: Session,
    *,
    vendor_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    purchase_order_id: uuid.UUID | None = None,
    scope: BranchScope,
) -> list[VendorBillSummaryOut]:
    stmt = (
        select(VendorBill)
        .options(
            selectinload(VendorBill.vendor),
            selectinload(VendorBill.purchase_order),
        )
        .order_by(VendorBill.bill_date.desc(), VendorBill.created_at.desc())
    )
    stmt = scope.filter(stmt, VendorBill.branch_id)
    if vendor_id is not None:
        stmt = stmt.where(VendorBill.vendor_id == vendor_id)
    if status_filter:
        stmt = stmt.where(VendorBill.status == status_filter)
    if purchase_order_id is not None:
        stmt = stmt.where(VendorBill.purchase_order_id == purchase_order_id)

    bills = db.scalars(stmt).all()
    codes = branch_codes(db)
    return [
        _to_bill_summary(
            b,
            vendor_name=b.vendor.name,
            po_number=b.purchase_order.po_number if b.purchase_order else None,
            codes=codes,
        )
        for b in bills
    ]


def _enter_bill_line(
    db: Session,
    item: InventoryItem | None,
    req: VendorBillLineInput,
    sources: Sequence[Snapshot | None] = (),
) -> LineEntry:
    """Quantity and money of a bill line; lines without a pack unit take any quantity."""
    if req.entry is not None:
        if item is None:
            raise ValidationDomainError("A pack unit needs an item on the bill line")
        return resolve_entry(
            db,
            item,
            quantity=None,
            price=None,
            entry=req.entry,
            sources=sources,
            is_purchase=True,
        )
    assert req.quantity is not None and req.unit_price is not None  # checked by the schema
    if item is not None:
        hold_item(db, item)
    assert_fits(req.quantity, what="The quantity")
    base = LineEntry(req.quantity, Decimal("0"), Decimal("0"))
    return with_price(base, req.unit_price, default_base_price=Decimal("0"))


def _excess_value(ln: VendorBillLine) -> Decimal:
    """Money of the quantity billed before receipt, taken from the line total."""
    return value_of_part(
        total=ln.line_total,
        quantity=ln.quantity,
        part=ln.unreceived_excess_qty,
        unit_price=ln.unit_price,
        is_pack=ln.entered_unit_code is not None,
    )


def _matched_bill_line(
    entered: LineEntry, *, matched_qty: Decimal, expected_cost: Decimal, **fields: Any
) -> VendorBillLine:
    """Bill line for a receipt or PO line, with the match flags of the draft preview."""
    ln = VendorBillLine(
        account_id=None,
        quantity=entered.quantity,
        unit_price=entered.unit_price,
        line_total=entered.gross,
        **entered.columns("entered_unit_price"),
        matched_receipt_qty=matched_qty,
        unreceived_excess_qty=entered.quantity - matched_qty,
        qty_discrepancy=entered.quantity > matched_qty,
        price_discrepancy=entered.unit_price != expected_cost,
        expected_unit_cost=expected_cost,
        **fields,
    )
    ln.unreceived_excess_value = _excess_value(ln)
    ln.price_variance_amount = quantize_money(
        ln.line_total - ln.unreceived_excess_value - quantize_money(matched_qty * expected_cost)
    )
    return ln


def _resolve_bill_line_inputs(
    db: Session,
    *,
    vendor_id: uuid.UUID,
    po: PurchaseOrder | None,
    raw_lines: list[VendorBillLineInput],
    branch_id: uuid.UUID,
    scope: BranchScope,
    kept: KeptUnits | None = None,
) -> tuple[list[VendorBillLine], bool, str | None]:
    """Validate and preview bill lines (including 3-way match flags) without posting GL.

    Receipt lines and PO items must belong to the bill's branch (``branch_id``).
    """
    kept = kept or {}
    built_lines: list[VendorBillLine] = []
    any_discrepancy = False
    discrepancy_notes: list[str] = []

    receipt_line_ids = [r.po_receipt_line_id for r in raw_lines if r.po_receipt_line_id]
    po_item_ids = [r.po_item_id for r in raw_lines if r.po_item_id]
    hold_items(
        db,
        [
            *(r.item_id for r in raw_lines if r.item_id),
            *db.scalars(
                select(PurchaseOrderReceiptLine.item_id).where(
                    PurchaseOrderReceiptLine.id.in_(receipt_line_ids)
                )
            ),
            *db.scalars(
                select(PurchaseOrderItem.item_id).where(PurchaseOrderItem.id.in_(po_item_ids))
            ),
        ],
    )
    for idx, req in enumerate(raw_lines, start=1):
        po_receipt_line: PurchaseOrderReceiptLine | None = None
        po_item: PurchaseOrderItem | None = None
        item: InventoryItem | None = None
        acc: Account | None = None
        desc = req.description.strip() if req.description and req.description.strip() else ""

        if req.po_receipt_line_id is not None:
            po_receipt_line = db.scalar(
                select(PurchaseOrderReceiptLine)
                .options(
                    selectinload(PurchaseOrderReceiptLine.receipt).selectinload(
                        PurchaseOrderReceipt.purchase_order
                    ),
                    selectinload(PurchaseOrderReceiptLine.item),
                )
                .where(PurchaseOrderReceiptLine.id == req.po_receipt_line_id)
            )
            if po_receipt_line is None:
                raise NotFoundError(f"PO receipt line {req.po_receipt_line_id} not found")
            assert_document_in_branch(
                scope,
                po_receipt_line.receipt.branch_id,
                branch_id,
                not_found=f"PO receipt line {req.po_receipt_line_id} not found",
                label=f"Receipt '{po_receipt_line.receipt.receipt_number}'",
            )
            line_po = po_receipt_line.receipt.purchase_order
            if line_po.vendor_id != vendor_id:
                raise ValidationDomainError(
                    f"Receipt line '{po_receipt_line.receipt.receipt_number}' "
                    "belongs to another vendor"
                )
            if po is not None and line_po.id != po.id:
                raise ValidationDomainError(
                    f"Receipt line '{po_receipt_line.receipt.receipt_number}' "
                    f"does not belong to PO {po.po_number}"
                )
            po_item = db.get(PurchaseOrderItem, po_receipt_line.po_item_id)
            item = po_receipt_line.item
            entered = _enter_bill_line(
                db,
                item,
                req,
                (
                    kept_unit(kept, item.id, req.entry),
                    snapshot_of(po_receipt_line),
                    snapshot_of(po_item),
                ),
            )
            clean_qty, clean_price = entered.quantity, entered.unit_price
            if not desc:
                desc = f"{item.sku} — {item.name} ({po_receipt_line.receipt.receipt_number})"

            avail_unbilled = max(
                Decimal("0"),
                po_receipt_line.quantity_received
                - po_receipt_line.quantity_returned
                - po_receipt_line.quantity_billed,
            )
            matched_qty = min(clean_qty, avail_unbilled)
            excess_qty = clean_qty - matched_qty
            expected_cost = po_receipt_line.unit_cost
            qty_disc = excess_qty > Decimal("0")
            price_disc = clean_price != expected_cost

            if qty_disc:
                any_discrepancy = True
                discrepancy_notes.append(
                    f"Line {idx} ({item.sku}): billed {clean_qty} exceeds "
                    f"unbilled receipt qty {avail_unbilled}"
                )
            if price_disc:
                any_discrepancy = True
                discrepancy_notes.append(
                    f"Line {idx} ({item.sku}): price {clean_price} differs "
                    f"from receipt cost {expected_cost}"
                )

            built_lines.append(
                _matched_bill_line(
                    entered,
                    matched_qty=matched_qty,
                    expected_cost=expected_cost,
                    line_no=idx,
                    po_receipt_line_id=po_receipt_line.id,
                    po_item_id=po_item.id if po_item else None,
                    item_id=item.id,
                    description=desc,
                )
            )
        elif req.po_item_id is not None:
            po_item = db.scalar(
                select(PurchaseOrderItem)
                .options(
                    selectinload(PurchaseOrderItem.purchase_order),
                    selectinload(PurchaseOrderItem.item),
                )
                .where(PurchaseOrderItem.id == req.po_item_id)
            )
            if po_item is None:
                raise NotFoundError(f"PO item {req.po_item_id} not found")
            assert_document_in_branch(
                scope,
                po_item.purchase_order.branch_id,
                branch_id,
                not_found=f"PO item {req.po_item_id} not found",
                label=f"Purchase order {po_item.purchase_order.po_number}",
            )
            if po_item.purchase_order.vendor_id != vendor_id:
                raise ValidationDomainError("PO item belongs to a different vendor")
            if po is not None and po_item.purchase_order_id != po.id:
                raise ValidationDomainError("PO item does not belong to selected Purchase Order")
            item = po_item.item

            open_rls = [
                rl
                for rl in db.scalars(
                    select(PurchaseOrderReceiptLine)
                    .options(selectinload(PurchaseOrderReceiptLine.receipt))
                    .where(PurchaseOrderReceiptLine.po_item_id == po_item.id)
                ).all()
                if (rl.quantity_received - rl.quantity_returned - rl.quantity_billed) > Decimal("0")
            ]
            if len(open_rls) > 1:
                raise ValidationDomainError(
                    f"Multiple open receipt lines exist for PO item '{item.sku}'; "
                    "select specific po_receipt_line_id rows."
                )
            entered = _enter_bill_line(
                db,
                item,
                req,
                (
                    kept_unit(kept, item.id, req.entry),
                    *(snapshot_of(rl) for rl in open_rls),
                    snapshot_of(po_item),
                ),
            )
            clean_qty, clean_price = entered.quantity, entered.unit_price
            if len(open_rls) == 1:
                rl = open_rls[0]
                avail_unbilled = (
                    rl.quantity_received - rl.quantity_returned - rl.quantity_billed
                )
                matched_qty = min(clean_qty, avail_unbilled)
                excess_qty = clean_qty - matched_qty
                expected_cost = rl.unit_cost
                linked_rl_id = rl.id
            else:
                matched_qty = Decimal("0")
                excess_qty = clean_qty
                expected_cost = po_item.unit_cost
                linked_rl_id = None

            if not desc:
                desc = f"{item.sku} — {item.name} ({po_item.purchase_order.po_number})"
            qty_disc = excess_qty > Decimal("0")
            price_disc = clean_price != expected_cost

            if qty_disc:
                any_discrepancy = True
                discrepancy_notes.append(
                    f"Line {idx} ({item.sku}): unreceived quantity {excess_qty} "
                    "billed before goods receipt"
                )
            if price_disc:
                any_discrepancy = True
                discrepancy_notes.append(
                    f"Line {idx} ({item.sku}): price {clean_price} differs "
                    f"from expected {expected_cost}"
                )

            built_lines.append(
                _matched_bill_line(
                    entered,
                    matched_qty=matched_qty,
                    expected_cost=expected_cost,
                    line_no=idx,
                    po_receipt_line_id=linked_rl_id,
                    po_item_id=po_item.id,
                    item_id=item.id,
                    description=desc,
                )
            )
        else:
            if req.account_id is None:
                raise ValidationDomainError(
                    f"Line {idx}: account_id is required when not matching a PO or receipt line"
                )
            acc = _validate_non_control_account(db, req.account_id)
            if req.item_id is not None:
                item = db.get(InventoryItem, req.item_id)
                if item is None:
                    raise NotFoundError(f"Inventory item {req.item_id} not found")
            source = kept_unit(kept, item.id, req.entry) if item is not None else None
            entered = _enter_bill_line(db, item, req, (source,))
            if not desc:
                desc = (
                    f"{item.sku} — {item.name}"
                    if item is not None
                    else f"{acc.code} — {acc.name}"
                )
            built_lines.append(
                VendorBillLine(
                    line_no=idx,
                    po_receipt_line_id=None,
                    po_item_id=None,
                    item_id=item.id if item else None,
                    account_id=acc.id,
                    description=desc,
                    quantity=entered.quantity,
                    unit_price=entered.unit_price,
                    line_total=entered.gross,
                    **entered.columns("entered_unit_price"),
                )
            )

    notes_str = "; ".join(discrepancy_notes) if discrepancy_notes else None
    return built_lines, any_discrepancy, notes_str


def _assert_nothing_received_since(db: Session, bill: VendorBill) -> None:
    """A line billed ahead of receipt must not post to Unbilled Clearing when unbilled goods of
    its PO item have arrived since: nothing would match the two later."""
    ahead = [ln.po_item_id for ln in bill.lines if ln.po_receipt_line_id is None and ln.po_item_id]
    if not ahead:
        return
    arrived = db.scalar(
        select(PurchaseOrderReceiptLine.po_item_id)
        .where(
            PurchaseOrderReceiptLine.po_item_id.in_(ahead),
            PurchaseOrderReceiptLine.quantity_received
            - PurchaseOrderReceiptLine.quantity_returned
            - PurchaseOrderReceiptLine.quantity_billed
            > Decimal("0"),
        )
        .limit(1)
    )
    if arrived is not None:
        raise ConflictError(
            "Goods arrived since this draft was saved. Delete the draft and enter the bill "
            "again from the receipts."
        )


def _lock_revalued_stock(db: Session, receipt_lines: Iterable[PurchaseOrderReceiptLine]) -> None:
    """Lock the stock whose cost a bill changes in item order, whatever the order of its lines."""
    pairs = {
        (rl.item_id, rl.receipt.location_id)
        for rl in receipt_lines
        if rl.item.item_type != ItemType.SERVICE.value
    }
    for item_id, location_id in sorted(pairs, key=lambda pair: (str(pair[0]), str(pair[1]))):
        lock_or_create_balance(db, item_id=item_id, location_id=location_id)
    lock_item_costs(db, (item_id for item_id, _location_id in pairs))


def _post_vendor_bill_locked(
    db: Session,
    bill: VendorBill,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
    allow_discrepancy_override: bool,
    discrepancy_override_reason: str | None,
) -> None:
    """Re-verify 3-way matching, enforce qty override, revalue WAC (1.b), and post AP GL."""
    if bill.status != VendorBillStatus.DRAFT.value:
        raise ConflictError(
            f"Bill '{bill.bill_number}' with status '{bill.status}' cannot be posted"
        )
    if not bill.lines:
        raise ValidationDomainError("Cannot post a bill with no lines")

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    grni_acc_id = acc_defaults["grni"]
    ap_acc_id = acc_defaults["ap"]
    unbilled_clearing_id = acc_defaults["unbilled_clearing"]
    ppv_acc_id = acc_defaults["ppv"]
    if not all([grni_acc_id, ap_acc_id, unbilled_clearing_id, ppv_acc_id]):
        raise ValidationDomainError(
            "Required AP / GRNI / Clearing / PPV GL accounts are not configured"
        )

    assert grni_acc_id is not None
    assert ap_acc_id is not None
    assert unbilled_clearing_id is not None
    assert ppv_acc_id is not None

    # Lock referenced receipt lines & PO items deterministically, and read them again: another
    # bill or receipt may have changed them since the lines were matched.
    db.flush()
    rl_ids = sorted({ln.po_receipt_line_id for ln in bill.lines if ln.po_receipt_line_id}, key=str)
    locked_rls: dict[uuid.UUID, PurchaseOrderReceiptLine] = {}
    if rl_ids:
        for rl in db.scalars(
            select(PurchaseOrderReceiptLine)
            .options(
            selectinload(PurchaseOrderReceiptLine.receipt).selectinload(
                PurchaseOrderReceipt.location
            ),
            selectinload(PurchaseOrderReceiptLine.item),
            )
            .where(PurchaseOrderReceiptLine.id.in_(rl_ids))
            .order_by(PurchaseOrderReceiptLine.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all():
            locked_rls[rl.id] = rl

    po_item_ids = sorted(
        {ln.po_item_id for ln in bill.lines if ln.po_item_id}
        | {rl.po_item_id for rl in locked_rls.values()},
        key=str,
    )
    locked_po_items: dict[uuid.UUID, PurchaseOrderItem] = {}
    if po_item_ids:
        for pi in db.scalars(
            select(PurchaseOrderItem)
            .options(selectinload(PurchaseOrderItem.item))
            .where(PurchaseOrderItem.id.in_(po_item_ids))
            .order_by(PurchaseOrderItem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all():
            locked_po_items[pi.id] = pi
    _assert_nothing_received_since(db, bill)
    _lock_revalued_stock(
        db,
        (
            locked_rls[ln.po_receipt_line_id]
            for ln in bill.lines
            if ln.po_receipt_line_id is not None
            and ln.unit_price != locked_rls[ln.po_receipt_line_id].unit_cost
        ),
    )

    je_lines: list[JournalLineInput] = []
    any_discrepancy = False
    has_qty_discrepancy = False
    disc_notes: list[str] = []
    total_bill = Decimal("0")

    for ln in bill.lines:
        total_bill += ln.line_total  # stored when typed; never quantity x base price

        if ln.po_receipt_line_id is not None:
            rl = locked_rls[ln.po_receipt_line_id]
            avail_unbilled = max(
                Decimal("0"), rl.quantity_received - rl.quantity_returned - rl.quantity_billed
            )
            matched_qty = min(ln.quantity, avail_unbilled)
            excess_qty = ln.quantity - matched_qty

            ln.matched_receipt_qty = matched_qty
            ln.unreceived_excess_qty = excess_qty
            ln.qty_discrepancy = excess_qty > Decimal("0")
            ln.expected_unit_cost = rl.unit_cost
            ln.price_discrepancy = ln.unit_price != rl.unit_cost

            grni_clear = quantize_money(matched_qty * rl.unit_cost)
            excess_val = ln.unreceived_excess_value = _excess_value(ln)
            billed_matched_val = quantize_money(ln.line_total - excess_val)
            price_diff_total = quantize_money(billed_matched_val - grni_clear)
            ln.price_variance_amount = price_diff_total

            if ln.qty_discrepancy:
                has_qty_discrepancy = True
                any_discrepancy = True
                disc_notes.append(
                    f"Line {ln.line_no} ({rl.item.sku}): billed {ln.quantity} "
                    f"exceeds unbilled receipt {avail_unbilled}"
                )
            if ln.price_discrepancy:
                any_discrepancy = True
                disc_notes.append(
                    f"Line {ln.line_no} ({rl.item.sku}): billed {ln.unit_price} "
                    f"vs receipt {rl.unit_cost}"
                )

            # 1.b: Retroactive WAC reval on warehouse stock + PPV for consumed stock
            inv_reval = Decimal("0")
            ppv = Decimal("0")
            item = rl.item
            if price_diff_total != Decimal("0"):
                if (
                    item.item_type == ItemType.SERVICE.value
                    or ln.unit_price == rl.unit_cost
                ):
                    # Same price per base unit: the difference is only the rounding of a
                    # carton price, which must not move the stock cost.
                    ppv = price_diff_total
                else:
                    bal = lock_or_create_balance(
                        db, item_id=item.id, location_id=rl.receipt.location_id
                    )
                    reval_qty = min(matched_qty, max(Decimal("0"), bal.quantity_on_hand))
                    if bal.quantity_on_hand > Decimal("0") and reval_qty > Decimal("0"):
                        target_adj = quantize_money(
                            reval_qty * (quantize_cost(ln.unit_price) - rl.unit_cost)
                        )
                        old_wh_val = quantize_money(bal.quantity_on_hand * bal.unit_cost)
                        clamped_target = max(target_adj, -old_wh_val)
                        new_unit_cost = quantize_cost(
                            (old_wh_val + clamped_target) / bal.quantity_on_hand
                        )
                        bal.unit_cost = new_unit_cost
                        sync_item_blended_unit_cost(db, item)
                        inv_reval = (
                            quantize_money(bal.quantity_on_hand * new_unit_cost)
                            - old_wh_val
                        )
                    ppv = quantize_money(price_diff_total - inv_reval)

            ln.inventory_reval_amount = inv_reval
            ln.ppv_amount = ppv

            if grni_clear > Decimal("0"):
                je_lines.append(
                    JournalLineInput(
                        account_id=grni_acc_id,
                        debit=grni_clear,
                        credit=Decimal("0"),
                        recipient_id=bill.vendor_id,
                        location_id=rl.receipt.location_id,
                        item_id=item.id,
                        description=f"Clear GRNI for {bill.bill_number} line {ln.line_no}",
                    )
                )
            if excess_val > Decimal("0"):
                je_lines.append(
                    JournalLineInput(
                        account_id=unbilled_clearing_id,
                        debit=excess_val,
                        credit=Decimal("0"),
                        recipient_id=bill.vendor_id,
                        location_id=rl.receipt.location_id,
                        item_id=item.id,
                        description=(
                            f"Unreceived billed clearing ({excess_qty} units) "
                            f"on {bill.bill_number}"
                        ),
                    )
                )
            if inv_reval != Decimal("0"):
                inv_acc_id = (
                    item.inventory_account_id
                    or rl.receipt.location.inventory_account_id
                    or acc_defaults["inventory"]
                )
                if inv_acc_id is None:
                    raise ValidationDomainError("Inventory account not configured")
                je_lines.append(
                    JournalLineInput(
                        account_id=inv_acc_id,
                        debit=inv_reval if inv_reval > 0 else Decimal("0"),
                        credit=abs(inv_reval) if inv_reval < 0 else Decimal("0"),
                        recipient_id=bill.vendor_id,
                        location_id=rl.receipt.location_id,
                        item_id=item.id,
                        description=(
                            f"Inventory WAC revaluation on {bill.bill_number} line {ln.line_no}"
                        ),
                    )
                )
            if ppv != Decimal("0"):
                je_lines.append(
                    JournalLineInput(
                        account_id=ppv_acc_id,
                        debit=ppv if ppv > 0 else Decimal("0"),
                        credit=abs(ppv) if ppv < 0 else Decimal("0"),
                        recipient_id=bill.vendor_id,
                        location_id=rl.receipt.location_id,
                        item_id=item.id,
                        description=(
                            f"Purchase Price Variance on {bill.bill_number} line {ln.line_no}"
                        ),
                    )
                )

            rl.quantity_billed += matched_qty
            if ln.po_item_id and ln.po_item_id in locked_po_items:
                locked_po_items[ln.po_item_id].quantity_billed += ln.quantity

        elif ln.po_item_id is not None:
            po_item = locked_po_items[ln.po_item_id]
            ln.matched_receipt_qty = Decimal("0")
            ln.unreceived_excess_qty = ln.quantity
            ln.unreceived_excess_value = ln.line_total
            ln.qty_discrepancy = True
            ln.expected_unit_cost = po_item.unit_cost
            ln.price_discrepancy = ln.unit_price != po_item.unit_cost
            ln.price_variance_amount = Decimal("0")
            ln.inventory_reval_amount = Decimal("0")
            ln.ppv_amount = Decimal("0")

            has_qty_discrepancy = True
            any_discrepancy = True
            disc_notes.append(
                f"Line {ln.line_no} ({po_item.item.sku}): unreceived quantity "
                f"{ln.quantity} billed before receipt"
            )
            if ln.line_total > Decimal("0"):
                je_lines.append(
                    JournalLineInput(
                        account_id=unbilled_clearing_id,
                        debit=ln.line_total,
                        credit=Decimal("0"),
                        recipient_id=bill.vendor_id,
                        item_id=po_item.item_id,
                        description=(
                            f"Unreceived billed clearing on {bill.bill_number} "
                            f"line {ln.line_no}"
                        ),
                    )
                )
            po_item.quantity_billed += ln.quantity
        else:
            if ln.account_id is None:
                raise ValidationDomainError(f"Line {ln.line_no} missing GL account_id")
            _validate_non_control_account(db, ln.account_id)
            if ln.line_total > Decimal("0"):
                je_lines.append(
                    JournalLineInput(
                        account_id=ln.account_id,
                        debit=ln.line_total,
                        credit=Decimal("0"),
                        recipient_id=bill.vendor_id,
                        item_id=ln.item_id,
                        description=ln.description,
                    )
                )

    if has_qty_discrepancy:
        if not allow_discrepancy_override:
            raise ConflictError(
                "Vendor bill quantity exceeds unbilled received quantity (quantity discrepancy). "
                "Authorized override and reason required."
            )
        if actor_role is not None and not has_permission(
            actor_role, "payables:override_discrepancy"
        ):
            raise ForbiddenError(
                "Overriding bill quantity discrepancies requires payables:override_discrepancy"
            )
        if not discrepancy_override_reason or len(discrepancy_override_reason.strip()) < 3:
            raise ValidationDomainError(
                "discrepancy_override_reason (min 3 characters) is required for override"
            )
        bill.discrepancy_approved_by = actor_id
        bill.discrepancy_override_reason = discrepancy_override_reason.strip()

    total_bill = quantize_money(total_bill)
    bill.subtotal = total_bill
    bill.total = total_bill
    bill.has_discrepancy = any_discrepancy
    bill.discrepancy_notes = "; ".join(disc_notes) if disc_notes else None

    if total_bill > Decimal("0") or je_lines:
        if total_bill > Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=ap_acc_id,
                    debit=Decimal("0"),
                    credit=total_bill,
                    recipient_id=bill.vendor_id,
                    description=f"Accounts Payable for Bill {bill.bill_number}",
                )
            )
        je = create_and_post_journal_entry(
            db,
            entry_date=bill.bill_date,
            memo=f"Vendor Bill {bill.bill_number}"
            + (f" ({bill.vendor_invoice_number})" if bill.vendor_invoice_number else ""),
            lines=je_lines,
            source_type=JournalSourceType.VENDOR_BILL,
            source_id=str(bill.id),
            source_reference=bill.bill_number,
            actor_id=actor_id,
            branch_id=bill.branch_id,
            commit=False,
        )
        bill.journal_entry_id = je.id

    bill.status = (
        VendorBillStatus.PAID.value
        if bill.total == Decimal("0")
        else VendorBillStatus.POSTED.value
    )
    bill.posted_by = actor_id
    bill.posted_at = datetime.now(UTC)


def create_vendor_bill(
    db: Session,
    payload: VendorBillCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
) -> VendorBillDetailOut:
    """Create (and optionally post) a vendor bill on the active write branch; a bill from a
    PO/receipt must be in that PO's branch."""
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="vendor_bill_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return VendorBillDetailOut.model_validate(cached)

    if payload.post_immediately and actor_role is not None and not has_permission(
        actor_role, "payables:post"
    ):
        raise ForbiddenError("Posting vendor bills requires payables:post permission")

    vendor = _resolve_vendor(db, payload.vendor_id)
    po: PurchaseOrder | None = None
    if payload.purchase_order_id is not None:
        po = db.get(PurchaseOrder, payload.purchase_order_id)
        if po is None:
            raise NotFoundError("Purchase order not found")
        _assert_po_in_bill_branch(scope, po, branch_id)
        if po.vendor_id != vendor.id:
            raise ValidationDomainError("Selected PO belongs to a different vendor")

    bill_date = payload.bill_date or date.today()
    due_date = payload.due_date or (bill_date + timedelta(days=vendor.payment_terms_days or 30))

    lines, any_disc, disc_notes = _resolve_bill_line_inputs(
        db, vendor_id=vendor.id, po=po, raw_lines=payload.lines, branch_id=branch_id, scope=scope
    )
    subtotal = quantize_money(sum((ln.line_total for ln in lines), Decimal("0")))

    sys_settings = get_system_settings(db)
    bill_number = next_sequence_codes(db, prefix=sys_settings.bill_prefix, count=1)[0]

    bill = VendorBill(
        branch_id=branch_id,
        bill_number=bill_number,
        vendor_id=vendor.id,
        purchase_order_id=po.id if po else None,
        vendor_invoice_number=(
            payload.vendor_invoice_number.strip() if payload.vendor_invoice_number else None
        ),
        bill_date=bill_date,
        due_date=due_date,
        status=VendorBillStatus.DRAFT.value,
        subtotal=subtotal,
        total=subtotal,
        has_discrepancy=any_disc,
        discrepancy_notes=disc_notes,
        notes=payload.notes,
        created_by=actor_id,
        lines=lines,
    )
    db.add(bill)
    db.flush()

    if payload.post_immediately:
        _post_vendor_bill_locked(
            db,
            bill,
            actor_id=actor_id,
            actor_role=actor_role,
            allow_discrepancy_override=payload.allow_discrepancy_override,
            discrepancy_override_reason=payload.discrepancy_override_reason,
        )
        if payload.apply_po_advances:
            auto_apply_po_advances(db, bill, actor_id=actor_id)

    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_bill.post" if payload.post_immediately else "vendor_bill.create_draft",
        entity_type="vendor_bill",
        entity_id=str(bill.id),
        details={
            "bill_number": bill.bill_number,
            "vendor_id": str(vendor.id),
            "total": str(bill.total),
            "status": bill.status,
            "has_discrepancy": bill.has_discrepancy,
        },
    )
    db.flush()
    db.expire_all()
    detail = get_vendor_bill_detail(db, bill.id, scope=scope)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="vendor_bill_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=detail.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return detail


def update_draft_vendor_bill(
    db: Session,
    bill_id: uuid.UUID,
    payload: VendorBillUpdateDraftRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> VendorBillDetailOut:
    _assert_bill_in_scope(db, scope, bill_id, for_write=True)
    bill = db.scalar(
        select(VendorBill)
        .options(selectinload(VendorBill.lines))
        .where(VendorBill.id == bill_id)
        .with_for_update(of=VendorBill)
    )
    if bill is None:
        raise NotFoundError("Vendor bill not found")
    if bill.status != VendorBillStatus.DRAFT.value:
        raise ConflictError(
            "Posted vendor bills cannot be edited; reverse and create a corrected bill instead."
        )

    vendor = _resolve_vendor(db, payload.vendor_id or bill.vendor_id)
    bill.vendor_id = vendor.id

    po_id = (
        payload.purchase_order_id
        if "purchase_order_id" in payload.model_fields_set
        else bill.purchase_order_id
    )
    po: PurchaseOrder | None = None
    if po_id is not None:
        po = db.get(PurchaseOrder, po_id)
        if po is None:
            raise NotFoundError("Purchase order not found")
        _assert_po_in_bill_branch(scope, po, bill.branch_id)
        if po.vendor_id != vendor.id:
            raise ValidationDomainError("Selected PO belongs to a different vendor")
    bill.purchase_order_id = po_id

    if "vendor_invoice_number" in payload.model_fields_set:
        bill.vendor_invoice_number = (
            payload.vendor_invoice_number.strip() if payload.vendor_invoice_number else None
        )
    if payload.bill_date is not None:
        bill.bill_date = payload.bill_date
    if payload.due_date is not None:
        bill.due_date = payload.due_date
    if "notes" in payload.model_fields_set:
        bill.notes = payload.notes

    if payload.lines is not None:
        kept = kept_units(bill.lines)
        bill.lines.clear()
        db.flush()
        new_lines, any_disc, disc_notes = _resolve_bill_line_inputs(
            db,
            vendor_id=vendor.id,
            po=po,
            raw_lines=payload.lines,
            branch_id=bill.branch_id,
            scope=scope,
            kept=kept,
        )
        bill.lines.extend(new_lines)
        subtotal = quantize_money(sum((ln.line_total for ln in new_lines), Decimal("0")))
        bill.subtotal = subtotal
        bill.total = subtotal
        bill.has_discrepancy = any_disc
        bill.discrepancy_notes = disc_notes

    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_bill.update_draft",
        entity_type="vendor_bill",
        entity_id=str(bill.id),
        details={"bill_number": bill.bill_number, "total": str(bill.total)},
    )
    db.commit()
    return get_vendor_bill_detail(db, bill.id, scope=scope)


def delete_draft_vendor_bill(
    db: Session, bill_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> None:
    _assert_bill_in_scope(db, scope, bill_id, for_write=True)
    bill = db.scalar(
        select(VendorBill)
        .where(VendorBill.id == bill_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if bill is None:
        raise NotFoundError("Vendor bill not found")
    if bill.status != VendorBillStatus.DRAFT.value:
        raise ConflictError(
            "Posted vendor bills cannot be deleted; use Reversal instead."
        )
    bill_num = bill.bill_number
    db.delete(bill)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_bill.delete_draft",
        entity_type="vendor_bill",
        entity_id=str(bill_id),
        details={"bill_number": bill_num},
    )
    db.commit()


def post_vendor_bill(
    db: Session,
    bill_id: uuid.UUID,
    payload: VendorBillPostRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
) -> VendorBillDetailOut:
    _assert_bill_in_scope(db, scope, bill_id, for_write=True)
    bill = db.scalar(
        select(VendorBill)
        .options(selectinload(VendorBill.lines))
        .where(VendorBill.id == bill_id)
        .with_for_update(of=VendorBill)
    )
    if bill is None:
        raise NotFoundError("Vendor bill not found")

    _post_vendor_bill_locked(
        db,
        bill,
        actor_id=actor_id,
        actor_role=actor_role,
        allow_discrepancy_override=payload.allow_discrepancy_override,
        discrepancy_override_reason=payload.discrepancy_override_reason,
    )
    if payload.apply_po_advances:
        auto_apply_po_advances(db, bill, actor_id=actor_id)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_bill.post",
        entity_type="vendor_bill",
        entity_id=str(bill.id),
        details={"bill_number": bill.bill_number, "total": str(bill.total)},
    )
    db.commit()
    return get_vendor_bill_detail(db, bill.id, scope=scope)


def reverse_vendor_bill(
    db: Session,
    bill_id: uuid.UUID,
    payload: VendorBillReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> VendorBillDetailOut:
    _assert_bill_in_scope(db, scope, bill_id, for_write=True)
    bill = db.scalar(
        select(VendorBill)
        .options(selectinload(VendorBill.lines))
        .where(VendorBill.id == bill_id)
        .with_for_update(of=VendorBill)
    )
    if bill is None:
        raise NotFoundError("Vendor bill not found")
    if bill.status == VendorBillStatus.REVERSED.value:
        raise ConflictError("Vendor bill is already reversed")
    if bill.status == VendorBillStatus.DRAFT.value:
        raise ConflictError("Draft vendor bills can be deleted directly instead of reversed")
    if bill.amount_paid > Decimal("0") or bill.amount_credited > Decimal("0"):
        raise ConflictError(
            "Cannot reverse a vendor bill with applied payments, vendor advances or purchase "
            "return credits; reverse the payments, un-apply the advances or reverse the "
            "purchase returns first."
        )

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    grni_acc_id = acc_defaults["grni"]
    ap_acc_id = acc_defaults["ap"]
    unbilled_clearing_id = acc_defaults["unbilled_clearing"]
    ppv_acc_id = acc_defaults["ppv"]
    assert grni_acc_id and ap_acc_id and unbilled_clearing_id and ppv_acc_id

    rl_ids = sorted({ln.po_receipt_line_id for ln in bill.lines if ln.po_receipt_line_id}, key=str)
    locked_rls: dict[uuid.UUID, PurchaseOrderReceiptLine] = {}
    if rl_ids:
        for rl in db.scalars(
            select(PurchaseOrderReceiptLine)
            .options(
            selectinload(PurchaseOrderReceiptLine.receipt).selectinload(
                PurchaseOrderReceipt.location
            ),
            selectinload(PurchaseOrderReceiptLine.item),
            )
            .where(PurchaseOrderReceiptLine.id.in_(rl_ids))
            .order_by(PurchaseOrderReceiptLine.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all():
            locked_rls[rl.id] = rl

    po_item_ids = sorted(
        {ln.po_item_id for ln in bill.lines if ln.po_item_id}
        | {rl.po_item_id for rl in locked_rls.values()},
        key=str,
    )
    locked_po_items: dict[uuid.UUID, PurchaseOrderItem] = {}
    if po_item_ids:
        for pi in db.scalars(
            select(PurchaseOrderItem)
            .where(PurchaseOrderItem.id.in_(po_item_ids))
            .order_by(PurchaseOrderItem.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all():
            locked_po_items[pi.id] = pi
    _lock_revalued_stock(
        db,
        (
            locked_rls[ln.po_receipt_line_id]
            for ln in bill.lines
            if ln.po_receipt_line_id is not None and ln.inventory_reval_amount != Decimal("0")
        ),
    )

    # Quantities billed before receipt may since have been settled by a goods receipt
    # (Unbilled Clearing -> receipt). Reversing the bill would then leave the receipt
    # marked as billed with nothing to clear, so block it.
    excess_by_po_item: dict[uuid.UUID, Decimal] = {}
    for ln in bill.lines:
        if ln.unreceived_excess_qty <= Decimal("0"):
            continue
        pi_id = (
            locked_rls[ln.po_receipt_line_id].po_item_id
            if ln.po_receipt_line_id is not None
            else ln.po_item_id
        )
        if pi_id is not None:
            excess_by_po_item[pi_id] = (
                excess_by_po_item.get(pi_id, Decimal("0")) + ln.unreceived_excess_qty
            )
    in_clearing: dict[uuid.UUID, tuple[Decimal, Decimal]] = {}
    for pi_id, bill_excess in excess_by_po_item.items():
        in_clearing[pi_id] = prebilled_outstanding(db, pi_id)
        if in_clearing[pi_id][0] < bill_excess:
            raise ConflictError(
                f"Bill '{bill.bill_number}' was billed ahead of receipt and those goods have "
                "since been received against it; record a purchase return / vendor credit "
                "instead of reversing the bill."
            )

    def release_clearing(ln: VendorBillLine, pi_id: uuid.UUID) -> Decimal:
        """What the reversal of a line takes out of Unbilled Clearing.

        Receipts settle the average value of all bills ahead of receipt, so what is left can
        differ from this bill's value. The last quantity takes everything that is left, and
        never more than that is taken; the difference is a price variance.
        """
        quantity, value = in_clearing[pi_id]
        quantity -= ln.unreceived_excess_qty
        released = value
        if quantity > Decimal("0"):
            released = min(ln.unreceived_excess_value, max(value, Decimal("0")))
        in_clearing[pi_id] = (quantity, value - released)
        ln.clearing_released_value = released
        return released

    rev_lines: list[JournalLineInput] = []
    for ln in bill.lines:
        if ln.po_receipt_line_id is not None:
            rl = locked_rls[ln.po_receipt_line_id]
            rl.quantity_billed = max(Decimal("0"), rl.quantity_billed - ln.matched_receipt_qty)
            if ln.po_item_id and ln.po_item_id in locked_po_items:
                pi = locked_po_items[ln.po_item_id]
                pi.quantity_billed = max(Decimal("0"), pi.quantity_billed - ln.quantity)

            grni_clear = quantize_money(ln.matched_receipt_qty * rl.unit_cost)
            released = Decimal("0")
            if ln.unreceived_excess_qty > Decimal("0"):
                released = release_clearing(ln, rl.po_item_id)
            if grni_clear > Decimal("0"):
                rev_lines.append(
                    JournalLineInput(
                        account_id=grni_acc_id,
                        debit=Decimal("0"),
                        credit=grni_clear,
                        recipient_id=bill.vendor_id,
                        location_id=rl.receipt.location_id,
                        item_id=ln.item_id,
                        description=(
                            f"Restore GRNI on reversal of {bill.bill_number} line {ln.line_no}"
                        ),
                    )
                )
            if released != Decimal("0"):
                rev_lines.append(
                    JournalLineInput(
                        account_id=unbilled_clearing_id,
                        debit=max(-released, Decimal("0")),
                        credit=max(released, Decimal("0")),
                        recipient_id=bill.vendor_id,
                        location_id=rl.receipt.location_id,
                        item_id=ln.item_id,
                        description=(
                            f"Reverse unreceived clearing on {bill.bill_number} line {ln.line_no}"
                        ),
                    )
                )

            actual_rev_inv = Decimal("0")
            if (
                ln.inventory_reval_amount != Decimal("0")
                and rl.item.item_type != ItemType.SERVICE.value
            ):
                bal = lock_or_create_balance(
                    db, item_id=rl.item_id, location_id=rl.receipt.location_id
                )
                old_wh_val = quantize_money(bal.quantity_on_hand * bal.unit_cost)
                desired_rev = -ln.inventory_reval_amount
                if (
                    bal.quantity_on_hand > Decimal("0")
                    and (old_wh_val + desired_rev) >= Decimal("0")
                ):
                    new_unit_cost = quantize_cost(
                        (old_wh_val + desired_rev) / bal.quantity_on_hand
                    )
                    bal.unit_cost = new_unit_cost
                    sync_item_blended_unit_cost(db, rl.item)
                    actual_rev_inv = (
                        quantize_money(bal.quantity_on_hand * new_unit_cost) - old_wh_val
                    )
                if actual_rev_inv != Decimal("0"):
                    inv_acc_id = (
                        rl.item.inventory_account_id
                        or rl.receipt.location.inventory_account_id
                        or acc_defaults["inventory"]
                    )
                    assert inv_acc_id is not None
                    rev_lines.append(
                        JournalLineInput(
                            account_id=inv_acc_id,
                            debit=actual_rev_inv if actual_rev_inv > 0 else Decimal("0"),
                            credit=abs(actual_rev_inv) if actual_rev_inv < 0 else Decimal("0"),
                            recipient_id=bill.vendor_id,
                            location_id=rl.receipt.location_id,
                            item_id=rl.item_id,
                            description=(
                                f"Rollback WAC reval on {bill.bill_number} line {ln.line_no}"
                            ),
                        )
                    )
            # Net PPV effect = reverse original PPV + any unrecoverable inventory reval delta
            # + what is not taken out of Unbilled Clearing
            net_ppv_rev = quantize_money(
                -ln.ppv_amount
                + (-ln.inventory_reval_amount - actual_rev_inv)
                + (released - ln.unreceived_excess_value)
            )
            if net_ppv_rev != Decimal("0"):
                rev_lines.append(
                    JournalLineInput(
                        account_id=ppv_acc_id,
                        debit=net_ppv_rev if net_ppv_rev > 0 else Decimal("0"),
                        credit=abs(net_ppv_rev) if net_ppv_rev < 0 else Decimal("0"),
                        recipient_id=bill.vendor_id,
                        location_id=rl.receipt.location_id,
                        item_id=ln.item_id,
                        description=f"Reverse PPV on {bill.bill_number} line {ln.line_no}",
                    )
                )
        elif ln.po_item_id is not None:
            pi = locked_po_items[ln.po_item_id]
            pi.quantity_billed = max(Decimal("0"), pi.quantity_billed - ln.quantity)
            released = release_clearing(ln, ln.po_item_id)
            not_released = quantize_money(ln.line_total - released)
            if not_released != Decimal("0"):
                rev_lines.append(
                    JournalLineInput(
                        account_id=ppv_acc_id,
                        debit=max(-not_released, Decimal("0")),
                        credit=max(not_released, Decimal("0")),
                        recipient_id=bill.vendor_id,
                        item_id=ln.item_id,
                        description=(
                            f"Received at another price, reversal of {bill.bill_number} "
                            f"line {ln.line_no}"
                        ),
                    )
                )
            if released != Decimal("0"):
                rev_lines.append(
                    JournalLineInput(
                        account_id=unbilled_clearing_id,
                        debit=max(-released, Decimal("0")),
                        credit=max(released, Decimal("0")),
                        recipient_id=bill.vendor_id,
                        item_id=ln.item_id,
                        description=(
                            f"Reverse unreceived clearing on {bill.bill_number} "
                            f"line {ln.line_no}"
                        ),
                    )
                )
        else:
            if ln.account_id and ln.line_total > Decimal("0"):
                rev_lines.append(
                    JournalLineInput(
                        account_id=ln.account_id,
                        debit=Decimal("0"),
                        credit=ln.line_total,
                        recipient_id=bill.vendor_id,
                        item_id=ln.item_id,
                        description=f"Reverse bill line: {ln.description}",
                    )
                )

    # A bill of 0 has no journal, but its reversal can still release Unbilled Clearing.
    if rev_lines:
        if bill.total > Decimal("0"):
            rev_lines.append(
                JournalLineInput(
                    account_id=ap_acc_id,
                    debit=bill.total,
                    credit=Decimal("0"),
                    recipient_id=bill.vendor_id,
                    description=f"Reverse Accounts Payable for {bill.bill_number}",
                )
            )
        rev_je = create_and_post_journal_entry(
            db,
            entry_date=payload.reversal_date or date.today(),
            memo=f"Reverse Vendor Bill {bill.bill_number}: {payload.reason.strip()}",
            lines=rev_lines,
            source_type=JournalSourceType.REVERSAL,
            source_id=str(bill.id),
            source_reference=bill.bill_number,
            reversed_entry_id=bill.journal_entry_id,
            actor_id=actor_id,
            branch_id=bill.branch_id,
            commit=False,
        )
        if bill.journal_entry_id is not None:
            orig_je = db.get(JournalEntry, bill.journal_entry_id)
            if orig_je is not None:
                orig_je.status = JournalStatus.REVERSED.value
        bill.reversal_journal_entry_id = rev_je.id

    bill.status = VendorBillStatus.REVERSED.value
    bill.reversed_by = actor_id
    bill.reversed_at = datetime.now(UTC)
    bill.reversal_reason = payload.reason.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_bill.reverse",
        entity_type="vendor_bill",
        entity_id=str(bill.id),
        details={"bill_number": bill.bill_number, "reason": bill.reversal_reason},
    )
    db.commit()
    return get_vendor_bill_detail(db, bill.id, scope=scope)


# ─────────────────────────────────────────────────────────────────────────────
# Vendor Bill Payments
# ─────────────────────────────────────────────────────────────────────────────


def _to_payment_out(
    p: VendorPayment, users: dict[uuid.UUID, str], codes: dict[uuid.UUID, str]
) -> VendorPaymentOut:
    return VendorPaymentOut(
        id=p.id,
        branch_id=p.branch_id,
        branch_code=codes.get(p.branch_id, ""),
        payment_number=p.payment_number,
        vendor_id=p.vendor_id,
        vendor_name=p.vendor.name,
        payment_date=p.payment_date,
        payment_account_id=p.payment_account_id,
        payment_account_code=p.payment_account.code,
        payment_account_name=p.payment_account.name,
        payment_method=p.payment_method,
        reference_number=p.reference_number,
        total_amount=p.total_amount,
        status=p.status,
        notes=p.notes,
        journal_entry_id=p.journal_entry_id,
        reversal_journal_entry_id=p.reversal_journal_entry_id,
        reversed_by=p.reversed_by,
        reversed_at=p.reversed_at,
        reversal_reason=p.reversal_reason,
        created_by=p.created_by,
        created_by_username=users.get(p.created_by, "unknown"),
        created_at=p.created_at,
        allocations=[
            VendorPaymentAllocationOut(
                id=a.id,
                bill_id=a.bill_id,
                bill_number=a.bill.bill_number,
                amount_applied=a.amount_applied,
            )
            for a in p.allocations
        ],
    )


def get_vendor_payment(
    db: Session, payment_id: uuid.UUID, *, scope: BranchScope | None = None
) -> VendorPaymentOut:
    """One payment; with a scope (API reads) a payment of another branch is 404."""
    if scope is not None:
        _assert_payment_in_scope(db, scope, payment_id, for_write=False)
    p = db.scalar(
        select(VendorPayment)
        .options(
            selectinload(VendorPayment.vendor),
            selectinload(VendorPayment.payment_account),
            selectinload(VendorPayment.allocations).selectinload(VendorPaymentAllocation.bill),
        )
        .where(VendorPayment.id == payment_id)
    )
    if p is None:
        raise NotFoundError("Vendor payment not found")
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    return _to_payment_out(p, users, branch_codes(db))


def list_vendor_payments(
    db: Session, *, vendor_id: uuid.UUID | None = None, scope: BranchScope
) -> list[VendorPaymentOut]:
    stmt = (
        select(VendorPayment)
        .options(
            selectinload(VendorPayment.vendor),
            selectinload(VendorPayment.payment_account),
            selectinload(VendorPayment.allocations).selectinload(VendorPaymentAllocation.bill),
        )
        .order_by(VendorPayment.payment_date.desc(), VendorPayment.created_at.desc())
    )
    stmt = scope.filter(stmt, VendorPayment.branch_id)
    if vendor_id is not None:
        stmt = stmt.where(VendorPayment.vendor_id == vendor_id)
    payments = db.scalars(stmt).all()
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    codes = branch_codes(db)
    return [_to_payment_out(p, users, codes) for p in payments]


def create_vendor_payment(
    db: Session,
    payload: VendorPaymentCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> VendorPaymentOut:
    """Pay vendor bills from the active write branch; every allocated bill must belong to it."""
    doc_branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(doc_branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="vendor_payment_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return VendorPaymentOut.model_validate(cached)

    vendor = _resolve_vendor(db, payload.vendor_id)
    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ap_acc_id = acc_defaults["ap"]
    pay_acc_id = payload.payment_account_id or acc_defaults["bank"]
    if ap_acc_id is None or pay_acc_id is None:
        raise ValidationDomainError("Default AP or Bank/Cash account is not configured")
    pay_acc = _validate_bank_account(db, pay_acc_id)

    seen_bills: set[uuid.UUID] = set()
    for alloc in payload.allocations:
        if alloc.bill_id in seen_bills:
            raise ValidationDomainError("Duplicate vendor bill in payment allocations")
        seen_bills.add(alloc.bill_id)

    bill_ids = sorted(seen_bills, key=str)
    locked_bills: dict[uuid.UUID, VendorBill] = {
        b.id: b
        for b in db.scalars(
            select(VendorBill)
            .where(VendorBill.id.in_(bill_ids))
            .order_by(VendorBill.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    }

    total_amount = Decimal("0")
    alloc_rows: list[VendorPaymentAllocation] = []
    bill_labels: list[str] = []

    for alloc in payload.allocations:
        bill = locked_bills.get(alloc.bill_id)
        if bill is None:
            raise NotFoundError(f"Vendor bill {alloc.bill_id} not found")
        assert_document_in_branch(
            scope,
            bill.branch_id,
            doc_branch_id,
            not_found=f"Vendor bill {alloc.bill_id} not found",
            label=f"Bill '{bill.bill_number}'",
        )
        if bill.vendor_id != vendor.id:
            raise ValidationDomainError(f"Bill '{bill.bill_number}' belongs to another vendor")
        if bill.status not in {
            VendorBillStatus.POSTED.value,
            VendorBillStatus.PARTIALLY_PAID.value,
        }:
            raise ConflictError(
                f"Bill '{bill.bill_number}' with status '{bill.status}' cannot receive payment"
            )
        applied = quantize_money(alloc.amount_applied)
        remaining = _compute_bill_balance_due(bill)
        if applied > remaining:
            raise ConflictError(
                f"Payment allocation {applied} exceeds remaining balance {remaining} "
                f"on bill '{bill.bill_number}'"
            )

        bill.amount_paid = quantize_money(bill.amount_paid + applied)
        new_remaining = _compute_bill_balance_due(bill)
        bill.status = (
            VendorBillStatus.PAID.value
            if new_remaining == Decimal("0")
            else VendorBillStatus.PARTIALLY_PAID.value
        )
        total_amount += applied
        bill_labels.append(bill.bill_number)
        alloc_rows.append(
            VendorPaymentAllocation(bill_id=bill.id, amount_applied=applied)
        )

    total_amount = quantize_money(total_amount)
    pay_date = cash_date(db, pay_acc.id, payload.payment_date)
    sys_settings = get_system_settings(db)
    payment_number = next_sequence_codes(db, prefix=sys_settings.bill_payment_prefix, count=1)[0]
    payment_id = uuid.uuid4()

    je = create_and_post_journal_entry(
        db,
        entry_date=pay_date,
        memo=f"Vendor Payment {payment_number} to {vendor.name} ({', '.join(bill_labels)})",
        lines=[
            JournalLineInput(
                account_id=ap_acc_id,
                debit=total_amount,
                credit=Decimal("0"),
                recipient_id=vendor.id,
                description=f"Clear AP for {', '.join(bill_labels)}",
            ),
            JournalLineInput(
                account_id=pay_acc.id,
                debit=Decimal("0"),
                credit=total_amount,
                recipient_id=vendor.id,
                description=f"Paid via {pay_acc.name} ({payload.payment_method.value})",
            ),
        ],
        source_type=JournalSourceType.VENDOR_PAYMENT,
        source_id=str(payment_id),
        source_reference=payment_number,
        actor_id=actor_id,
        branch_id=doc_branch_id,
        commit=False,
    )

    payment = VendorPayment(
        branch_id=doc_branch_id,
        id=payment_id,
        payment_number=payment_number,
        vendor_id=vendor.id,
        payment_date=pay_date,
        payment_account_id=pay_acc.id,
        payment_method=payload.payment_method.value,
        reference_number=(payload.reference_number.strip() if payload.reference_number else None),
        total_amount=total_amount,
        status="posted",
        notes=payload.notes,
        journal_entry_id=je.id,
        created_by=actor_id,
        allocations=alloc_rows,
    )
    db.add(payment)
    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_payment.create",
        entity_type="vendor_payment",
        entity_id=str(payment_id),
        details={
            "payment_number": payment_number,
            "vendor_id": str(vendor.id),
            "total_amount": str(total_amount),
            "bills": bill_labels,
        },
    )
    db.flush()
    db.expire_all()
    out = get_vendor_payment(db, payment_id, scope=scope)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="vendor_payment_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return out


def reverse_vendor_payment(
    db: Session,
    payment_id: uuid.UUID,
    payload: VendorPaymentReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> VendorPaymentOut:
    _assert_payment_in_scope(db, scope, payment_id, for_write=True)
    payment = db.scalar(
        select(VendorPayment)
        .options(selectinload(VendorPayment.allocations))
        .where(VendorPayment.id == payment_id)
        .with_for_update(of=VendorPayment)
    )
    if payment is None:
        raise NotFoundError("Vendor payment not found")
    if payment.status == "reversed":
        raise ConflictError("Vendor payment is already reversed")

    bill_ids = sorted({a.bill_id for a in payment.allocations}, key=str)
    locked_bills: dict[uuid.UUID, VendorBill] = {
        b.id: b
        for b in db.scalars(
            select(VendorBill)
            .where(VendorBill.id.in_(bill_ids))
            .order_by(VendorBill.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    }
    for alloc in payment.allocations:
        bill = locked_bills[alloc.bill_id]
        bill.amount_paid = quantize_money(
            max(Decimal("0"), bill.amount_paid - alloc.amount_applied)
        )
        settled = bill.amount_paid + bill.amount_credited
        if settled >= bill.total:
            bill.status = VendorBillStatus.PAID.value
        elif settled > Decimal("0"):
            bill.status = VendorBillStatus.PARTIALLY_PAID.value
        else:
            bill.status = VendorBillStatus.POSTED.value

    bootstrap_accounting_defaults(db)
    ap_acc_id = get_settings_for_account_resolution(db)["ap"]
    assert ap_acc_id is not None

    rev_je = create_and_post_journal_entry(
        db,
        entry_date=reversal_date(db, payment.journal_entry_id, payload.reversal_date),
        memo=f"Reverse Vendor Payment {payment.payment_number}: {payload.reason.strip()}",
        lines=[
            JournalLineInput(
                account_id=payment.payment_account_id,
                debit=payment.total_amount,
                credit=Decimal("0"),
                recipient_id=payment.vendor_id,
                description=f"Restore bank/cash on reversal of {payment.payment_number}",
            ),
            JournalLineInput(
                account_id=ap_acc_id,
                debit=Decimal("0"),
                credit=payment.total_amount,
                recipient_id=payment.vendor_id,
                description=f"Restore AP on reversal of {payment.payment_number}",
            ),
        ],
        source_type=JournalSourceType.REVERSAL,
        source_id=str(payment.id),
        source_reference=payment.payment_number,
        reversed_entry_id=payment.journal_entry_id,
        actor_id=actor_id,
        branch_id=payment.branch_id,
        commit=False,
    )
    orig_je = db.get(JournalEntry, payment.journal_entry_id)
    if orig_je is not None:
        orig_je.status = JournalStatus.REVERSED.value

    payment.status = "reversed"
    payment.reversal_journal_entry_id = rev_je.id
    payment.reversed_by = actor_id
    payment.reversed_at = datetime.now(UTC)
    payment.reversal_reason = payload.reason.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="vendor_payment.reverse",
        entity_type="vendor_payment",
        entity_id=str(payment.id),
        details={"payment_number": payment.payment_number, "reason": payment.reversal_reason},
    )
    db.commit()
    return get_vendor_payment(db, payment.id, scope=scope)



# ─────────────────────────────────────────────────────────────────────────────
# AP & GRNI Control Reconciliation
# ─────────────────────────────────────────────────────────────────────────────


def reconcile_payables(db: Session) -> PayablesReconciliationOut:
    """Verify AP Control (2000), GRNI (2100), Unbilled Clearing and vendor advances match their
    subledgers."""
    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ap_acc = db.get(Account, acc_defaults["ap"]) if acc_defaults["ap"] else None
    grni_acc = db.get(Account, acc_defaults["grni"]) if acc_defaults["grni"] else None

    ap_gl_balance = quantize_money(ap_acc.current_balance) if ap_acc else Decimal("0")
    grni_gl_balance = quantize_money(grni_acc.current_balance) if grni_acc else Decimal("0")

    open_bills = db.scalars(
        select(VendorBill).where(
            VendorBill.status.in_(
                [
                    VendorBillStatus.POSTED.value,
                    VendorBillStatus.PARTIALLY_PAID.value,
                    VendorBillStatus.PAID.value,
                ]
            )
        )
    ).all()
    open_bills_balance = quantize_money(
        sum((_compute_bill_balance_due(b) for b in open_bills), Decimal("0"))
    )

    unlinked_ap_raw = db.scalar(
        select(func.coalesce(func.sum(PurchaseReturnLine.line_total), 0))
        .join(PurchaseReturn, PurchaseReturnLine.purchase_return_id == PurchaseReturn.id)
        .where(
            PurchaseReturn.status == "posted",
            PurchaseReturn.vendor_bill_id.is_(None),
            PurchaseReturnLine.credit_target == "ap",
        )
    )
    unlinked_vendor_ap_credits = quantize_money(Decimal(unlinked_ap_raw or 0))
    subledger_ap_balance = quantize_money(open_bills_balance - unlinked_vendor_ap_credits)
    ap_variance = quantize_money(subledger_ap_balance - ap_gl_balance)

    rls = db.scalars(select(PurchaseOrderReceiptLine)).all()
    unbilled_receipts_value = quantize_money(
        sum(
            (
                max(
                    Decimal("0"),
                    rl.quantity_received - rl.quantity_returned - rl.quantity_billed,
                )
                * rl.unit_cost
                for rl in rls
            ),
            Decimal("0"),
        )
    )
    grni_variance = quantize_money(unbilled_receipts_value - grni_gl_balance)
    clearing_id = acc_defaults["unbilled_clearing"]
    clearing_acc = db.get(Account, clearing_id) if clearing_id else None
    clearing_gl_balance = (
        quantize_money(clearing_acc.current_balance) if clearing_acc else Decimal("0")
    )
    billed_not_received_value = quantize_money(
        sum(
            (value for quantity, value in prebilled_by_po_item(db).values() if quantity > 0),
            Decimal("0"),
        )
    )
    clearing_variance = quantize_money(billed_not_received_value - clearing_gl_balance)
    advances_gl_balance, open_advances_balance = advances_reconciliation(db)
    advances_variance = quantize_money(open_advances_balance - advances_gl_balance)

    return PayablesReconciliationOut(
        ap_gl_balance=ap_gl_balance,
        open_bills_balance=open_bills_balance,
        unlinked_vendor_ap_credits=unlinked_vendor_ap_credits,
        subledger_ap_balance=subledger_ap_balance,
        ap_variance=ap_variance,
        is_ap_reconciled=(ap_variance == Decimal("0")),
        grni_gl_balance=grni_gl_balance,
        unbilled_receipts_value=unbilled_receipts_value,
        grni_variance=grni_variance,
        is_grni_reconciled=(grni_variance == Decimal("0")),
        clearing_gl_balance=clearing_gl_balance,
        billed_not_received_value=billed_not_received_value,
        clearing_variance=clearing_variance,
        is_clearing_reconciled=(clearing_variance == Decimal("0")),
        advances_gl_balance=advances_gl_balance,
        open_advances_balance=open_advances_balance,
        advances_variance=advances_variance,
        is_advances_reconciled=(advances_variance == Decimal("0")),
    )
