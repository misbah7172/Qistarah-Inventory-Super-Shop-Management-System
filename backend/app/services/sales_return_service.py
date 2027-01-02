"""Sales Returns service: good restock at historical COGS vs defective shrinkage + reversal."""

import uuid
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationDomainError
from app.domain.batches import Part, remaining
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    ItemType,
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    ReturnCondition,
    SalesInvoiceStatus,
    SalesReturnStatus,
    SerialStatus,
)
from app.domain.offers import depends_on_quantity, parse_rule, saving
from app.domain.permissions import has_permission
from app.domain.pricing import business_today
from app.models.accounting import JournalEntry
from app.models.auth import User
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement
from app.models.manufacturing import SerialUnit
from app.models.sales import (
    CustomerRefund,
    SalesInvoice,
    SalesInvoiceLine,
    SalesReturn,
    SalesReturnLine,
)
from app.schemas.accounting import JournalLineInput
from app.schemas.batches import BatchQuantityOut
from app.schemas.sales import (
    CustomerRefundOut,
    SalesReturnCreateRequest,
    SalesReturnLineInput,
    SalesReturnLineOut,
    SalesReturnOut,
    SalesReturnReverseRequest,
)
from app.services import batch_service
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_document_in_branch,
    assert_location_in_scope,
    assert_record_in_scope,
    branch_codes,
)
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    arrived_below_zero,
    lock_item_costs,
    lock_or_create_balance,
    quantize_cost,
    update_weighted_average_cost,
)
from app.services.sales_service import _resolve_customer, returned_batches
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.unit_service import (
    LineEntry,
    ReturnedPart,
    hold_items,
    is_typed_credit,
    price_out,
    resolve_quantity,
    return_credit,
    snapshot_of,
    with_price,
)

LATE = "sales:return_late"


def _assert_return_in_scope(
    db: Session, scope: BranchScope, return_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for sales returns outside the scope; mutations act only in the return's branch."""
    branch_id = db.scalar(select(SalesReturn.branch_id).where(SalesReturn.id == return_id))
    assert_record_in_scope(scope, branch_id, for_write=for_write, message="Sales return not found")


def _to_sales_return_out(
    ret: SalesReturn,
    users: dict[uuid.UUID, str],
    codes: dict[uuid.UUID, str],
    batches: dict[uuid.UUID, list[BatchQuantityOut]],
) -> SalesReturnOut:
    return SalesReturnOut(
        id=ret.id,
        branch_id=ret.branch_id,
        branch_code=codes.get(ret.branch_id, ""),
        return_number=ret.return_number,
        customer_id=ret.customer_id,
        customer_name=ret.customer.name,
        sales_invoice_id=ret.sales_invoice_id,
        invoice_number=ret.sales_invoice.invoice_number,
        location_id=ret.location_id,
        location_code=ret.location.code,
        return_date=ret.return_date,
        reason=ret.reason,
        total_amount=ret.total_amount,
        total_cogs_restored=ret.total_cogs_restored,
        total_shrinkage_loss=ret.total_shrinkage_loss,
        credit_applied_to_invoice=ret.credit_applied_to_invoice,
        credit_used=ret.credit_used,
        credit_left=(
            ret.credit_left if ret.status == SalesReturnStatus.POSTED.value else Decimal("0")
        ),
        exchange_invoice_number=(
            ret.exchange_invoice.invoice_number if ret.exchange_invoice is not None else None
        ),
        refunds=[refund_out(refund) for refund in ret.refunds],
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
            SalesReturnLineOut(
                id=ln.id,
                line_no=ln.line_no,
                item_id=ln.item_id,
                item_sku=ln.item.sku,
                item_name=ln.item.name,
                sales_invoice_line_id=ln.sales_invoice_line_id,
                stock_movement_id=ln.stock_movement_id,
                condition=ln.condition,
                unit_of_measure=ln.item.unit_of_measure,
                quantity=ln.quantity,
                return_unit_price=ln.return_unit_price,
                line_total=ln.line_total,
                entry=price_out(ln),
                cogs_unit_cost=ln.cogs_unit_cost,
                cogs_total=ln.cogs_total,
                serial_numbers=list(ln.serial_numbers or []),
                batches=batches.get(ln.id, []),
            )
            for ln in ret.lines
        ],
    )


def _batches_of(
    db: Session, returns: Iterable[SalesReturn]
) -> dict[uuid.UUID, list[BatchQuantityOut]]:
    return batch_service.describe(
        db, {ln.id: batch_service.from_json(ln.batches) for ret in returns for ln in ret.lines}
    )


