"""Purchase order lifecycle, receiving into stock, and low-stock reorder service."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    ItemStatus,
    ItemType,
    JournalSourceType,
    MovementReferenceType,
    MovementType,
    PurchaseOrderStatus,
    VendorBillStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.po_rules import validate_po_transition
from app.models.accounting import Account
from app.models.auth import User
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement
from app.models.payables import VendorBill, VendorBillLine
from app.models.purchasing import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptLine,
)
from app.models.shipment import Recipient
from app.schemas.accounting import JournalLineInput
from app.schemas.purchasing import (
    PurchaseOrderCancelRequest,
    PurchaseOrderCreateRequest,
    PurchaseOrderDetailOut,
    PurchaseOrderItemInput,
    PurchaseOrderItemOut,
    PurchaseOrderReceiptLineOut,
    PurchaseOrderReceiptOut,
    PurchaseOrderReceiveRequest,
    PurchaseOrderSummaryOut,
    PurchaseOrderUpdateDraftRequest,
    ReorderSuggestionOut,
)
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_location_in_scope,
    assert_record_in_scope,
    branch_codes,
    default_location_for_branch,
)
from app.services.catalogue_service import list_items_with_stock
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    create_received_serial_units,
    lock_or_create_balance,
    quantize_cost,
    update_weighted_average_cost,
    validate_received_serials,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.unit_service import (
    LineEntry,
    cost_out,
    hold_items,
    resolve_entry,
    snapshot_of,
)
from app.services.vendor_advance_service import (
    list_advances,
    open_po_advance_balance,
    po_advance_totals,
    record_advance_locked,
)


def _resolve_supplier(
    db: Session, *, vendor_id: uuid.UUID | None, supplier_name: str | None
) -> tuple[uuid.UUID | None, str]:
    resolved_name = supplier_name.strip() if supplier_name and supplier_name.strip() else ""
    if vendor_id is not None:
        vendor = db.get(Recipient, vendor_id)
        if vendor is None:
            raise NotFoundError("Selected vendor/supplier not found")
        if vendor.is_archived:
            raise ValidationDomainError(f"Vendor '{vendor.name}' is archived")
        if not resolved_name:
            resolved_name = vendor.company_name or vendor.name
        return vendor.id, resolved_name

    if not resolved_name:
        raise ValidationDomainError("Select a vendor or enter a supplier name")
    return None, resolved_name


def _resolve_destination(
    db: Session, scope: BranchScope, location_id: uuid.UUID | None
) -> Location:
    """Destination/receiving location: must be an active location of the active branch."""
    if location_id is None:
        return default_location_for_branch(db, scope.require_write_branch())
    loc = assert_location_in_scope(
        db, scope, location_id, for_write=True, message="Active storage location not found"
    )
    if not loc.is_active:
        raise NotFoundError("Active storage location not found")
    return loc


def _assert_po_in_scope(
    db: Session, scope: BranchScope, po_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for purchase orders outside the scope; mutations act only in the PO's branch."""
    branch_id = db.scalar(select(PurchaseOrder.branch_id).where(PurchaseOrder.id == po_id))
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Purchase order not found"
    )


def _assert_can_order(item: InventoryItem) -> None:
    """New orders are for active items only; orders placed earlier can still be received."""
    if item.status != ItemStatus.ACTIVE.value:
        raise ValidationDomainError(f"Item '{item.sku}' is {item.status} and cannot be ordered")


def _apply_po_draft_items(
    db: Session, po: PurchaseOrder, items_input: list[PurchaseOrderItemInput]
) -> None:
    if not items_input:
        raise ValidationDomainError("Purchase order requires at least one item")
    for old_item in list(po.items):
        db.delete(old_item)
    db.flush()

    hold_items(db, (line.item_id for line in items_input))
    seen_items: set[uuid.UUID] = set()
    for line in items_input:
        if line.item_id in seen_items:
            raise ValidationDomainError("Duplicate item in purchase order lines")
        seen_items.add(line.item_id)

        item = db.get(InventoryItem, line.item_id)
        if item is None or item.is_archived:
            raise NotFoundError(f"Active item {line.item_id} not found")
        _assert_can_order(item)
        entered = resolve_entry(
            db,
            item,
            quantity=line.quantity_ordered,
            price=line.unit_cost,
            entry=line.entry,
            is_purchase=True,
        )

        db.add(
            PurchaseOrderItem(
                purchase_order_id=po.id,
                item_id=item.id,
                quantity_ordered=entered.quantity,
                quantity_received=Decimal("0"),
                unit_cost=entered.unit_price,
                line_total=entered.gross,
                **entered.columns("entered_unit_cost"),
                notes=line.notes,
            )
        )