def get_sales_return(
    db: Session, return_id: uuid.UUID, *, scope: BranchScope | None = None
) -> SalesReturnOut:
    """One return; with a scope (API reads) a return of another branch is 404."""
    if scope is not None:
        _assert_return_in_scope(db, scope, return_id, for_write=False)
    ret = db.scalar(
        select(SalesReturn)
        .options(
            selectinload(SalesReturn.customer),
            selectinload(SalesReturn.sales_invoice),
            selectinload(SalesReturn.exchange_invoice),
            selectinload(SalesReturn.refunds).selectinload(CustomerRefund.payment_mode),
            selectinload(SalesReturn.location),
            selectinload(SalesReturn.lines).selectinload(SalesReturnLine.item),
        )
        .where(SalesReturn.id == return_id)
    )
    if ret is None:
        raise NotFoundError("Sales return not found")
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    return _to_sales_return_out(ret, users, branch_codes(db), _batches_of(db, [ret]))


def list_sales_returns(
    db: Session, *, customer_id: uuid.UUID | None = None, scope: BranchScope
) -> list[SalesReturnOut]:
    stmt = (
        select(SalesReturn)
        .options(
            selectinload(SalesReturn.customer),
            selectinload(SalesReturn.sales_invoice),
            selectinload(SalesReturn.exchange_invoice),
            selectinload(SalesReturn.refunds).selectinload(CustomerRefund.payment_mode),
            selectinload(SalesReturn.location),
            selectinload(SalesReturn.lines).selectinload(SalesReturnLine.item),
        )
        .order_by(SalesReturn.return_date.desc(), SalesReturn.created_at.desc())
    )
    stmt = scope.filter(stmt, SalesReturn.branch_id)
    if customer_id is not None:
        stmt = stmt.where(SalesReturn.customer_id == customer_id)
    rows = db.scalars(stmt).all()
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    codes = branch_codes(db)
    batches = _batches_of(db, rows)
    return [_to_sales_return_out(r, users, codes, batches) for r in rows]


def _earlier_returns(
    db: Session, inv_line: SalesInvoiceLine, pending: list[SalesReturnLine]
) -> list[ReturnedPart]:
    """Posted returns of an invoice line, and the lines of the return being made."""
    posted = db.execute(
        select(SalesReturnLine.quantity, SalesReturnLine.line_total, SalesReturnLine.price_typed)
        .join(SalesReturn, SalesReturn.id == SalesReturnLine.sales_return_id)
        .where(
            SalesReturnLine.sales_invoice_line_id == inv_line.id,
            SalesReturn.status == SalesReturnStatus.POSTED.value,
        )
    ).tuples()
    return [ReturnedPart(*row) for row in posted] + [
        ReturnedPart(ln.quantity, ln.line_total, ln.price_typed)
        for ln in pending
        if ln.sales_invoice_line_id == inv_line.id
    ]


def _returned_batches(
    db: Session,
    item: InventoryItem,
    inv_line: SalesInvoiceLine,
    ln_in: SalesReturnLineInput,
    entered: LineEntry,
    pending: list[SalesReturnLine],
    *,
    actor_id: uuid.UUID,
) -> list[Part] | None:
    """Batches of the goods that come back; None for an item that does not track them."""
    chosen = batch_service.chosen_parts(db, item, ln_in.batches, entered)
    if not item.tracks_batches:
        return None
    movement_id = inv_line.stock_movement_id
    sold = batch_service.parts_of_movements(db, [movement_id]).get(movement_id or uuid.UUID(int=0))
    if sold is None:
        # Sold before the item tracked batches: nobody knows which one, unless the user does.
        if chosen is not None:
            return chosen
        older = batch_service.placeholder(db, item, actor_id=actor_id)
        return [Part(older.id, entered.quantity)]
    back = returned_batches(db, [inv_line.id]).get(inv_line.id, [])
    for ln in pending:
        if ln.sales_invoice_line_id == inv_line.id:
            back.extend(batch_service.from_json(ln.batches) or [])
    left = remaining(sold, back)
    if chosen is None and sum(left.values(), Decimal("0")) < entered.quantity:
        # An earlier return was made while tracking was off and names no batch.
        left = remaining(sold, [])
    return batch_service.pick_from_line(
        db, item, left, entered.quantity, chosen, what="can still come back from this sale"
    )


def refund_out(refund: CustomerRefund) -> CustomerRefundOut:
    return CustomerRefundOut(
        id=refund.id,
        refund_number=refund.refund_number,
        refund_date=refund.refund_date,
        payment_mode_id=refund.payment_mode_id,
        payment_mode_name=refund.payment_mode.name,
        amount=refund.amount,
        reference_number=refund.reference_number,
        status=refund.status,
        journal_entry_id=refund.journal_entry_id,
        reversal_reason=refund.reversal_reason,
    )