def create_purchase_order(
    db: Session,
    payload: PurchaseOrderCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
) -> PurchaseOrderDetailOut:
    """Create a Draft (or immediately Ordered) Purchase Order, optionally with an advance.

    The PO belongs to the active write branch; its destination must be in that branch.
    """
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="purchase_order_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return PurchaseOrderDetailOut.model_validate(cached)
    if payload.advance is not None:
        if actor_role is not None and not has_permission(actor_role, "purchase_orders:advance"):
            raise ForbiddenError("Recording vendor advances requires purchase_orders:advance")
        if not payload.submit_immediately:
            raise ValidationDomainError(
                "An advance can only be paid on a submitted order; submit the PO or remove "
                "the advance"
            )
        if payload.vendor_id is None:
            raise ValidationDomainError("Select a saved vendor to pay an advance")
    vendor_id, supplier_name = _resolve_supplier(
        db, vendor_id=payload.vendor_id, supplier_name=payload.supplier_name
    )
    dest_loc = _resolve_destination(db, scope, payload.destination_location_id)
    sys_settings = get_system_settings(db)
    po_number = next_sequence_codes(db, prefix=sys_settings.po_prefix, count=1)[0]

    now = datetime.now(UTC)
    initial_status = (
        PurchaseOrderStatus.ORDERED.value
        if payload.submit_immediately
        else PurchaseOrderStatus.DRAFT.value
    )
    po = PurchaseOrder(
        branch_id=branch_id,
        po_number=po_number,
        vendor_id=vendor_id,
        supplier_name=supplier_name,
        destination_location_id=dest_loc.id,
        status=initial_status,
        order_date=date.today() if payload.submit_immediately else None,
        expected_date=payload.expected_date,
        supplier_ref=payload.supplier_ref.strip() if payload.supplier_ref else None,
        notes=payload.notes,
        created_by=actor_id,
        ordered_by=actor_id if payload.submit_immediately else None,
        ordered_at=now if payload.submit_immediately else None,
    )
    db.add(po)
    db.flush()

    _apply_po_draft_items(db, po, payload.items)
    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_order.create",
        entity_type="purchase_order",
        entity_id=str(po.id),
        details={
            "po_number": po.po_number,
            "supplier_name": po.supplier_name,
            "status": initial_status,
        },
    )
    db.flush()
    if payload.advance is not None:
        # Same transaction: the PO and its advance are saved together or not at all.
        record_advance_locked(db, po, payload.advance, actor_id=actor_id)
    db.expire_all()
    detail = get_purchase_order_detail(db, po.id, scope=scope)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="purchase_order_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=detail.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return detail


def update_draft_purchase_order(
    db: Session,
    po_id: uuid.UUID,
    payload: PurchaseOrderUpdateDraftRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> PurchaseOrderDetailOut:
    """Update supplier, metadata, or line items on a Draft Purchase Order."""
    _assert_po_in_scope(db, scope, po_id, for_write=True)
    po = db.scalar(
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.items))
        .where(PurchaseOrder.id == po_id)
        .with_for_update(of=PurchaseOrder)
    )
    if po is None:
        raise NotFoundError("Purchase order not found")
    if po.status != PurchaseOrderStatus.DRAFT.value:
        raise ConflictError("Only draft purchase orders can be edited")

    if "vendor_id" in payload.model_fields_set or "supplier_name" in payload.model_fields_set:
        vid = payload.vendor_id if "vendor_id" in payload.model_fields_set else po.vendor_id
        sname = (
            payload.supplier_name
            if "supplier_name" in payload.model_fields_set
            else po.supplier_name
        )
        po.vendor_id, po.supplier_name = _resolve_supplier(
            db, vendor_id=vid, supplier_name=sname
        )

    if payload.destination_location_id is not None:
        dest_loc = _resolve_destination(db, scope, payload.destination_location_id)
        po.destination_location_id = dest_loc.id
    if "expected_date" in payload.model_fields_set:
        po.expected_date = payload.expected_date
    if "supplier_ref" in payload.model_fields_set:
        po.supplier_ref = payload.supplier_ref.strip() if payload.supplier_ref else None
    if "notes" in payload.model_fields_set:
        po.notes = payload.notes
    if payload.items is not None:
        _apply_po_draft_items(db, po, payload.items)

    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_order.update_draft",
        entity_type="purchase_order",
        entity_id=str(po.id),
        details={"po_number": po.po_number},
    )
    db.commit()
    db.expire_all()
    return get_purchase_order_detail(db, po.id, scope=scope)


def submit_purchase_order(
    db: Session, po_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> PurchaseOrderDetailOut:
    """Move a Draft PO to Ordered so quantities count toward On Order stock."""
    _assert_po_in_scope(db, scope, po_id, for_write=True)
    po = db.scalar(
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.items))
        .where(PurchaseOrder.id == po_id)
        .with_for_update(of=PurchaseOrder)
    )
    if po is None:
        raise NotFoundError("Purchase order not found")

    validate_po_transition(po.status, PurchaseOrderStatus.ORDERED)
    if not po.items:
        raise ValidationDomainError("Cannot submit an empty purchase order")
    for line in po.items:
        _assert_can_order(line.item)

    po.status = PurchaseOrderStatus.ORDERED.value
    po.order_date = po.order_date or date.today()
    po.ordered_by = actor_id
    po.ordered_at = datetime.now(UTC)

    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_order.submit",
        entity_type="purchase_order",
        entity_id=str(po.id),
        details={"po_number": po.po_number},
    )
    db.commit()
    db.expire_all()
    return get_purchase_order_detail(db, po.id, scope=scope)


def cancel_purchase_order(
    db: Session,
    po_id: uuid.UUID,
    payload: PurchaseOrderCancelRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> PurchaseOrderDetailOut:
    """Cancel remaining open quantities on a PO (already received batches stay in ledger)."""
    _assert_po_in_scope(db, scope, po_id, for_write=True)
    po = db.scalar(
        select(PurchaseOrder).where(PurchaseOrder.id == po_id).with_for_update()
    )
    if po is None:
        raise NotFoundError("Purchase order not found")

    prev_status, next_status = validate_po_transition(po.status, PurchaseOrderStatus.CANCELLED)
    unused_advance = open_po_advance_balance(db, po.id)
    if unused_advance > Decimal("0"):
        raise ConflictError(
            f"{po.po_number} has {unused_advance} of unused vendor advance; record the "
            "vendor's refund (or apply it to a bill) before cancelling"
        )
    po.status = next_status.value
    if payload.reason and payload.reason.strip():
        suffix = f"[Cancelled: {payload.reason.strip()}]"
        po.notes = f"{po.notes}\n{suffix}".strip() if po.notes else suffix

    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_order.cancel",
        entity_type="purchase_order",
        entity_id=str(po.id),
        details={
            "po_number": po.po_number,
            "previous_status": prev_status.value,
            "reason": payload.reason,
        },
    )
    db.commit()
    db.expire_all()
    return get_purchase_order_detail(db, po.id, scope=scope)


def delete_draft_purchase_order(
    db: Session, po_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> None:
    """Permanently delete a Draft PO."""
    _assert_po_in_scope(db, scope, po_id, for_write=True)
    po = db.scalar(
        select(PurchaseOrder).where(PurchaseOrder.id == po_id).with_for_update()
    )
    if po is None:
        raise NotFoundError("Purchase order not found")
    if po.status != PurchaseOrderStatus.DRAFT.value:
        raise ConflictError("Only draft purchase orders can be deleted; cancel it instead.")
    po_number = po.po_number
    db.delete(po)
    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_order.delete",
        entity_type="purchase_order",
        entity_id=str(po_id),
        details={"po_number": po_number},
    )
    db.commit()


def prebilled_by_po_item(
    db: Session, po_item_id: uuid.UUID | None = None
) -> dict[uuid.UUID, tuple[Decimal, Decimal]]:
    """Quantity and value billed BEFORE receipt (sitting in Unbilled Clearing) and not yet
    received, per PO item.

    In: ``unreceived_excess_qty/value`` of posted bill lines. Out: ``prebilled_qty/value`` of
    receipt lines, and for a reversed bill its quantity and ``clearing_released_value``.
    """
    is_reversed = VendorBill.status == VendorBillStatus.REVERSED.value
    bill_po_item = func.coalesce(VendorBillLine.po_item_id, PurchaseOrderReceiptLine.po_item_id)
    billed = (
        select(
            bill_po_item,
            func.sum(case((is_reversed, 0), else_=VendorBillLine.unreceived_excess_qty)),
            func.sum(
                VendorBillLine.unreceived_excess_value
                - case((is_reversed, VendorBillLine.clearing_released_value), else_=0)
            ),
        )
        .join(VendorBill, VendorBill.id == VendorBillLine.bill_id)
        .outerjoin(
            PurchaseOrderReceiptLine,
            PurchaseOrderReceiptLine.id == VendorBillLine.po_receipt_line_id,
        )
        .where(
            VendorBill.status != VendorBillStatus.DRAFT.value,
            VendorBillLine.unreceived_excess_qty > Decimal("0"),
            bill_po_item.is_not(None),
        )
        .group_by(bill_po_item)
    )
    settled = (
        select(
            PurchaseOrderReceiptLine.po_item_id,
            -func.sum(PurchaseOrderReceiptLine.prebilled_qty),
            -func.sum(PurchaseOrderReceiptLine.prebilled_value),
        )
        .where(PurchaseOrderReceiptLine.prebilled_qty > Decimal("0"))
        .group_by(PurchaseOrderReceiptLine.po_item_id)
    )
    if po_item_id is not None:
        billed = billed.where(bill_po_item == po_item_id)
        settled = settled.where(PurchaseOrderReceiptLine.po_item_id == po_item_id)
    totals: dict[uuid.UUID, tuple[Decimal, Decimal]] = {}
    for stmt in (billed, settled):
        for key, quantity, value in db.execute(stmt).tuples():
            q, v = totals.get(key, (Decimal("0"), Decimal("0")))
            totals[key] = (q + quantity, quantize_money(v + value))
    return totals