def days_late(db: Session, inv: SalesInvoice, on: date) -> int | None:
    """Days since the sale when they are more than the shop allows for returns, else None."""
    limit = get_system_settings(db).return_days
    days = (on - inv.invoice_date).days
    return days if limit is not None and days > limit else None


def _offer_lines(inv: SalesInvoice, line: SalesInvoiceLine) -> list[SalesInvoiceLine]:
    """The lines of a bill that earned this offer together: one product, one offer."""
    return [
        ln
        for ln in inv.lines
        if ln.promotion_id == line.promotion_id and ln.item_id == line.item_id
    ]


def _credit_of_offer(
    db: Session,
    inv: SalesInvoice,
    inv_line: SalesInvoiceLine,
    returning: Decimal,
    pending: list[SalesReturnLine],
) -> Decimal:
    """Goods of an offer that needs a number of pieces: the customer gets what was paid, less
    what the goods they keep would have cost by themselves under the same offer. One of two cups
    of "buy 1 get 1 free" gives nothing back, both give everything (owner decision).

    The earlier returns are gone through one by one, so the credits never add up to more than
    was paid, and exactly to it when everything is back."""
    assert inv_line.offer is not None
    rule = parse_rule(inv_line.offer["rule"])
    lines = _offer_lines(inv, inv_line)
    paid = sum((ln.line_total for ln in lines), Decimal("0"))
    kept = {ln.id: ln.quantity for ln in lines}

    def due_back() -> Decimal:
        if not any(kept.values()):
            return paid
        parts = [(kept[ln.id], ln.line_subtotal * kept[ln.id] / ln.quantity) for ln in lines]
        other = sum(
            (
                (ln.discount_amount - ln.offer_discount_amount) * kept[ln.id] / ln.quantity
                for ln in lines
            ),
            Decimal("0"),
        )
        worth = sum((value for _, value in parts), Decimal("0")) - saving(rule, parts) - other
        return max(Decimal("0"), paid - quantize_money(worth))

    earlier = db.execute(
        select(
            SalesReturnLine.sales_invoice_line_id,
            SalesReturnLine.quantity,
            SalesReturnLine.line_total,
            SalesReturnLine.price_typed,
        )
        .join(SalesReturn, SalesReturn.id == SalesReturnLine.sales_return_id)
        .where(
            SalesReturnLine.sales_invoice_line_id.in_(kept),
            SalesReturn.status == SalesReturnStatus.POSTED.value,
        )
        .order_by(SalesReturn.created_at, SalesReturn.return_number, SalesReturnLine.line_no)
    ).tuples()
    given = Decimal("0")
    for line_id, quantity, credit, typed in [
        *earlier,
        *(
            (ln.sales_invoice_line_id, ln.quantity, ln.line_total, ln.price_typed)
            for ln in pending
            if ln.sales_invoice_line_id in kept
        ),
    ]:
        kept[line_id] = max(Decimal("0"), kept[line_id] - quantity)
        # A lower price agreed by hand is not given back with a later return.
        given += max(credit, due_back() - given) if typed else credit
    kept[inv_line.id] = max(Decimal("0"), kept[inv_line.id] - returning)
    return max(Decimal("0"), due_back() - given)


def lost_offer(
    inv: SalesInvoice, inv_line: SalesInvoiceLine, returning: Decimal, credit: Decimal
) -> str | None:
    """Name of the offer when these goods give less back than their share of the price."""
    if inv_line.offer is None:
        return None
    share = quantize_money(inv_line.line_total * returning / inv_line.quantity)
    return str(inv_line.offer["name"]) if share - credit > Decimal("0.01") else None


def credit_of_line(
    db: Session,
    inv: SalesInvoice,
    inv_line: SalesInvoiceLine,
    entered: LineEntry,
    pending: list[SalesReturnLine],
) -> Decimal:
    """What the customer gets for these goods: the returned share of the net line total, so
    returns of the whole line credit exactly what was invoiced. Goods of an offer that needs a
    number of pieces: see ``_credit_of_offer``."""
    returnable = max(Decimal("0"), inv_line.quantity - inv_line.quantity_returned)
    if entered.quantity > returnable:
        raise ConflictError(
            f"Cannot return {entered.quantity} of '{inv_line.item.sku}': "
            f"only {returnable} remaining on {inv.invoice_number}"
        )
    if inv_line.offer is not None and depends_on_quantity(parse_rule(inv_line.offer["rule"])):
        return _credit_of_offer(db, inv, inv_line, entered.quantity, pending)
    return return_credit(
        total=inv_line.line_total,
        quantity=inv_line.quantity,
        returned_before=inv_line.quantity_returned,
        returning=entered.quantity,
        earlier=_earlier_returns(db, inv_line, pending),
    )


def create_sales_return(
    db: Session,
    payload: SalesReturnCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
    late_allowed: bool = False,
    also_lock: Iterable[uuid.UUID | None] = (),
    commit: bool = True,
) -> SalesReturnOut:
    """Post a sales return in the active write branch. The invoice must belong to that branch
    (the return keeps the invoice's branch) and so must the restock location.

    ``late_allowed``: the counter has checked the last day for returns and its approval.
    ``also_lock``: accounts of the refund or new bill that follow in the same transaction."""
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="sales_return_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return SalesReturnOut.model_validate(cached)

    customer = _resolve_customer(db, payload.customer_id)
    inv = db.scalar(
        select(SalesInvoice)
        .options(selectinload(SalesInvoice.lines).selectinload(SalesInvoiceLine.item))
        .where(SalesInvoice.id == payload.sales_invoice_id)
        .with_for_update(of=SalesInvoice)
    )
    if inv is None:
        raise NotFoundError("Sales invoice not found")
    assert_document_in_branch(
        scope,
        inv.branch_id,
        branch_id,
        not_found="Sales invoice not found",
        label=f"Invoice '{inv.invoice_number}'",
    )
    if inv.customer_id != customer.id:
        raise ValidationDomainError("Sales invoice belongs to a different customer")
    if inv.status not in {
        SalesInvoiceStatus.POSTED.value,
        SalesInvoiceStatus.PARTIALLY_PAID.value,
        SalesInvoiceStatus.PAID.value,
    }:
        raise ConflictError(
            f"Cannot return items against invoice '{inv.invoice_number}' with status '{inv.status}'"
        )
    ret_date = payload.return_date or business_today()
    if not late_allowed:
        late = days_late(db, inv, ret_date)
        if late is not None and not has_permission(db.get(User, actor_id), LATE):
            raise ForbiddenError(
                f"'{inv.invoice_number}' is {late} days old, so goods can no longer come back. "
                "Ask the owner",
                code="return_late",
            )

    loc = assert_location_in_scope(
        db,
        scope,
        payload.location_id or inv.location_id,
        for_write=True,
        message="Target active return warehouse location not found",
    )
    if not loc.is_active:
        raise NotFoundError("Target active return warehouse location not found")

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ar_acc_id = acc_defaults["ar"]
    sales_ret_acc_id = acc_defaults["sales_returns"]
    cogs_acc_id = acc_defaults["cogs"]
    inv_adj_acc_id = acc_defaults["inventory_adj"]
    inv_default_id = acc_defaults["inventory"]
    assert ar_acc_id and sales_ret_acc_id and cogs_acc_id and inv_adj_acc_id and inv_default_id

    inv_lines_by_id = {ln.id: ln for ln in inv.lines}

    hold_items(
        db,
        (
            inv_lines_by_id[ln_in.sales_invoice_line_id].item_id
            for ln_in in payload.lines
            if ln_in.sales_invoice_line_id in inv_lines_by_id
        ),
    )
    # Lock inventory balances deterministically for good returns
    good_item_ids = sorted(
        {
            inv_lines_by_id[ln_in.sales_invoice_line_id].item_id
            for ln_in in payload.lines
            if ln_in.sales_invoice_line_id in inv_lines_by_id
            and (
                inv_lines_by_id[ln_in.sales_invoice_line_id].item.item_type
                != ItemType.SERVICE.value
            )
        },
        key=str,
    )
    for iid in good_item_ids:
        lock_or_create_balance(db, item_id=iid, location_id=loc.id)
    lock_item_costs(db, good_item_ids)

    sys_settings = get_system_settings(db)
    return_number = next_sequence_codes(db, prefix=sys_settings.sales_return_prefix, count=1)[0]
    ret_id = uuid.uuid4()

    je_lines: list[JournalLineInput] = []
    # Cost differences of goods that arrive for stock below zero; posted in the same journal.
    settlement_lines: list[JournalLineInput] = []
    ret_lines: list[SalesReturnLine] = []
    created_movements = []
    total_credit = Decimal("0")
    total_cogs_restored = Decimal("0")
    total_shrinkage_loss = Decimal("0")

    for idx, ln_in in enumerate(payload.lines, start=1):
        inv_line = inv_lines_by_id.get(ln_in.sales_invoice_line_id)
        if inv_line is None:
            raise NotFoundError(
                f"Sales invoice line {ln_in.sales_invoice_line_id} "
                f"not in {inv.invoice_number}"
            )
        item = inv_line.item
        source = snapshot_of(inv_line)
        entered = resolve_quantity(
            db, item, quantity=ln_in.quantity, entry=ln_in.entry, sources=(source,)
        )
        quantity = entered.quantity
        line_credit = credit_of_line(db, inv, inv_line, entered, ret_lines)
        typed_price = ln_in.entry.price if ln_in.entry is not None else ln_in.return_unit_price
        if typed_price is not None:
            priced = with_price(entered, typed_price, default_base_price=Decimal("0"))
            line_credit = priced.gross
        else:
            # Prices for display, after discount: the credit is what counts.
            priced = replace(
                entered,
                unit_price=quantize_cost(inv_line.line_total / inv_line.quantity),
                gross=line_credit,
                entered_price=(
                    quantize_cost(line_credit / entered.entered_quantity)
                    if entered.entered_quantity is not None
                    else None
                ),
            )
        cogs_unit_cost = quantize_cost(inv_line.cogs_unit_cost)
        line_cogs = quantize_money(quantity * cogs_unit_cost)
        total_credit += line_credit

        mv_id: uuid.UUID | None = None
        picked_serials: list[str] = []
        batches: list[Part] | None = None
        if item.item_type == ItemType.SERVICE.value and ln_in.batches:
            raise ValidationDomainError(f"Service item '{item.sku}' cannot accept batches")

        if item.item_type != ItemType.SERVICE.value:
            # Handle serial validation / state transition
            inv_serials = set(inv_line.serial_numbers or [])
            req_serials = [s.strip() for s in ln_in.serial_numbers if s.strip()]
            if item.is_serialized:
                if Decimal(len(req_serials)) != quantity:
                    raise ValidationDomainError(
                        f"Serialized return '{item.sku}' requires "
                        f"{int(quantity)} serial numbers"
                    )
                if inv_serials and not set(req_serials).issubset(inv_serials):
                    raise ValidationDomainError(
                        f"Serials {sorted(set(req_serials) - inv_serials)} "
                        "were not shipped on invoice line"
                    )
                sus = list(
                    db.scalars(
                        select(SerialUnit)
                        .where(SerialUnit.serial_number.in_(req_serials))
                        .with_for_update()
                    ).all()
                )
                if len(sus) != len(set(req_serials)):
                    raise NotFoundError("One or more serial numbers not found")
                for su in sus:
                    if su.status not in {SerialStatus.SHIPPED.value, SerialStatus.DELIVERED.value}:
                        raise ConflictError(
                            f"Serial '{su.serial_number}' status '{su.status}' cannot be returned"
                        )
                    if ln_in.condition == ReturnCondition.GOOD_CONDITION:
                        su.status = SerialStatus.IN_STOCK.value
                        su.current_location_id = loc.id
                        su.notes = f"Returned in good condition via {return_number}"
                    else:
                        su.status = SerialStatus.DAMAGED.value
                        su.current_location_id = None
                        su.notes = f"Returned damaged/defective via {return_number}"
                picked_serials = [su.serial_number for su in sus]

            batches = _returned_batches(
                db, item, inv_line, ln_in, entered, ret_lines, actor_id=actor_id
            )
            if ln_in.condition == ReturnCondition.GOOD_CONDITION:
                # Rule 5.a: Good condition restores warehouse stock at invoice COGS cost
                update_weighted_average_cost(
                    db,
                    item=item,
                    added_qty=quantity,
                    incoming_unit_cost=cogs_unit_cost,
                    location_id=loc.id,
                )
                mv = apply_stock_movement(
                    db,
                    item=item,
                    location_id=loc.id,
                    quantity_delta=quantity,
                    movement_type=MovementType.RETURN_TO_STOCK,
                    performed_by=actor_id,
                    dest_location_id=loc.id,
                    reference_type=MovementReferenceType.SALES_RETURN,
                    reference_id=return_number,
                    unit_cost=cogs_unit_cost,
                    total_cost=quantize_cost(line_cogs),
                    reason=f"Sales Return {return_number} (Good): {payload.reason.strip()}",
                    lock_already_held=True,
                    settlement_lines=settlement_lines,
                    batches=batches,
                )
                db.flush()
                mv_id = mv.id
                created_movements.append(mv)
                total_cogs_restored += line_cogs
                if line_cogs > Decimal("0"):
                    line_inv_acc = (
                        item.inventory_account_id or loc.inventory_account_id or inv_default_id
                    )
                    line_cogs_acc = item.cogs_account_id or cogs_acc_id
                    je_lines.append(
                        JournalLineInput(
                            account_id=line_inv_acc,
                            debit=line_cogs,
                            credit=Decimal("0"),
                            recipient_id=customer.id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Restock returned {item.sku} on {return_number}",
                        )
                    )
                    je_lines.append(
                        JournalLineInput(
                            account_id=line_cogs_acc,
                            debit=Decimal("0"),
                            credit=line_cogs,
                            recipient_id=customer.id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Reverse COGS on {return_number} ({item.sku})",
                        )
                    )
            else:
                # Rule 5.a: Defective does NOT re-enter sellable stock; Shrinkage (5100) vs COGS
                total_shrinkage_loss += line_cogs
                if line_cogs > Decimal("0"):
                    line_cogs_acc = item.cogs_account_id or cogs_acc_id
                    je_lines.append(
                        JournalLineInput(
                            account_id=inv_adj_acc_id,
                            debit=line_cogs,
                            credit=Decimal("0"),
                            recipient_id=customer.id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=(
                                f"Defective return write-off ({ln_in.condition.value}) {item.sku}"
                            ),
                        )
                    )
                    je_lines.append(
                        JournalLineInput(
                            account_id=line_cogs_acc,
                            debit=Decimal("0"),
                            credit=line_cogs,
                            recipient_id=customer.id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Reclassify COGS on defective return {return_number}",
                        )
                    )

        if line_credit > Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=sales_ret_acc_id,
                    debit=line_credit,
                    credit=Decimal("0"),
                    recipient_id=customer.id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Sales Return allowance {item.sku} on {return_number}",
                )
            )
            je_lines.append(
                JournalLineInput(
                    account_id=ar_acc_id,
                    debit=Decimal("0"),
                    credit=line_credit,
                    recipient_id=customer.id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Credit Customer AR for {return_number}",
                )
            )

        inv_line.quantity_returned += quantity
        ret_lines.append(
            SalesReturnLine(
                line_no=idx,
                item_id=item.id,
                sales_invoice_line_id=inv_line.id,
                stock_movement_id=mv_id,
                condition=ln_in.condition.value,
                quantity=quantity,
                return_unit_price=priced.unit_price,
                **priced.columns("entered_unit_price"),
                line_total=line_credit,
                price_typed=typed_price is not None
                and is_typed_credit(
                    line_credit,
                    total=inv_line.line_total,
                    quantity=inv_line.quantity,
                    returning=quantity,
                ),
                cogs_unit_cost=cogs_unit_cost,
                cogs_total=line_cogs,
                serial_numbers=picked_serials,
                batches=batch_service.to_json(batches),
            )
        )

    total_credit = quantize_money(total_credit)
    inv_remaining = max(Decimal("0"), inv.total - inv.amount_paid - inv.amount_credited)
    credit_applied = quantize_money(min(total_credit, inv_remaining))
    if credit_applied > Decimal("0"):
        inv.amount_credited = quantize_money(inv.amount_credited + credit_applied)
        if (inv.amount_paid + inv.amount_credited) >= inv.total:
            inv.status = SalesInvoiceStatus.PAID.value

    je_id: uuid.UUID | None = None
    je_lines.extend(settlement_lines)
    if je_lines:
        je = create_and_post_journal_entry(
            db,
            entry_date=ret_date,
            memo=f"Sales Return {return_number} from {customer.name} ({inv.invoice_number})",
            lines=je_lines,
            source_type=JournalSourceType.SALES_RETURN,
            source_id=str(ret_id),
            source_reference=return_number,
            actor_id=actor_id,
            branch_id=inv.branch_id,
            also_lock=also_lock,
            commit=False,
        )
        je_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je_id

    ret = SalesReturn(
        branch_id=inv.branch_id,  # a return belongs to its invoice's branch
        id=ret_id,
        return_number=return_number,
        customer_id=customer.id,
        sales_invoice_id=inv.id,
        location_id=loc.id,
        return_date=ret_date,
        reason=payload.reason.strip(),
        total_amount=total_credit,
        total_cogs_restored=quantize_money(total_cogs_restored),
        total_shrinkage_loss=quantize_money(total_shrinkage_loss),
        credit_applied_to_invoice=credit_applied,
        status=SalesReturnStatus.POSTED.value,
        journal_entry_id=je_id,
        created_by=actor_id,
        lines=ret_lines,
    )
    db.add(ret)
    record_audit(
        db,
        actor_id=actor_id,
        action="sales_return.create",
        entity_type="sales_return",
        entity_id=str(ret_id),
        details={
            "return_number": return_number,
            "invoice_number": inv.invoice_number,
            "total_amount": str(total_credit),
        },
    )
    db.flush()
    db.expire_all()
    out = get_sales_return(db, ret_id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="sales_return_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    if commit:
        db.commit()
    return out


def _assert_last_of_its_offers(db: Session, ret: SalesReturn) -> None:
    """What later goods of an offer gave back depends on this return, so they go first."""
    of_offer = [ln.sales_invoice_line for ln in ret.lines if ln.sales_invoice_line.promotion_id]
    if not of_offer:
        return
    later = db.scalar(
        select(SalesReturn.return_number)
        .join(SalesReturnLine, SalesReturnLine.sales_return_id == SalesReturn.id)
        .join(SalesInvoiceLine, SalesInvoiceLine.id == SalesReturnLine.sales_invoice_line_id)
        .where(
            SalesReturn.sales_invoice_id == ret.sales_invoice_id,
            SalesReturn.status == SalesReturnStatus.POSTED.value,
            SalesReturn.id != ret.id,
            SalesReturn.created_at > ret.created_at,
            SalesInvoiceLine.item_id.in_({ln.item_id for ln in of_offer}),
            SalesInvoiceLine.promotion_id.is_not(None),
        )
        .order_by(SalesReturn.created_at.desc())
        .limit(1)
    )
    if later is not None:
        raise ConflictError(
            f"More goods of the same offer came back later. Reverse {later} first"
        )


def reverse_sales_return(
    db: Session,
    return_id: uuid.UUID,
    payload: SalesReturnReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> SalesReturnOut:
    _assert_return_in_scope(db, scope, return_id, for_write=True)
    ret = db.scalar(
        select(SalesReturn)
        .options(
            selectinload(SalesReturn.lines).selectinload(SalesReturnLine.item),
            selectinload(SalesReturn.lines).selectinload(SalesReturnLine.sales_invoice_line),
        )
        .where(SalesReturn.id == return_id)
        .with_for_update(of=SalesReturn)
    )
    if ret is None:
        raise NotFoundError("Sales return not found")
    if ret.status == SalesReturnStatus.REVERSED.value:
        raise ConflictError("Sales return is already reversed")
    if ret.credit_used > Decimal("0"):
        raise ConflictError(
            f"The money of {ret.return_number} was given back or used for another bill. Reverse "
            "the refund first; goods of an exchange come back with a new return"
        )

    inv = db.scalar(
        select(SalesInvoice).where(SalesInvoice.id == ret.sales_invoice_id).with_for_update()
    )
    assert inv is not None
    _assert_last_of_its_offers(db, ret)
    # Read the lines again under the invoice lock: another return may have changed them.
    db.scalars(
        select(SalesInvoiceLine)
        .where(SalesInvoiceLine.invoice_id == inv.id)
        .execution_options(populate_existing=True)
    ).all()
    loc = db.get(Location, ret.location_id)
    assert loc is not None

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ar_acc_id = acc_defaults["ar"]
    sales_ret_acc_id = acc_defaults["sales_returns"]
    cogs_acc_id = acc_defaults["cogs"]
    inv_adj_acc_id = acc_defaults["inventory_adj"]
    inv_default_id = acc_defaults["inventory"]
    assert ar_acc_id and sales_ret_acc_id and cogs_acc_id and inv_adj_acc_id and inv_default_id

    # Balances first, in item order, as every document does (see ``lock_item_costs``).
    stock_items = sorted(
        {
            ln.item_id
            for ln in ret.lines
            if ln.item.item_type != ItemType.SERVICE.value
            and ln.condition == ReturnCondition.GOOD_CONDITION.value
        },
        key=str,
    )
    for item_id in stock_items:
        lock_or_create_balance(db, item_id=item_id, location_id=loc.id)
    lock_item_costs(db, stock_items)

    rev_lines: list[JournalLineInput] = []
    # Undoing goods that came in while stock was below zero may leave a cost difference.
    settlement_lines: list[JournalLineInput] = []
    taken_out: list[StockMovement] = []

    for ln in ret.lines:
        item = ln.item
        ln.sales_invoice_line.quantity_returned = max(
            Decimal("0"), ln.sales_invoice_line.quantity_returned - ln.quantity
        )

        if ln.line_total > Decimal("0"):
            rev_lines.append(
                JournalLineInput(
                    account_id=ar_acc_id,
                    debit=ln.line_total,
                    credit=Decimal("0"),
                    recipient_id=ret.customer_id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Restore AR on reversed return {ret.return_number}",
                )
            )
            rev_lines.append(
                JournalLineInput(
                    account_id=sales_ret_acc_id,
                    debit=Decimal("0"),
                    credit=ln.line_total,
                    recipient_id=ret.customer_id,
                    location_id=loc.id,
                    item_id=item.id,
                    description=f"Reverse Sales Return allowance on {ret.return_number}",
                )
            )

        if item.item_type != ItemType.SERVICE.value:
            if ln.serial_numbers:
                sus = list(
                    db.scalars(
                        select(SerialUnit)
                        .where(SerialUnit.serial_number.in_(list(ln.serial_numbers)))
                        .with_for_update()
                    ).all()
                )
                for su in sus:
                    if ln.condition == ReturnCondition.GOOD_CONDITION.value:
                        if (
                            su.status != SerialStatus.IN_STOCK.value
                            or su.current_location_id != loc.id
                        ):
                            raise ConflictError(
                                f"Serial '{su.serial_number}' is no longer at {loc.code} "
                                "and cannot reverse return"
                            )
                    else:
                        if su.status != SerialStatus.DAMAGED.value:
                            raise ConflictError(
                                f"Serial '{su.serial_number}' disposition changed from damaged "
                                "and cannot reverse return"
                            )
                    su.status = SerialStatus.SHIPPED.value
                    su.current_location_id = None
                    su.notes = f"Reverted return {ret.return_number}"

            if ln.condition == ReturnCondition.GOOD_CONDITION.value:
                original = (
                    db.get(StockMovement, ln.stock_movement_id) if ln.stock_movement_id else None
                )
                movement = apply_stock_movement(
                    db,
                    item=item,
                    location_id=loc.id,
                    quantity_delta=-ln.quantity,
                    movement_type=MovementType.REVERSAL,
                    performed_by=actor_id,
                    source_location_id=loc.id,
                    reference_type=MovementReferenceType.REVERSAL,
                    reference_id=ret.return_number,
                    reversed_movement_id=ln.stock_movement_id,
                    unit_cost=ln.cogs_unit_cost,
                    total_cost=quantize_cost(-ln.cogs_total),
                    reason=f"Reverse Sales Return {ret.return_number}: {payload.reason.strip()}",
                    lock_already_held=True,
                    settlement_lines=(
                        settlement_lines
                        if original is not None and arrived_below_zero(db, original)
                        else None
                    ),
                )
                taken_out.append(movement)
                if ln.cogs_total > Decimal("0"):
                    line_inv_acc = (
                        item.inventory_account_id or loc.inventory_account_id or inv_default_id
                    )
                    line_cogs_acc = item.cogs_account_id or cogs_acc_id
                    rev_lines.append(
                        JournalLineInput(
                            account_id=line_cogs_acc,
                            debit=ln.cogs_total,
                            credit=Decimal("0"),
                            recipient_id=ret.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Restore COGS on reversed return {ret.return_number}",
                        )
                    )
                    rev_lines.append(
                        JournalLineInput(
                            account_id=line_inv_acc,
                            debit=Decimal("0"),
                            credit=ln.cogs_total,
                            recipient_id=ret.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Reverse returned stock on {ret.return_number}",
                        )
                    )
            else:
                if ln.cogs_total > Decimal("0"):
                    line_cogs_acc = item.cogs_account_id or cogs_acc_id
                    rev_lines.append(
                        JournalLineInput(
                            account_id=line_cogs_acc,
                            debit=ln.cogs_total,
                            credit=Decimal("0"),
                            recipient_id=ret.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Restore COGS on reversed return {ret.return_number}",
                        )
                    )
                    rev_lines.append(
                        JournalLineInput(
                            account_id=inv_adj_acc_id,
                            debit=Decimal("0"),
                            credit=ln.cogs_total,
                            recipient_id=ret.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Reverse shrinkage write-off on {ret.return_number}",
                        )
                    )

    if ret.credit_applied_to_invoice > Decimal("0"):
        inv.amount_credited = quantize_money(
            max(Decimal("0"), inv.amount_credited - ret.credit_applied_to_invoice)
        )
        settled = inv.amount_paid + inv.amount_credited
        if settled >= inv.total:
            inv.status = SalesInvoiceStatus.PAID.value
        elif settled > Decimal("0"):
            inv.status = SalesInvoiceStatus.PARTIALLY_PAID.value
        else:
            inv.status = SalesInvoiceStatus.POSTED.value

    rev_lines.extend(settlement_lines)
    # Without a return journal (no price, no cost) only a cost difference is posted.
    if rev_lines and (ret.journal_entry_id is not None or settlement_lines):
        rev_je = create_and_post_journal_entry(
            db,
            entry_date=payload.reversal_date or business_today(),
            memo=f"Reverse Sales Return {ret.return_number}: {payload.reason.strip()}",
            lines=rev_lines,
            source_type=JournalSourceType.REVERSAL,
            source_id=str(ret.id),
            source_reference=ret.return_number,
            reversed_entry_id=ret.journal_entry_id,
            actor_id=actor_id,
            branch_id=ret.branch_id,
            commit=False,
        )
        orig_je = db.get(JournalEntry, ret.journal_entry_id) if ret.journal_entry_id else None
        if orig_je is not None:
            orig_je.status = JournalStatus.REVERSED.value
        ret.reversal_journal_entry_id = rev_je.id
        for movement in taken_out:
            movement.journal_entry_id = rev_je.id

    ret.status = SalesReturnStatus.REVERSED.value
    ret.reversed_by = actor_id
    ret.reversed_at = datetime.now(UTC)
    ret.reversal_reason = payload.reason.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="sales_return.reverse",
        entity_type="sales_return",
        entity_id=str(ret.id),
        details={"return_number": ret.return_number, "reason": ret.reversal_reason},
    )
    db.commit()
    return get_sales_return(db, ret.id)