def prebilled_outstanding(db: Session, po_item_id: uuid.UUID) -> tuple[Decimal, Decimal]:
    """``prebilled_by_po_item`` for one PO item."""
    return prebilled_by_po_item(db, po_item_id).get(po_item_id, (Decimal("0"), Decimal("0")))


def receive_purchase_order_items(
    db: Session,
    po_id: uuid.UUID,
    payload: PurchaseOrderReceiveRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
) -> PurchaseOrderDetailOut:
    """Atomically receive partial or full PO quantities into inventory, update WAC, and post GL.

    The receipt belongs to the PO's branch: the active write branch must be the PO's branch
    (404 otherwise) and the receiving location must be in it (422 for another branch).
    """
    _assert_po_in_scope(db, scope, po_id, for_write=True)
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    cached = acquire_idempotency_guard(
        db, scope=f"po_rec:{po_id}", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return PurchaseOrderDetailOut.model_validate(cached)

    po = db.scalar(
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.items).selectinload(PurchaseOrderItem.item))
        .where(PurchaseOrder.id == po_id)
        .with_for_update(of=PurchaseOrder)
    )
    if po is None:
        raise NotFoundError("Purchase order not found")
    if po.status not in {
        PurchaseOrderStatus.ORDERED.value,
        PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
    }:
        raise ConflictError(
            f"Purchase order '{po.po_number}' with status '{po.status}' cannot receive items"
        )

    eff_receipt_date = payload.receipt_date or date.today()
    recv_loc = _resolve_destination(db, scope, payload.location_id or po.destination_location_id)
    po_items_by_id = {pi.id: pi for pi in po.items}
    hold_items(
        db,
        (
            po_items_by_id[line.po_item_id].item_id
            for line in payload.lines
            if line.po_item_id in po_items_by_id
        ),
    )

    seen_lines: set[uuid.UUID] = set()
    validated_lines: list[tuple[PurchaseOrderItem, LineEntry, list[str]]] = []
    has_over_receive = False
    for req_line in payload.lines:
        if req_line.po_item_id in seen_lines:
            raise ValidationDomainError("Duplicate PO item in receive request")
        seen_lines.add(req_line.po_item_id)

        po_item = po_items_by_id.get(req_line.po_item_id)
        if po_item is None:
            raise NotFoundError(f"PO item {req_line.po_item_id} does not belong to this PO")

        entered = resolve_entry(
            db,
            po_item.item,
            quantity=req_line.quantity_received,
            price=req_line.unit_cost,
            entry=req_line.entry,
            default_base_price=po_item.unit_cost,
            sources=(snapshot_of(po_item),),
            is_purchase=True,
        )
        remaining = max(Decimal("0"), po_item.quantity_ordered - po_item.quantity_received)
        if entered.quantity > remaining:
            if not payload.allow_over_receive:
                raise ConflictError(
                    f"Cannot receive {entered.quantity} for {po_item.item.sku}: "
                    f"only {remaining} remaining on {po.po_number}"
                )
            has_over_receive = True

        if po_item.item.item_type == ItemType.SERVICE.value:
            if req_line.serial_numbers:
                raise ValidationDomainError(
                    f"Service item '{po_item.item.sku}' cannot accept serial numbers"
                )
            cleaned_serials: list[str] = []
        else:
            cleaned_serials = validate_received_serials(
                db,
                item=po_item.item,
                quantity=entered.quantity,
                serial_numbers=req_line.serial_numbers,
                actor_id=actor_id,
            )
        validated_lines.append((po_item, entered, cleaned_serials))

    over_receive_reason_clean: str | None = None
    if has_over_receive:
        if actor_role is not None and not has_permission(
            actor_role, "purchase_orders:over_receive"
        ):
            raise ForbiddenError(
                "Over-receiving beyond PO ordered quantity requires purchase_orders:over_receive"
            )
        if not payload.over_receive_reason or len(payload.over_receive_reason.strip()) < 3:
            raise ValidationDomainError(
                "over_receive_reason (at least 3 characters) is required when over-receiving a PO"
            )
        over_receive_reason_clean = payload.over_receive_reason.strip()

    # Ensure Chart of Accounts defaults and open accounting period exist
    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    op_exp_acc_id = db.scalar(select(Account.id).where(Account.code == "6000"))

    # Lock PO item rows (serialises against concurrent bill posting on the same PO items)
    db.flush()
    db.scalars(
        select(PurchaseOrderItem)
        .where(PurchaseOrderItem.id.in_([pi.id for pi, _entered, _serials in validated_lines]))
        .order_by(PurchaseOrderItem.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()

    # Lock inventory balances for physical items in deterministic item_id order
    for po_item, _entered, _serials in sorted(validated_lines, key=lambda x: str(x[0].item_id)):
        if po_item.item.item_type != ItemType.SERVICE.value:
            lock_or_create_balance(db, item_id=po_item.item_id, location_id=recv_loc.id)

    receipt_number = next_sequence_codes(db, prefix="QST-RCV", count=1)[0]
    receipt = PurchaseOrderReceipt(
        branch_id=po.branch_id,
        purchase_order_id=po.id,
        receipt_number=receipt_number,
        location_id=recv_loc.id,
        receipt_date=eff_receipt_date,
        supplier_invoice_ref=(
            payload.supplier_invoice_ref.strip() if payload.supplier_invoice_ref else None
        ),
        notes=payload.notes,
        over_received_approved_by=actor_id if has_over_receive else None,
        over_receive_reason=over_receive_reason_clean,
        received_by=actor_id,
    )
    db.add(receipt)
    db.flush()

    inv_ref = f"{po.po_number} / {receipt_number}"
    if receipt.supplier_invoice_ref:
        inv_ref = f"{inv_ref} ({receipt.supplier_invoice_ref})"

    je_lines: list[JournalLineInput] = []
    total_grni_val = Decimal("0")
    created_movements: list[StockMovement] = []
    unbilled_clearing_id = acc_defaults["unbilled_clearing"]
    ppv_acc_id = acc_defaults["ppv"]

    for po_item, entered, req_serials in validated_lines:
        item = po_item.item
        # Stock and GRNI are valued at base quantity x base cost, also for cartons.
        qty_recv, eff_cost = entered.quantity, entered.unit_price
        movement_id: uuid.UUID | None = None
        if item.item_type == ItemType.SERVICE.value:
            if req_serials:
                raise ValidationDomainError(
                    f"Service item '{item.sku}' cannot accept serial numbers"
                )
            item.unit_cost = quantize_cost(eff_cost)
            if item.is_recurring:
                from app.services.subscription_service import create_subscription_record

                whole_periods = (
                    int(qty_recv)
                    if qty_recv == qty_recv.to_integral_value() and qty_recv >= 1
                    else 1
                )
                create_subscription_record(
                    db,
                    service_item=item,
                    recipient_id=po.vendor_id,
                    party_name=po.supplier_name,
                    direction="vendor",
                    reference_label=receipt.supplier_invoice_ref or po.supplier_ref or po.po_number,
                    billing_period_months=item.billing_period_months or 12,
                    periods_per_cycle=whole_periods,
                    start_date=po.order_date or eff_receipt_date,
                    next_renewal_date=None,
                    recurring_cost=eff_cost,
                    recurring_price=item.selling_price,
                    auto_renew=True,
                    notes=payload.notes or f"Vendor renewal from PO {po.po_number}",
                    actor_id=actor_id,
                    source_po_id=po.id,
                )
            debit_acc_id = item.expense_account_id or op_exp_acc_id
        else:
            update_weighted_average_cost(
                db,
                item=item,
                added_qty=qty_recv,
                incoming_unit_cost=eff_cost,
                location_id=recv_loc.id,
            )
            movement = apply_stock_movement(
                db,
                item=item,
                location_id=recv_loc.id,
                quantity_delta=qty_recv,
                movement_type=MovementType.PURCHASE_RECEIVE,
                performed_by=actor_id,
                dest_location_id=recv_loc.id,
                reference_type=MovementReferenceType.RECEIPT,
                reference_id=inv_ref,
                unit_cost=eff_cost,
                total_cost=quantize_cost(qty_recv * eff_cost),
                reason=payload.notes or f"Received via {receipt_number} on {po.po_number}",
                lock_already_held=True,
            )
            db.flush()
            movement_id = movement.id
            created_movements.append(movement)
            create_received_serial_units(
                db,
                item=item,
                location=recv_loc,
                quantity=qty_recv,
                serial_numbers=req_serials,
                source_movement_id=movement.id,
                actor_id=actor_id,
            )
            debit_acc_id = (
                item.inventory_account_id
                or recv_loc.inventory_account_id
                or acc_defaults["inventory"]
            )

        line_val = quantize_money(qty_recv * eff_cost)

        # Settle any quantity that was billed before it was received (Unbilled Clearing)
        # so the same goods cannot be billed a second time against this receipt.
        consume_q = Decimal("0")
        consume_v = Decimal("0")
        pre_q, pre_v = prebilled_outstanding(db, po_item.id)
        if pre_q > Decimal("0") and debit_acc_id is not None:
            if unbilled_clearing_id is None or ppv_acc_id is None:
                raise ValidationDomainError(
                    "Unbilled Clearing / PPV GL accounts are not configured"
                )
            consume_q = min(qty_recv, pre_q)
            consume_v = (
                pre_v if consume_q == pre_q else quantize_money(pre_v * consume_q / pre_q)
            )
        consumed_receipt_val = (
            line_val if consume_q == qty_recv else quantize_money(consume_q * eff_cost)
        )
        grni_val = line_val - consumed_receipt_val

        if line_val > Decimal("0") and debit_acc_id is not None:
            je_lines.append(
                JournalLineInput(
                    account_id=debit_acc_id,
                    debit=line_val,
                    credit=Decimal("0"),
                    recipient_id=po.vendor_id,
                    location_id=recv_loc.id,
                    item_id=item.id,
                    description=(
                        f"{item.sku} received on {receipt_number} ({qty_recv} @ {eff_cost})"
                    ),
                )
            )
            total_grni_val += grni_val
        if consume_q > Decimal("0"):
            assert unbilled_clearing_id is not None and ppv_acc_id is not None
            if consume_v != Decimal("0"):
                # Negative only after a bill reversal made before phase 33 took out too much.
                je_lines.append(
                    JournalLineInput(
                        account_id=unbilled_clearing_id,
                        debit=max(-consume_v, Decimal("0")),
                        credit=max(consume_v, Decimal("0")),
                        recipient_id=po.vendor_id,
                        location_id=recv_loc.id,
                        item_id=item.id,
                        description=(
                            f"Settle pre-billed {consume_q} {item.sku} on {receipt_number}"
                        ),
                    )
                )
            variance = quantize_money(consume_v - consumed_receipt_val)
            if variance != Decimal("0"):
                je_lines.append(
                    JournalLineInput(
                        account_id=ppv_acc_id,
                        debit=variance if variance > 0 else Decimal("0"),
                        credit=abs(variance) if variance < 0 else Decimal("0"),
                        recipient_id=po.vendor_id,
                        location_id=recv_loc.id,
                        item_id=item.id,
                        description=(
                            f"Pre-billed price variance {item.sku} on {receipt_number}"
                        ),
                    )
                )

        po_item.quantity_received += qty_recv
        db.add(
            PurchaseOrderReceiptLine(
                receipt_id=receipt.id,
                po_item_id=po_item.id,
                item_id=item.id,
                stock_movement_id=movement_id,
                quantity_received=qty_recv,
                unit_cost=eff_cost,
                **entered.columns("entered_unit_cost"),
                quantity_billed=consume_q,
                prebilled_qty=consume_q,
                prebilled_value=consume_v,
            )
        )
        db.flush()

    total_grni_val = quantize_money(total_grni_val)
    if total_grni_val > Decimal("0"):
        grni_acc_id = acc_defaults["grni"]
        if grni_acc_id is None:
            raise ValidationDomainError("Default GRNI account is not configured")
        je_lines.append(
            JournalLineInput(
                account_id=grni_acc_id,
                debit=Decimal("0"),
                credit=total_grni_val,
                recipient_id=po.vendor_id,
                location_id=recv_loc.id,
                description=f"GRNI {po.po_number} / {receipt_number}",
            )
        )
    if len(je_lines) >= 2:
        je = create_and_post_journal_entry(
            db,
            entry_date=eff_receipt_date,
            memo=f"Goods Receipt {receipt_number} for PO {po.po_number}",
            lines=je_lines,
            source_type=JournalSourceType.PURCHASE_RECEIPT,
            source_id=str(receipt.id),
            source_reference=receipt_number,
            actor_id=actor_id,
            branch_id=receipt.branch_id,
            commit=False,
        )
        receipt.journal_entry_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je.id

    all_done = all(pi.quantity_received >= pi.quantity_ordered for pi in po.items)
    po.status = (
        PurchaseOrderStatus.RECEIVED.value
        if all_done
        else PurchaseOrderStatus.PARTIALLY_RECEIVED.value
    )

    record_audit(
        db,
        actor_id=actor_id,
        action="purchase_order.receive",
        entity_type="purchase_order",
        entity_id=str(po.id),
        details={
            "po_number": po.po_number,
            "receipt_number": receipt_number,
            "status": po.status,
            "lines": len(validated_lines),
            "over_received": has_over_receive,
            "over_receive_reason": over_receive_reason_clean,
            "journal_entry_id": str(receipt.journal_entry_id) if receipt.journal_entry_id else None,
        },
    )
    db.flush()
    db.expire_all()
    result = get_purchase_order_detail(db, po.id, scope=scope)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope=f"po_rec:{po_id}",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=200,
            response_body=result.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return result


def list_purchase_orders(
    db: Session,
    *,
    status_filter: str | None = None,
    vendor_id: uuid.UUID | None = None,
    search: str | None = None,
    scope: BranchScope,
) -> list[PurchaseOrderSummaryOut]:
    stmt = (
        select(PurchaseOrder)
        .options(
            selectinload(PurchaseOrder.destination_location),
            selectinload(PurchaseOrder.items),
        )
        .order_by(PurchaseOrder.created_at.desc())
    )
    stmt = scope.filter(stmt, PurchaseOrder.branch_id)
    if status_filter:
        stmt = stmt.where(PurchaseOrder.status == status_filter)
    if vendor_id is not None:
        stmt = stmt.where(PurchaseOrder.vendor_id == vendor_id)
    if search and search.strip():
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            PurchaseOrder.po_number.ilike(term)
            | PurchaseOrder.supplier_name.ilike(term)
            | PurchaseOrder.supplier_ref.ilike(term)
        )

    orders = db.scalars(stmt).all()
    codes = branch_codes(db)
    summaries = [_to_po_summary(po, codes) for po in orders]
    totals = po_advance_totals(db, {s.id: s.total_cost or Decimal("0") for s in summaries})
    return [s.model_copy(update=totals[s.id].model_dump()) for s in summaries]


def _to_po_summary(po: PurchaseOrder, codes: dict[uuid.UUID, str]) -> PurchaseOrderSummaryOut:
    total_ordered = sum((pi.quantity_ordered for pi in po.items), Decimal("0"))
    total_received = sum((pi.quantity_received for pi in po.items), Decimal("0"))
    total_cost = quantize_cost(sum((pi.line_total for pi in po.items), Decimal("0")))
    return PurchaseOrderSummaryOut(
        id=po.id,
        branch_id=po.branch_id,
        branch_code=codes.get(po.branch_id, ""),
        po_number=po.po_number,
        vendor_id=po.vendor_id,
        supplier_name=po.supplier_name,
        destination_location_id=po.destination_location_id,
        destination_location_code=po.destination_location.code,
        status=po.status,
        order_date=po.order_date,
        expected_date=po.expected_date,
        supplier_ref=po.supplier_ref,
        total_ordered_qty=total_ordered,
        total_received_qty=total_received,
        total_cost=total_cost,
        created_at=po.created_at,
    )


def get_purchase_order_detail(
    db: Session, po_id: uuid.UUID, *, scope: BranchScope
) -> PurchaseOrderDetailOut:
    _assert_po_in_scope(db, scope, po_id, for_write=False)
    po = db.scalar(
        select(PurchaseOrder)
        .options(
            selectinload(PurchaseOrder.destination_location),
            selectinload(PurchaseOrder.items).selectinload(PurchaseOrderItem.item),
            selectinload(PurchaseOrder.receipts).selectinload(PurchaseOrderReceipt.location),
            selectinload(PurchaseOrder.receipts)
            .selectinload(PurchaseOrderReceipt.lines)
            .selectinload(PurchaseOrderReceiptLine.item),
        )
        .where(PurchaseOrder.id == po_id)
    )
    if po is None:
        raise NotFoundError("Purchase order not found")

    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    summary = _to_po_summary(po, branch_codes(db))
    totals = po_advance_totals(db, {po.id: summary.total_cost or Decimal("0")})
    summary = summary.model_copy(update=totals[po.id].model_dump())

    return PurchaseOrderDetailOut(
        **summary.model_dump(),
        notes=po.notes,
        created_by=po.created_by,
        created_by_username=users.get(po.created_by, "unknown"),
        ordered_by=po.ordered_by,
        ordered_at=po.ordered_at,
        items=[
            PurchaseOrderItemOut(
                id=pi.id,
                item_id=pi.item_id,
                item_sku=pi.item.sku,
                item_name=pi.item.name,
                item_type=pi.item.item_type,
                unit_of_measure=pi.item.unit_of_measure,
                whole_units_only=pi.item.whole_units_only,
                is_serialized=pi.item.is_serialized,
                quantity_ordered=pi.quantity_ordered,
                quantity_received=pi.quantity_received,
                quantity_remaining=max(Decimal("0"), pi.quantity_ordered - pi.quantity_received),
                quantity_billed=pi.quantity_billed,
                quantity_returned=pi.quantity_returned,
                quantity_unbilled=max(
                    Decimal("0"),
                    pi.quantity_received - pi.quantity_returned - pi.quantity_billed,
                ),
                unit_cost=pi.unit_cost,
                line_total=pi.line_total,
                entry=cost_out(pi),
                notes=pi.notes,
            )
            for pi in po.items
        ],
        receipts=[
            PurchaseOrderReceiptOut(
                id=rec.id,
                branch_id=rec.branch_id,
                receipt_number=rec.receipt_number,
                location_id=rec.location_id,
                location_code=rec.location.code,
                receipt_date=rec.receipt_date,
                supplier_invoice_ref=rec.supplier_invoice_ref,
                notes=rec.notes,
                journal_entry_id=rec.journal_entry_id,
                over_received_approved_by=rec.over_received_approved_by,
                over_received_approved_by_username=(
                    users.get(rec.over_received_approved_by)
                    if rec.over_received_approved_by
                    else None
                ),
                over_receive_reason=rec.over_receive_reason,
                received_by=rec.received_by,
                received_by_username=users.get(rec.received_by, "unknown"),
                created_at=rec.created_at,
                lines=[
                    PurchaseOrderReceiptLineOut(
                        id=rl.id,
                        po_item_id=rl.po_item_id,
                        item_id=rl.item_id,
                        item_sku=rl.item.sku,
                        item_name=rl.item.name,
                        stock_movement_id=rl.stock_movement_id,
                        quantity_received=rl.quantity_received,
                        quantity_billed=rl.quantity_billed,
                        quantity_returned=rl.quantity_returned,
                        quantity_unbilled=max(
                            Decimal("0"),
                            rl.quantity_received - rl.quantity_returned - rl.quantity_billed,
                        ),
                        quantity_returnable=max(
                            Decimal("0"), rl.quantity_received - rl.quantity_returned
                        ),
                        unit_cost=rl.unit_cost,
                        line_cost=quantize_cost(rl.quantity_received * rl.unit_cost),
                        entry=cost_out(rl),
                    )
                    for rl in rec.lines
                ],
            )
            for rec in po.receipts
        ],
        advances=list_advances(db, purchase_order_id=po.id),
    )


def get_reorder_suggestions(db: Session, *, scope: BranchScope) -> list[ReorderSuggestionOut]:
    """Return active items whose (available + on_order) is at or below min_stock_threshold.

    Stock totals cover the scope's branches (a branch reorders for its own stock)."""
    items, _total = list_items_with_stock(db, page=1, page_size=5000, scope=scope)

    suggestions: list[ReorderSuggestionOut] = []
    for item in items:
        if item.item_type == ItemType.SERVICE or item.min_stock_threshold <= Decimal("0"):
            continue
        if item.status == ItemStatus.DISCONTINUED:
            continue
        projected = item.total_available + item.total_on_order
        if projected > item.min_stock_threshold:
            continue

        # Suggest topping up to 2x min_stock_threshold (minimum 1)
        raw_qty = max(Decimal("1"), (item.min_stock_threshold * Decimal("2")) - projected)
        suggested_qty = (
            Decimal(int(raw_qty.to_integral_value()))
            if item.whole_units_only
            else raw_qty.quantize(Decimal("0.0001"))
        )
        if suggested_qty < Decimal("1") and item.whole_units_only:
            suggested_qty = Decimal("1")

        suggestions.append(
            ReorderSuggestionOut(
                item_id=item.id,
                sku=item.sku,
                name=item.name,
                item_type=item.item_type.value,
                supplier=item.supplier,
                unit_of_measure=item.unit_of_measure,
                available_loose=item.total_available,
                on_order=item.total_on_order,
                min_stock_threshold=item.min_stock_threshold,
                suggested_order_qty=suggested_qty,
                unit_cost=item.unit_cost,
                estimated_cost=quantize_cost(suggested_qty * (item.unit_cost or Decimal("0"))),
            )
        )
    return suggestions
