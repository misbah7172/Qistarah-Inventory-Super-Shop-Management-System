"""Sales AR service: Customers AR, Quotations, Sales Invoices, Customer Payments, Reconciliation."""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, case, delete, func, or_, select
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
    AccountSubtype,
    ItemType,
    JournalSourceType,
    JournalStatus,
    MovementReferenceType,
    MovementType,
    QuotationStatus,
    RecipientType,
    ReturnDisposition,
    SalesInvoiceStatus,
    SalesReturnStatus,
    SerialStatus,
    ShipmentStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.pricing import business_today
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.auth import User
from app.models.cash import DrawerSession
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import StockMovement
from app.models.manufacturing import SerialUnit
from app.models.sales import (
    CustomerPayment,
    CustomerPaymentAllocation,
    Quotation,
    QuotationLine,
    SalesInvoice,
    SalesInvoiceLine,
    SalesReturn,
    SalesReturnLine,
)
from app.models.service_subscription import ServiceSubscription
from app.models.shipment import (
    Recipient,
    Shipment,
    ShipmentItem,
    ShipmentReturn,
    ShipmentSerial,
)
from app.schemas.accounting import JournalLineInput
from app.schemas.batches import BatchQuantityOut
from app.schemas.sales import (
    CustomerPaymentAllocationOut,
    CustomerPaymentCreateRequest,
    CustomerPaymentOut,
    CustomerPaymentReverseRequest,
    CustomerSummaryOut,
    InvoiceLineInput,
    MinPriceOverrideFields,
    QuotationConvertRequest,
    QuotationCreateRequest,
    QuotationLineOut,
    QuotationOut,
    QuotationUpdateRequest,
    ReceivablesReconciliationOut,
    SalesInvoiceCreateRequest,
    SalesInvoiceDetailOut,
    SalesInvoiceFromShipmentRequest,
    SalesInvoiceLineOut,
    SalesInvoicePostRequest,
    SalesInvoiceReverseRequest,
    SalesInvoiceSummaryOut,
    SalesInvoiceUpdateDraftRequest,
    SalesLineInput,
)
from app.schemas.shipment import RecipientOut
from app.services import batch_service
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    get_settings_for_account_resolution,
    lock_accounts,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_document_in_branch,
    assert_location_in_scope,
    assert_record_in_scope,
    branch_codes,
    default_location_for_branch,
)
from app.services.cash_guard import cash_date, open_session_of, reversal_date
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
    quantize_cost,
    update_weighted_average_cost,
)
from app.services.payment_mode_service import (
    ResolvedMode,
    refuse_used_txn_ref,
    resolve_payment_mode,
)
from app.services.pricing_service import (
    NO_OVERRIDE,
    DefaultPrices,
    MinPriceOverride,
    approval_of,
    carry_approvals,
    clear_approvals,
    enforce_minimum,
    needs_approval,
)
from app.services.promotion_service import AppliedOffer
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.sorting import order_by_sort
from app.services.unit_service import (
    KeptUnits,
    LineEntry,
    hold_items,
    kept_unit,
    kept_units,
    price_out,
    resolve_quantity,
    with_price,
)


def _resolve_customer(db: Session, customer_id: uuid.UUID) -> Recipient:
    customer = db.get(Recipient, customer_id)
    if customer is None:
        raise NotFoundError("Customer not found")
    if customer.is_archived:
        raise ConflictError(f"Customer '{customer.name}' is archived")
    return customer


def _resolve_location_opt(
    db: Session, scope: BranchScope, location_id: uuid.UUID | None
) -> Location:
    """Stock location of a sales document: it must be in the active write branch (404 for a
    branch the user cannot access, 422 for another accessible one); default = the branch's
    MAIN location."""
    branch_id = scope.require_write_branch()
    if location_id is not None:
        loc = assert_location_in_scope(
            db, scope, location_id, for_write=True, message="Active warehouse location not found"
        )
        if not loc.is_active:
            raise NotFoundError("Active warehouse location not found")
        return loc
    return default_location_for_branch(db, branch_id)


def _assert_quotation_in_scope(
    db: Session, scope: BranchScope, quotation_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for quotations outside the scope; mutations act only in the quotation's branch."""
    branch_id = db.scalar(select(Quotation.branch_id).where(Quotation.id == quotation_id))
    assert_record_in_scope(scope, branch_id, for_write=for_write, message="Quotation not found")


def _assert_invoice_in_scope(
    db: Session, scope: BranchScope, invoice_id: uuid.UUID, *, for_write: bool
) -> None:
    """404 for sales invoices outside the scope; mutations act only in the invoice's branch."""
    branch_id = db.scalar(select(SalesInvoice.branch_id).where(SalesInvoice.id == invoice_id))
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Sales invoice not found"
    )


def _assert_payment_in_scope(
    db: Session, scope: BranchScope, payment_id: uuid.UUID, *, for_write: bool
) -> None:
    branch_id = db.scalar(
        select(CustomerPayment.branch_id).where(CustomerPayment.id == payment_id)
    )
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Customer payment not found"
    )


def _validate_deposit_bank_account(db: Session, account_id: uuid.UUID) -> Account:
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError(f"Deposit account {account_id} not found")
    if not acc.is_active:
        raise ConflictError(f"Deposit account '{acc.code} - {acc.name}' is inactive")
    if acc.account_subtype != AccountSubtype.CASH_BANK.value:
        raise ValidationDomainError(
            f"Deposit account '{acc.code} - {acc.name}' must be a Cash / Bank account"
        )
    return acc


def _compute_invoice_balance_due(inv: SalesInvoice) -> Decimal:
    if inv.status == SalesInvoiceStatus.REVERSED.value:
        return Decimal("0")
    return quantize_money(max(Decimal("0"), inv.total - inv.amount_paid - inv.amount_credited))


def _compute_line_pricing(
    *,
    item: InventoryItem,
    line_sub: Decimal,
    discount_percent: Decimal,
    raw_discount_amount: Decimal | None,
    raw_description: str | None,
) -> tuple[Decimal, Decimal, Decimal, str]:
    """Discount, net total and description of a line whose gross is ``line_sub``."""
    if raw_discount_amount is not None:
        disc_amt = quantize_money(raw_discount_amount)
        disc_pct = (
            quantize_cost((disc_amt / line_sub) * Decimal("100"))
            if line_sub > Decimal("0")
            else Decimal("0")
        )
    else:
        disc_pct = discount_percent
        disc_amt = quantize_money((line_sub * disc_pct) / Decimal("100"))

    if disc_amt > line_sub:
        raise ValidationDomainError(
            f"Discount amount ({disc_amt}) cannot exceed line subtotal ({line_sub}) "
            f"for '{item.sku}'"
        )
    line_total = quantize_money(line_sub - disc_amt)
    desc = (
        raw_description.strip()
        if raw_description and raw_description.strip()
        else f"{item.sku} - {item.name}"
    )
    return disc_pct, disc_amt, line_total, desc


def _default_prices(
    db: Session,
    raw_lines: Sequence[SalesLineInput],
    *,
    customer_id: uuid.UUID | None,
    branch_id: uuid.UUID,
    on_date: date | None,
) -> DefaultPrices:
    """Price list prices for the lines sent without a price."""
    missing = {
        ln.item_id
        for ln in raw_lines
        if (ln.entry.price if ln.entry is not None else ln.unit_price) is None
    }
    return DefaultPrices.load(
        db, missing, customer_id=customer_id, branch_id=branch_id, on_date=on_date
    )


def _enter_sales_line(
    db: Session,
    item: InventoryItem,
    ln_in: SalesLineInput,
    kept: KeptUnits,
    prices: DefaultPrices,
) -> LineEntry:
    line = resolve_quantity(
        db,
        item,
        quantity=ln_in.quantity,
        entry=ln_in.entry,
        sources=(kept_unit(kept, item.id, ln_in.entry),),
    )
    price = ln_in.entry.price if ln_in.entry is not None else ln_in.unit_price
    if price is None:
        price = prices.price_of(item, line)
    return with_price(line, price, default_base_price=Decimal("0"))


def _override(payload: MinPriceOverrideFields) -> MinPriceOverride:
    return MinPriceOverride(payload.allow_min_price_override, payload.min_price_override_reason)


# ─────────────────────────────────────────────────────────────────────────────
# Customers & Open AR Summary
# ─────────────────────────────────────────────────────────────────────────────


def _customer_open_ar_balance(db: Session, customer_id: uuid.UUID) -> Decimal:
    """The customer's open AR across ALL branches (credit-limit exposure is company-wide:
    customers are shared master data and one credit limit covers every branch)."""
    invs = db.scalars(
        select(SalesInvoice).where(
            SalesInvoice.customer_id == customer_id,
            SalesInvoice.status.in_(
                [
                    SalesInvoiceStatus.POSTED.value,
                    SalesInvoiceStatus.PARTIALLY_PAID.value,
                ]
            ),
        )
    ).all()
    open_inv = sum((_compute_invoice_balance_due(inv) for inv in invs), Decimal("0"))
    unapplied_credits = db.scalar(
        select(
            func.coalesce(
                func.sum(SalesReturn.credit_left), 0
            )
        ).where(
            SalesReturn.customer_id == customer_id,
            SalesReturn.status == SalesReturnStatus.POSTED.value,
        )
    )
    return quantize_money(open_inv - Decimal(unapplied_credits or 0))


def list_customers_with_ar(
    db: Session,
    *,
    search: str | None = None,
    include_archived: bool = False,
    scope: BranchScope,
) -> list[CustomerSummaryOut]:
    """Customers are shared master data; their AR figures cover the scope's branches."""
    stmt = (
        select(Recipient)
        .options(selectinload(Recipient.addresses))
        .where(Recipient.recipient_type == RecipientType.CUSTOMER.value)
        .order_by(Recipient.name.asc())
    )
    if not include_archived:
        stmt = stmt.where(Recipient.is_archived.is_(False))
    customers = db.scalars(stmt).all()
    if search and search.strip():
        q = search.strip().lower()
        customers = [
            c
            for c in customers
            if q in c.name.lower()
            or (c.company_name and q in c.company_name.lower())
            or (c.email and q in c.email.lower())
        ]

    due = func.greatest(
        SalesInvoice.total - SalesInvoice.amount_paid - SalesInvoice.amount_credited, 0
    )
    stats = {
        r.customer_id: r
        for r in db.execute(
            scope.filter(
                select(
                    SalesInvoice.customer_id,
                    func.count().filter(due > 0).label("open_count"),
                    func.sum(SalesInvoice.total).label("invoiced"),
                    func.sum(SalesInvoice.amount_paid).label("collected"),
                    func.sum(SalesInvoice.amount_credited).label("credited"),
                    func.sum(due).label("open_ar"),
                )
                .where(
                    SalesInvoice.status.in_(
                        [
                            SalesInvoiceStatus.POSTED.value,
                            SalesInvoiceStatus.PARTIALLY_PAID.value,
                            SalesInvoiceStatus.PAID.value,
                        ]
                    )
                )
                .group_by(SalesInvoice.customer_id),
                SalesInvoice.branch_id,
            )
        )
    }
    unapplied_rows = db.execute(
        scope.filter(
            select(
                SalesReturn.customer_id,
                func.coalesce(
                    func.sum(SalesReturn.credit_left), 0
                ),
            )
            .where(SalesReturn.status == SalesReturnStatus.POSTED.value)
            .group_by(SalesReturn.customer_id),
            SalesReturn.branch_id,
        )
    ).all()
    unapplied_map: dict[uuid.UUID, Decimal] = {r[0]: Decimal(r[1]) for r in unapplied_rows}

    zero = Decimal("0")
    out: list[CustomerSummaryOut] = []
    for c in customers:
        cs = stats.get(c.id)
        unapp = unapplied_map.get(c.id, zero)
        out.append(
            CustomerSummaryOut(
                recipient=RecipientOut.model_validate(c),
                open_invoice_count=cs.open_count if cs else 0,
                total_invoiced=quantize_money(cs.invoiced) if cs else zero,
                total_collected=quantize_money(cs.collected) if cs else zero,
                total_credited=quantize_money((cs.credited if cs else zero) + unapp),
                open_ar_balance=quantize_money((cs.open_ar if cs else zero) - unapp),
            )
        )
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Quotations (Zero stock / GL impact + Duplicate-proof Conversion to Invoice)
# ─────────────────────────────────────────────────────────────────────────────


def _to_quotation_out(
    q: Quotation, users: dict[uuid.UUID, str], codes: dict[uuid.UUID, str]
) -> QuotationOut:
    return QuotationOut(
        id=q.id,
        branch_id=q.branch_id,
        branch_code=codes.get(q.branch_id, ""),
        quotation_number=q.quotation_number,
        customer_id=q.customer_id,
        customer_name=q.customer.name,
        location_id=q.location_id,
        location_code=q.location.code if q.location else None,
        price_tier_id=q.price_tier_id,
        quote_date=q.quote_date,
        valid_until=q.valid_until,
        status=q.status,
        subtotal=q.subtotal,
        discount_total=q.discount_total,
        total=q.total,
        converted_invoice_id=q.converted_invoice_id,
        terms=q.terms,
        notes=q.notes,
        created_by=q.created_by,
        created_by_username=users.get(q.created_by, "unknown"),
        created_at=q.created_at,
        lines=[
            QuotationLineOut(
                id=ln.id,
                line_no=ln.line_no,
                item_id=ln.item_id,
                item_sku=ln.item.sku,
                item_name=ln.item.name,
                item_type=ln.item.item_type,
                unit_of_measure=ln.item.unit_of_measure,
                is_serialized=ln.item.is_serialized,
                description=ln.description,
                quantity=ln.quantity,
                unit_price=ln.unit_price,
                discount_percent=ln.discount_percent,
                discount_amount=ln.discount_amount,
                line_subtotal=ln.line_subtotal,
                line_total=ln.line_total,
                entry=price_out(ln),
                min_price_snapshot=ln.min_price_snapshot,
                min_price_overridden=ln.min_price_override_by is not None,
                min_price_override_reason=ln.min_price_override_reason,
                below_min_price=needs_approval(ln),
            )
            for ln in q.lines
        ],
    )


def get_quotation(
    db: Session, quotation_id: uuid.UUID, *, scope: BranchScope | None = None
) -> QuotationOut:
    """One quotation; with a scope (API reads) a quotation of another branch is 404."""
    if scope is not None:
        _assert_quotation_in_scope(db, scope, quotation_id, for_write=False)
    q = db.scalar(
        select(Quotation)
        .options(
            selectinload(Quotation.customer),
            selectinload(Quotation.location),
            selectinload(Quotation.lines).selectinload(QuotationLine.item),
        )
        .where(Quotation.id == quotation_id)
    )
    if q is None:
        raise NotFoundError("Quotation not found")
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    return _to_quotation_out(q, users, branch_codes(db))


def list_quotations(
    db: Session,
    *,
    customer_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    scope: BranchScope,
) -> list[QuotationOut]:
    stmt = (
        select(Quotation)
        .options(
            selectinload(Quotation.customer),
            selectinload(Quotation.location),
            selectinload(Quotation.lines).selectinload(QuotationLine.item),
        )
        .order_by(Quotation.quote_date.desc(), Quotation.created_at.desc())
    )
    stmt = scope.filter(stmt, Quotation.branch_id)
    if customer_id is not None:
        stmt = stmt.where(Quotation.customer_id == customer_id)
    if status_filter:
        stmt = stmt.where(Quotation.status == status_filter)
    quotes = db.scalars(stmt).all()
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    codes = branch_codes(db)
    return [_to_quotation_out(q, users, codes) for q in quotes]


def _build_quotation_lines(
    db: Session,
    raw_lines: list[SalesLineInput],
    kept: KeptUnits | None = None,
    *,
    customer_id: uuid.UUID,
    branch_id: uuid.UUID,
    on_date: date | None,
) -> tuple[list[QuotationLine], Decimal, Decimal, Decimal]:
    lines: list[QuotationLine] = []
    subtotal = Decimal("0")
    disc_total = Decimal("0")
    net_total = Decimal("0")

    hold_items(db, (ln_in.item_id for ln_in in raw_lines))
    prices = _default_prices(
        db, raw_lines, customer_id=customer_id, branch_id=branch_id, on_date=on_date
    )
    for idx, ln_in in enumerate(raw_lines, start=1):
        item = db.get(InventoryItem, ln_in.item_id)
        if item is None or item.is_archived:
            raise NotFoundError(f"Active inventory item {ln_in.item_id} not found")
        entered = _enter_sales_line(db, item, ln_in, kept or {}, prices)
        l_sub = entered.gross
        disc_pct, disc_amt, l_net, desc = _compute_line_pricing(
            item=item,
            line_sub=l_sub,
            discount_percent=ln_in.discount_percent,
            raw_discount_amount=ln_in.discount_amount,
            raw_description=ln_in.description,
        )
        subtotal += l_sub
        disc_total += disc_amt
        net_total += l_net
        lines.append(
            QuotationLine(
                line_no=idx,
                item_id=item.id,
                description=desc,
                quantity=entered.quantity,
                unit_price=entered.unit_price,
                **entered.columns("entered_unit_price"),
                discount_percent=disc_pct,
                discount_amount=disc_amt,
                line_subtotal=l_sub,
                line_total=l_net,
            )
        )
    return lines, quantize_money(subtotal), quantize_money(disc_total), quantize_money(net_total)


def create_quotation(
    db: Session,
    payload: QuotationCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
) -> QuotationOut:
    """Create a quotation on the active write branch; its location must be in that branch."""
    branch_id = scope.require_write_branch()
    customer = _resolve_customer(db, payload.customer_id)
    loc = _resolve_location_opt(db, scope, payload.location_id)
    quote_date = payload.quote_date or date.today()
    valid_until = payload.valid_until or (quote_date + timedelta(days=30))

    lines, subtotal, disc_total, total = _build_quotation_lines(
        db,
        payload.lines,
        customer_id=customer.id,
        branch_id=branch_id,
        on_date=payload.quote_date,
    )
    sys_settings = get_system_settings(db)
    q_num = next_sequence_codes(db, prefix=sys_settings.quotation_prefix, count=1)[0]

    q = Quotation(
        branch_id=branch_id,
        quotation_number=q_num,
        customer_id=customer.id,
        location_id=loc.id,
        quote_date=quote_date,
        valid_until=valid_until,
        status=QuotationStatus.DRAFT.value,
        subtotal=subtotal,
        discount_total=disc_total,
        total=total,
        terms=payload.terms,
        notes=payload.notes,
        created_by=actor_id,
        lines=lines,
    )
    db.add(q)
    db.flush()
    enforce_minimum(
        db, q, actor_id=actor_id, actor_role=actor_role, override=_override(payload)
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="quotation.create",
        entity_type="quotation",
        entity_id=str(q.id),
        details={"quotation_number": q_num, "total": str(total)},
    )
    db.commit()
    return get_quotation(db, q.id)


def update_quotation(
    db: Session,
    quotation_id: uuid.UUID,
    payload: QuotationUpdateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
) -> QuotationOut:
    _assert_quotation_in_scope(db, scope, quotation_id, for_write=True)
    q = db.scalar(
        select(Quotation)
        .options(selectinload(Quotation.lines))
        .where(Quotation.id == quotation_id)
        .with_for_update(of=Quotation)
        .execution_options(populate_existing=True)
    )
    if q is None:
        raise NotFoundError("Quotation not found")
    if q.status == QuotationStatus.CONVERTED.value or q.converted_invoice_id is not None:
        raise ConflictError("Converted quotation cannot be edited")

    new_customer = payload.customer_id is not None and payload.customer_id != q.customer_id
    if payload.customer_id is not None:
        q.customer_id = _resolve_customer(db, payload.customer_id).id
    if new_customer:
        clear_approvals(q.lines)
    if "location_id" in payload.model_fields_set and payload.location_id is not None:
        q.location_id = _resolve_location_opt(db, scope, payload.location_id).id
    if payload.quote_date is not None:
        q.quote_date = payload.quote_date
    if "valid_until" in payload.model_fields_set:
        q.valid_until = payload.valid_until
    if payload.status is not None:
        if payload.status == QuotationStatus.CONVERTED:
            raise ValidationDomainError("Use Convert-to-Invoice endpoint to convert a quotation")
        q.status = payload.status.value
    if "terms" in payload.model_fields_set:
        q.terms = payload.terms
    if "notes" in payload.model_fields_set:
        q.notes = payload.notes

    if payload.lines is not None:
        if q.status in {QuotationStatus.CANCELLED.value, QuotationStatus.EXPIRED.value}:
            raise ConflictError(f"Cannot edit lines on a '{q.status}' quotation")
        old_lines = list(q.lines)
        q.lines.clear()
        db.flush()
        new_lines, sub, disc, tot = _build_quotation_lines(
            db,
            payload.lines,
            kept_units(old_lines),
            customer_id=q.customer_id,
            branch_id=q.branch_id,
            on_date=q.quote_date,
        )
        carry_approvals(old_lines, new_lines)
        q.lines.extend(new_lines)
        q.subtotal = sub
        q.discount_total = disc
        q.total = tot
    if new_customer or payload.lines is not None or payload.allow_min_price_override:
        db.flush()
        enforce_minimum(
            db, q, actor_id=actor_id, actor_role=actor_role, override=_override(payload)
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="quotation.update",
        entity_type="quotation",
        entity_id=str(q.id),
        details={"quotation_number": q.quotation_number, "status": q.status},
    )
    db.commit()
    return get_quotation(db, q.id)


def delete_quotation(
    db: Session, quotation_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> None:
    _assert_quotation_in_scope(db, scope, quotation_id, for_write=True)
    q = db.scalar(
        select(Quotation)
        .where(Quotation.id == quotation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if q is None:
        raise NotFoundError("Quotation not found")
    if q.converted_invoice_id is not None or q.status == QuotationStatus.CONVERTED.value:
        raise ConflictError("Converted quotation cannot be deleted")
    q_num = q.quotation_number
    db.delete(q)
    record_audit(
        db,
        actor_id=actor_id,
        action="quotation.delete",
        entity_type="quotation",
        entity_id=str(quotation_id),
        details={"quotation_number": q_num},
    )
    db.commit()


def convert_quotation_to_invoice(
    db: Session,
    quotation_id: uuid.UUID,
    payload: QuotationConvertRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
) -> SalesInvoiceDetailOut:
    """Convert a quotation into a draft (or posted) invoice on the quotation's branch; the
    active write branch must be that branch (other branches' quotations are 404)."""
    _assert_quotation_in_scope(db, scope, quotation_id, for_write=True)
    req_hash = hash_request_payload(
        {
            "branch_id": str(scope.require_write_branch()),
            "quotation_id": str(quotation_id),
            **payload.model_dump(mode="json"),
        }
    )
    cached = acquire_idempotency_guard(
        db, scope="quotation_convert", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return SalesInvoiceDetailOut.model_validate(cached)

    if payload.post_immediately and actor_role is not None and not has_permission(
        actor_role, "sales:post"
    ):
        raise ForbiddenError("Posting sales invoices requires sales:post permission")

    q = db.scalar(
        select(Quotation)
        .options(
            selectinload(Quotation.customer),
            selectinload(Quotation.lines).selectinload(QuotationLine.item),
        )
        .where(Quotation.id == quotation_id)
        .with_for_update(of=Quotation)
        .execution_options(populate_existing=True)
    )
    if q is None:
        raise NotFoundError("Quotation not found")
    if q.converted_invoice_id is not None or q.status == QuotationStatus.CONVERTED.value:
        raise ConflictError(f"Quotation '{q.quotation_number}' has already been converted")
    if q.status in {QuotationStatus.CANCELLED.value, QuotationStatus.EXPIRED.value}:
        raise ConflictError(
            f"Quotation '{q.quotation_number}' with status '{q.status}' cannot be converted"
        )

    loc = _resolve_location_opt(db, scope, payload.location_id or q.location_id)
    inv_date = payload.invoice_date or date.today()
    due_date = payload.due_date or (
        inv_date + timedelta(days=q.customer.payment_terms_days or 30)
    )

    sys_settings = get_system_settings(db)
    inv_num = next_sequence_codes(db, prefix=sys_settings.invoice_prefix, count=1)[0]

    inv_lines = [
        SalesInvoiceLine(
            line_no=ql.line_no,
            item_id=ql.item_id,
            description=ql.description,
            quantity=ql.quantity,
            unit_price=ql.unit_price,
            entered_unit_code=ql.entered_unit_code,
            unit_factor=ql.unit_factor,
            entered_quantity=ql.entered_quantity,
            entered_unit_price=ql.entered_unit_price,
            discount_percent=ql.discount_percent,
            discount_amount=ql.discount_amount,
            line_subtotal=ql.line_subtotal,
            line_total=ql.line_total,
            **approval_of(ql),
            serial_numbers=list(payload.line_serials.get(ql.line_no, [])),
        )
        for ql in q.lines
    ]

    inv = SalesInvoice(
        branch_id=q.branch_id,  # the invoice stays on the quotation's branch
        invoice_number=inv_num,
        customer_id=q.customer_id,
        quotation_id=q.id,
        location_id=loc.id,
        invoice_date=inv_date,
        due_date=due_date,
        status=SalesInvoiceStatus.DRAFT.value,
        subtotal=q.subtotal,
        discount_total=q.discount_total,
        total=q.total,
        notes=q.notes,
        created_by=actor_id,
        lines=inv_lines,
    )
    db.add(inv)
    db.flush()

    q.status = QuotationStatus.CONVERTED.value
    q.converted_invoice_id = inv.id

    if payload.post_immediately:
        _post_sales_invoice_locked(
            db,
            inv,
            actor_id=actor_id,
            actor_role=actor_role,
            allow_credit_limit_override=payload.allow_credit_limit_override,
            credit_limit_override_reason=payload.credit_limit_override_reason,
            detailed_exposure=scope.is_group,
            override=_override(payload),
        )
    else:
        enforce_minimum(
            db, inv, actor_id=actor_id, actor_role=actor_role, override=_override(payload)
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="quotation.convert_to_invoice",
        entity_type="sales_invoice",
        entity_id=str(inv.id),
        details={
            "quotation_number": q.quotation_number,
            "invoice_number": inv.invoice_number,
            "posted": payload.post_immediately,
        },
    )
    db.flush()
    db.expire_all()
    detail = get_sales_invoice_detail(db, inv.id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="quotation_convert",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=detail.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return detail


# ─────────────────────────────────────────────────────────────────────────────
# Sales Invoices (Standalone, Quotation-converted, or Shipment-linked)
# ─────────────────────────────────────────────────────────────────────────────


def _to_invoice_summary(
    inv: SalesInvoice, codes: dict[uuid.UUID, str]
) -> SalesInvoiceSummaryOut:
    return SalesInvoiceSummaryOut(
        id=inv.id,
        branch_id=inv.branch_id,
        branch_code=codes.get(inv.branch_id, ""),
        invoice_number=inv.invoice_number,
        customer_id=inv.customer_id,
        customer_name=inv.customer.name,
        quotation_id=inv.quotation_id,
        quotation_number=inv.quotation.quotation_number if inv.quotation else None,
        shipment_id=inv.shipment_id,
        shipment_code=inv.shipment.shipment_code if inv.shipment else None,
        location_id=inv.location_id,
        location_code=inv.location.code,
        invoice_date=inv.invoice_date,
        due_date=inv.due_date,
        status=inv.status,
        subtotal=inv.subtotal,
        discount_total=inv.discount_total,
        bill_discount_total=inv.bill_discount_total,
        offer_discount_total=inv.offer_discount_total,
        total=inv.total,
        amount_paid=inv.amount_paid,
        amount_credited=inv.amount_credited,
        balance_due=_compute_invoice_balance_due(inv),
        total_cogs=inv.total_cogs,
        credit_limit_overridden=inv.credit_limit_overridden,
        price_tier_id=inv.price_tier_id,
        journal_entry_id=inv.journal_entry_id,
        created_at=inv.created_at,
    )


def get_sales_invoice_detail(
    db: Session, invoice_id: uuid.UUID, *, scope: BranchScope | None = None
) -> SalesInvoiceDetailOut:
    """One invoice; with a scope (API reads) an invoice of another branch is 404."""
    if scope is not None:
        _assert_invoice_in_scope(db, scope, invoice_id, for_write=False)
    inv = db.scalar(
        select(SalesInvoice)
        .options(
            selectinload(SalesInvoice.customer),
            selectinload(SalesInvoice.quotation),
            selectinload(SalesInvoice.shipment),
            selectinload(SalesInvoice.location),
            selectinload(SalesInvoice.lines).selectinload(SalesInvoiceLine.item),
        )
        .where(SalesInvoice.id == invoice_id)
    )
    if inv is None:
        raise NotFoundError("Sales invoice not found")

    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    summary = _to_invoice_summary(inv, branch_codes(db))
    summary.below_min_price = any(needs_approval(ln) for ln in inv.lines)
    batches, returnable = _line_batches(db, inv)
    return SalesInvoiceDetailOut(
        **summary.model_dump(),
        credit_limit_approved_by=inv.credit_limit_approved_by,
        credit_limit_override_reason=inv.credit_limit_override_reason,
        reversal_journal_entry_id=inv.reversal_journal_entry_id,
        reversed_by=inv.reversed_by,
        reversed_at=inv.reversed_at,
        reversal_reason=inv.reversal_reason,
        notes=inv.notes,
        created_by=inv.created_by,
        created_by_username=users.get(inv.created_by, "unknown"),
        posted_by=inv.posted_by,
        posted_by_username=users.get(inv.posted_by) if inv.posted_by else None,
        posted_at=inv.posted_at,
        lines=[
            SalesInvoiceLineOut(
                id=ln.id,
                line_no=ln.line_no,
                item_id=ln.item_id,
                item_sku=ln.item.sku,
                item_name=ln.item.name,
                item_type=ln.item.item_type,
                unit_of_measure=ln.item.unit_of_measure,
                is_serialized=ln.item.is_serialized,
                shipment_item_id=ln.shipment_item_id,
                stock_movement_id=ln.stock_movement_id,
                description=ln.description,
                quantity=ln.quantity,
                quantity_returned=ln.quantity_returned,
                quantity_returnable=max(Decimal("0"), ln.quantity - ln.quantity_returned),
                unit_price=ln.unit_price,
                discount_percent=ln.discount_percent,
                discount_amount=ln.discount_amount,
                bill_discount_amount=ln.bill_discount_amount,
                offer_discount_amount=ln.offer_discount_amount,
                offer_name=ln.offer["name"] if ln.offer is not None else None,
                line_subtotal=ln.line_subtotal,
                line_total=ln.line_total,
                entry=price_out(ln),
                min_price_snapshot=ln.min_price_snapshot,
                min_price_overridden=ln.min_price_override_by is not None,
                min_price_override_reason=ln.min_price_override_reason,
                below_min_price=needs_approval(ln),
                cogs_unit_cost=ln.cogs_unit_cost,
                cogs_total=ln.cogs_total,
                serial_numbers=list(ln.serial_numbers or []),
                tracks_batches=ln.item.tracks_batches,
                batches=batches.get(ln.id, []),
                batches_returnable=returnable.get(ln.id, []),
            )
            for ln in inv.lines
        ],
    )


def returned_batches(db: Session, line_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, list[Part]]:
    """Batches that came back on posted returns, by invoice line."""
    out: dict[uuid.UUID, list[Part]] = {}
    rows = db.execute(
        select(SalesReturnLine.sales_invoice_line_id, SalesReturnLine.batches)
        .join(SalesReturn, SalesReturn.id == SalesReturnLine.sales_return_id)
        .where(
            SalesReturnLine.sales_invoice_line_id.in_(set(line_ids)),
            SalesReturnLine.batches.is_not(None),
            SalesReturn.status == SalesReturnStatus.POSTED.value,
        )
    ).all()
    for row in rows:
        out.setdefault(row.sales_invoice_line_id, []).extend(
            batch_service.from_json(row.batches) or []
        )
    return out


def _line_batches(
    db: Session, inv: SalesInvoice
) -> tuple[dict[uuid.UUID, list[BatchQuantityOut]], dict[uuid.UUID, list[BatchQuantityOut]]]:
    """Batches per line: sold (or picked, on a draft), and what can still come back."""
    by_movement = batch_service.parts_of_movements(db, (ln.stock_movement_id for ln in inv.lines))
    sold = {
        ln.id: by_movement[ln.stock_movement_id]
        for ln in inv.lines
        if ln.stock_movement_id in by_movement
    }
    if not sold:
        return batch_service.describe(
            db, {ln.id: batch_service.from_json(ln.batch_choices) for ln in inv.lines}
        ), {}
    back = returned_batches(db, sold)
    open_parts = {
        line_id: [Part(b, q) for b, q in remaining(parts, back.get(line_id, [])).items()]
        for line_id, parts in sold.items()
    }
    return batch_service.describe(db, sold), batch_service.describe(db, open_parts)


def _invoices_stmt(
    scope: BranchScope, customer_id: uuid.UUID | None, status_filter: str | None
) -> Select[SalesInvoice]:
    stmt = scope.filter(select(SalesInvoice), SalesInvoice.branch_id)
    if customer_id is not None:
        stmt = stmt.where(SalesInvoice.customer_id == customer_id)
    if status_filter:
        stmt = stmt.where(SalesInvoice.status == status_filter)
    return stmt


def _invoice_summaries(
    db: Session, stmt: Select[SalesInvoice]
) -> list[SalesInvoiceSummaryOut]:
    rows = db.scalars(
        stmt.options(
            selectinload(SalesInvoice.customer),
            selectinload(SalesInvoice.quotation),
            selectinload(SalesInvoice.shipment),
            selectinload(SalesInvoice.location),
        )
    ).all()
    codes = branch_codes(db)
    out = [_to_invoice_summary(r, codes) for r in rows]
    drafts = [r.id for r in rows if r.status == SalesInvoiceStatus.DRAFT.value]
    low = {
        ln.invoice_id
        for ln in db.scalars(
            select(SalesInvoiceLine).where(
                SalesInvoiceLine.invoice_id.in_(drafts),
                SalesInvoiceLine.min_price_snapshot.is_not(None),
                SalesInvoiceLine.min_price_override_by.is_(None),
            )
        )
        if needs_approval(ln)
    }
    for summary in out:
        summary.below_min_price = summary.id in low
    return out


NEWEST_INVOICE = (
    SalesInvoice.invoice_date.desc(),
    SalesInvoice.created_at.desc(),
    SalesInvoice.id.desc(),
)


def list_sales_invoices(
    db: Session,
    *,
    customer_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    only_open: bool = False,
    limit: int = 500,
    scope: BranchScope,
) -> list[SalesInvoiceSummaryOut]:
    """The newest invoices, or with ``only_open`` the oldest that still have something to pay.
    A counter makes thousands of invoices: pages use ``page_sales_invoices``."""
    stmt = _invoices_stmt(scope, customer_id, status_filter)
    if only_open:
        stmt = stmt.where(
            SalesInvoice.status.in_(
                [SalesInvoiceStatus.POSTED.value, SalesInvoiceStatus.PARTIALLY_PAID.value]
            ),
            SalesInvoice.total > SalesInvoice.amount_paid + SalesInvoice.amount_credited,
        ).order_by(SalesInvoice.invoice_date, SalesInvoice.created_at, SalesInvoice.id)
    else:
        stmt = stmt.order_by(*NEWEST_INVOICE)
    return _invoice_summaries(db, stmt.limit(limit))


def page_sales_invoices(
    db: Session,
    *,
    customer_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    search: str | None = None,
    sort: str | None = None,
    can_see_costs: bool = True,
    page: int = 1,
    page_size: int = 50,
    scope: BranchScope,
) -> tuple[list[SalesInvoiceSummaryOut], int]:
    stmt = _invoices_stmt(scope, customer_id, status_filter).join(
        Recipient, Recipient.id == SalesInvoice.customer_id
    )
    term = (search or "").replace("\x00", "").strip()
    if term:
        stmt = stmt.where(
            or_(
                SalesInvoice.invoice_number.icontains(term, autoescape=True),
                Recipient.name.icontains(term, autoescape=True),
                Recipient.phone.icontains(term, autoescape=True),
            )
        )
    order = order_by_sort(
        sort,
        {
            "invoice_number": SalesInvoice.invoice_number,
            "customer": Recipient.name,
            "invoice_date": SalesInvoice.invoice_date,
            "status": SalesInvoice.status,
            "total": SalesInvoice.total,
            "total_cogs": SalesInvoice.total_cogs,
            "balance_due": case(
                (SalesInvoice.status == SalesInvoiceStatus.REVERSED.value, 0),
                else_=func.greatest(
                    SalesInvoice.total - SalesInvoice.amount_paid - SalesInvoice.amount_credited,
                    0,
                ),
            ),
        },
        cost_keys=frozenset({"total_cogs"}),
        can_see_costs=can_see_costs,
    )
    total = _count(db, stmt.with_only_columns(SalesInvoice.id))
    rows = _invoice_summaries(
        db,
        stmt.order_by(*order, *NEWEST_INVOICE).offset((page - 1) * page_size).limit(page_size),
    )
    return rows, total


def _count(db: Session, stmt: Select[Any]) -> int:
    return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def build_invoice_lines(
    db: Session,
    raw_lines: list[InvoiceLineInput],
    kept: KeptUnits | None = None,
    *,
    customer_id: uuid.UUID | None,
    branch_id: uuid.UUID,
    on_date: date | None,
) -> tuple[list[SalesInvoiceLine], Decimal, Decimal, Decimal]:
    lines: list[SalesInvoiceLine] = []
    subtotal = Decimal("0")
    disc_total = Decimal("0")
    net_total = Decimal("0")

    hold_items(db, (ln_in.item_id for ln_in in raw_lines))
    prices = _default_prices(
        db, raw_lines, customer_id=customer_id, branch_id=branch_id, on_date=on_date
    )
    for idx, ln_in in enumerate(raw_lines, start=1):
        item = db.get(InventoryItem, ln_in.item_id)
        if item is None or item.is_archived:
            raise NotFoundError(f"Active inventory item {ln_in.item_id} not found")
        entered = _enter_sales_line(db, item, ln_in, kept or {}, prices)
        l_sub = entered.gross
        disc_pct, disc_amt, l_net, desc = _compute_line_pricing(
            item=item,
            line_sub=l_sub,
            discount_percent=ln_in.discount_percent,
            raw_discount_amount=ln_in.discount_amount,
            raw_description=ln_in.description,
        )
        subtotal += l_sub
        disc_total += disc_amt
        net_total += l_net
        lines.append(
            SalesInvoiceLine(
                line_no=idx,
                item_id=item.id,
                description=desc,
                quantity=entered.quantity,
                unit_price=entered.unit_price,
                **entered.columns("entered_unit_price"),
                discount_percent=disc_pct,
                discount_amount=disc_amt,
                line_subtotal=l_sub,
                line_total=l_net,
                serial_numbers=[s.strip() for s in ln_in.serial_numbers if s.strip()],
                batch_choices=batch_service.to_json(
                    batch_service.chosen_parts(db, item, ln_in.batches, entered)
                ),
            )
        )
    return lines, quantize_money(subtotal), quantize_money(disc_total), quantize_money(net_total)


def _plan_batches(
    db: Session, inv: SalesInvoice, location: Location
) -> dict[uuid.UUID | int, list[Part]]:
    """Batches of every stock line, by line number. The balances and items must be locked."""
    if inv.shipment_id is not None:
        if any(ln.batch_choices for ln in inv.lines):
            raise ValidationDomainError(
                "The goods of a shipment invoice have already left; batches cannot be chosen"
            )
        return {}
    demands = []
    for ln in inv.lines:
        item = db.get(InventoryItem, ln.item_id)
        assert item is not None
        demands.append(
            batch_service.Demand(
                key=ln.line_no,
                item=item,
                quantity=ln.quantity,
                chosen=batch_service.from_json(ln.batch_choices),
            )
        )
    return batch_service.plan_out(db, location_id=location.id, demands=demands)


def _post_sales_invoice_locked(
    db: Session,
    inv: SalesInvoice,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
    allow_credit_limit_override: bool,
    credit_limit_override_reason: str | None,
    detailed_exposure: bool = True,
    override: MinPriceOverride = NO_OVERRIDE,
    also_lock: Iterable[uuid.UUID | None] = (),
    paid_now: Decimal = Decimal("0"),
) -> None:
    """Post a locked draft invoice. ``paid_now``: paid in the same transaction, so it is no
    credit. ``detailed_exposure`` (group users) puts the customer's
    company-wide AR exposure in the credit-limit error; branch users only see the limit,
    because the exposure includes other branches' invoices."""
    if inv.status != SalesInvoiceStatus.DRAFT.value:
        raise ConflictError(
            f"Invoice '{inv.invoice_number}' with status '{inv.status}' cannot be posted"
        )
    if not inv.lines:
        raise ValidationDomainError("Cannot post a sales invoice with no lines")

    customer = db.get(Recipient, inv.customer_id)
    assert customer is not None
    loc = db.get(Location, inv.location_id)
    assert loc is not None
    if loc.branch_id != inv.branch_id:
        # Stock movements take the location's branch, the journal the invoice's: they must agree.
        raise ValidationDomainError(
            f"Location '{loc.code}' belongs to another branch than invoice {inv.invoice_number}"
        )

    # The final word on the minimum price: nothing posts past it.
    enforce_minimum(db, inv, actor_id=actor_id, actor_role=actor_role, override=override)

    # Credit limit check (4.a): exposure is the customer's company-wide open AR.
    on_credit = inv.total - paid_now
    if customer.credit_limit is not None and on_credit > Decimal("0"):
        projected_ar = _customer_open_ar_balance(db, customer.id) + on_credit
        if projected_ar > customer.credit_limit:
            if not allow_credit_limit_override:
                if detailed_exposure:
                    raise ConflictError(
                        f"Posting invoice ({on_credit}) pushes '{customer.name}' AR balance to "
                        f"{projected_ar}, exceeding credit limit {customer.credit_limit}."
                    )
                raise ConflictError(
                    f"Posting invoice ({on_credit}) would exceed the credit limit "
                    f"{customer.credit_limit} of '{customer.name}' (company-wide exposure)."
                )
            if actor_role is not None and not has_permission(
                actor_role, "sales:override_credit_limit"
            ):
                raise ForbiddenError(
                    "Overriding customer credit limit requires sales:override_credit_limit"
                )
            if not credit_limit_override_reason or len(credit_limit_override_reason.strip()) < 3:
                raise ValidationDomainError(
                    "credit_limit_override_reason (min 3 characters) is required for override"
                )
            inv.credit_limit_overridden = True
            inv.credit_limit_approved_by = actor_id
            inv.credit_limit_override_reason = credit_limit_override_reason.strip()

    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ar_acc_id = acc_defaults["ar"]
    sales_acc_id = acc_defaults["sales"]
    cogs_acc_id = acc_defaults["cogs"]
    sni_acc_id = acc_defaults["sni"]
    inv_default_id = acc_defaults["inventory"]
    if not all([ar_acc_id, sales_acc_id, cogs_acc_id, sni_acc_id, inv_default_id]):
        raise ValidationDomainError("Required AR / Sales / COGS / Inventory GL accounts not set")
    assert ar_acc_id and sales_acc_id and cogs_acc_id and sni_acc_id and inv_default_id

    from app.services.subscription_service import create_subscription_record

    shipment: Shipment | None = None
    if inv.shipment_id is not None:
        shipment = db.scalar(
            select(Shipment)
            .options(selectinload(Shipment.items), selectinload(Shipment.serials))
            .where(Shipment.id == inv.shipment_id)
            .with_for_update(of=Shipment)
        )
        if shipment is None:
            raise NotFoundError("Linked shipment not found")
        if shipment.invoice_id is not None and shipment.invoice_id != inv.id:
            raise ConflictError(
                f"Shipment '{shipment.shipment_code}' is already invoiced"
            )

    # Lock items & warehouse balances deterministically for standalone/quotation invoices
    if shipment is None:
        for ln in sorted(inv.lines, key=lambda x: str(x.item_id)):
            item = db.get(InventoryItem, ln.item_id)
            assert item is not None
            if item.item_type != ItemType.SERVICE.value:
                lock_or_create_balance(db, item_id=item.id, location_id=loc.id)
        lock_item_costs(db, (ln.item_id for ln in inv.lines))
    batches = _plan_batches(db, inv, loc)

    je_lines: list[JournalLineInput] = []
    if inv.total > Decimal("0"):
        je_lines.append(
            JournalLineInput(
                account_id=ar_acc_id,
                debit=inv.total,
                credit=Decimal("0"),
                recipient_id=inv.customer_id,
                location_id=loc.id,
                description=f"Accounts Receivable for Invoice {inv.invoice_number}",
            )
        )

    total_cogs = Decimal("0")
    created_movements = []
    rev_by_account: dict[uuid.UUID, Decimal] = {}

    for ln in inv.lines:
        item = db.get(InventoryItem, ln.item_id)
        assert item is not None

        if ln.line_total > Decimal("0"):
            rev_acc = item.sales_account_id or sales_acc_id
            rev_by_account[rev_acc] = rev_by_account.get(rev_acc, Decimal("0")) + ln.line_total

        if shipment is not None and ln.shipment_item_id is not None:
            # Rule 1.a: Linked to dispatched shipment — do NOT deduct stock again; clear SNI (1400)
            s_item = next(
                (si for si in shipment.items if si.id == ln.shipment_item_id), None
            )
            if s_item is None:
                raise NotFoundError("Referenced shipment item not found")
            wh_unit_cost = (
                quantize_cost(s_item.unit_cost)
                if s_item.unit_cost is not None
                else get_warehouse_unit_cost(db, item=item, location_id=loc.id)
            )
            ln.cogs_unit_cost = wh_unit_cost
            if item.item_type != ItemType.SERVICE.value:
                line_cogs = quantize_money(ln.quantity * wh_unit_cost)
                ln.cogs_total = line_cogs
                total_cogs += line_cogs
                if line_cogs > Decimal("0"):
                    line_cogs_acc = item.cogs_account_id or cogs_acc_id
                    je_lines.append(
                        JournalLineInput(
                            account_id=line_cogs_acc,
                            debit=line_cogs,
                            credit=Decimal("0"),
                            recipient_id=inv.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"COGS {item.sku} on {inv.invoice_number}",
                        )
                    )
                    je_lines.append(
                        JournalLineInput(
                            account_id=sni_acc_id,
                            debit=Decimal("0"),
                            credit=line_cogs,
                            recipient_id=inv.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=(
                                f"Clear Shipped Not Invoiced ({shipment.shipment_code})"
                            ),
                        )
                    )
        else:
            # Standalone or Quotation-converted Invoice -> deduct stock at posting!
            if item.item_type == ItemType.SERVICE.value:
                ln.cogs_unit_cost = quantize_cost(item.unit_cost)
                ln.cogs_total = Decimal("0")
                if item.is_recurring:
                    whole_periods = (
                        int(ln.quantity)
                        if ln.quantity == ln.quantity.to_integral_value() and ln.quantity >= 1
                        else 1
                    )
                    eff_price = (
                        quantize_cost(ln.line_total / ln.quantity)
                        if ln.quantity > 0
                        else ln.unit_price
                    )
                    create_subscription_record(
                        db,
                        service_item=item,
                        recipient_id=inv.customer_id,
                        party_name=customer.company_name or customer.name,
                        direction="customer",
                        reference_label=inv.invoice_number,
                        billing_period_months=item.billing_period_months or 12,
                        periods_per_cycle=whole_periods,
                        start_date=inv.invoice_date,
                        next_renewal_date=None,
                        recurring_cost=item.unit_cost,
                        recurring_price=eff_price,
                        auto_renew=True,
                        notes=inv.notes or f"Created from Invoice {inv.invoice_number}",
                        actor_id=actor_id,
                    )
            else:
                picked = pick_in_stock_serials_for_location(
                    db,
                    item=item,
                    location=loc,
                    quantity=ln.quantity,
                    requested_serials=list(ln.serial_numbers or []),
                )
                ln.serial_numbers = [su.serial_number for su in picked]

                wh_unit_cost = get_warehouse_unit_cost(db, item=item, location_id=loc.id)
                line_cogs = quantize_money(ln.quantity * wh_unit_cost)
                ln.cogs_unit_cost = wh_unit_cost
                ln.cogs_total = line_cogs
                total_cogs += line_cogs

                mv = apply_stock_movement(
                    db,
                    item=item,
                    location_id=loc.id,
                    quantity_delta=-ln.quantity,
                    movement_type=MovementType.SALES_OUT,
                    performed_by=actor_id,
                    source_location_id=loc.id,
                    reference_type=MovementReferenceType.SALES_INVOICE,
                    reference_id=inv.invoice_number,
                    unit_cost=wh_unit_cost,
                    total_cost=quantize_cost(-ln.quantity * wh_unit_cost),
                    reason=f"Sold via Invoice {inv.invoice_number}",
                    lock_already_held=True,
                    allow_negative=True,
                    batches=batches.get(ln.line_no),
                )
                left = lock_or_create_balance(
                    db, item_id=item.id, location_id=loc.id
                ).quantity_on_hand
                if left < Decimal("0"):
                    record_audit(
                        db,
                        actor_id=actor_id,
                        action="stock.sold_below_zero",
                        entity_type="sales_invoice",
                        entity_id=str(inv.id),
                        details={
                            "invoice_number": inv.invoice_number,
                            "sku": item.sku,
                            "location": loc.code,
                            "quantity_after": str(left),
                        },
                    )
                db.flush()
                ln.stock_movement_id = mv.id
                created_movements.append(mv)

                for su in picked:
                    su.status = SerialStatus.SHIPPED.value
                    su.current_location_id = None
                    su.notes = f"Sold on Invoice {inv.invoice_number}"

                if line_cogs > Decimal("0"):
                    line_cogs_acc = item.cogs_account_id or cogs_acc_id
                    line_inv_acc = (
                        item.inventory_account_id
                        or loc.inventory_account_id
                        or inv_default_id
                    )
                    je_lines.append(
                        JournalLineInput(
                            account_id=line_cogs_acc,
                            debit=line_cogs,
                            credit=Decimal("0"),
                            recipient_id=inv.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"COGS {item.sku} on {inv.invoice_number}",
                        )
                    )
                    je_lines.append(
                        JournalLineInput(
                            account_id=line_inv_acc,
                            debit=Decimal("0"),
                            credit=line_cogs,
                            recipient_id=inv.customer_id,
                            location_id=loc.id,
                            item_id=item.id,
                            description=f"Deduct inventory on {inv.invoice_number}",
                        )
                    )

    for rev_acc, amt in rev_by_account.items():
        if amt > Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=rev_acc,
                    debit=Decimal("0"),
                    credit=quantize_money(amt),
                    recipient_id=inv.customer_id,
                    location_id=loc.id,
                    description=f"Sales Revenue for {inv.invoice_number}",
                )
            )

    if shipment is not None:
        shipment.invoice_id = inv.id

    inv.total_cogs = quantize_money(total_cogs)
    if je_lines:
        je = create_and_post_journal_entry(
            db,
            entry_date=inv.invoice_date,
            memo=f"Sales Invoice {inv.invoice_number} — {customer.name}",
            lines=je_lines,
            source_type=JournalSourceType.SALES_INVOICE,
            source_id=str(inv.id),
            source_reference=inv.invoice_number,
            actor_id=actor_id,
            branch_id=inv.branch_id,
            also_lock=also_lock,
            commit=False,
        )
        inv.journal_entry_id = je.id
        for mv in created_movements:
            mv.journal_entry_id = je.id

    inv.status = (
        SalesInvoiceStatus.PAID.value
        if inv.total == Decimal("0")
        else SalesInvoiceStatus.POSTED.value
    )
    inv.posted_by = actor_id
    inv.posted_at = datetime.now(UTC)


def create_sales_invoice(
    db: Session,
    payload: SalesInvoiceCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
    commit: bool = True,
    flag_low_prices: bool = False,
    also_lock: Iterable[uuid.UUID | None] = (),
    at_counter: bool = False,
    paid_now: Decimal = Decimal("0"),
    offers: Sequence[AppliedOffer | None] | None = None,
) -> SalesInvoiceDetailOut:
    """Create (and optionally post) a sales invoice on the active write branch; its stock
    location must be in that branch. ``flag_low_prices`` (recurring runs, nobody is there to
    answer) keeps a draft below the minimum price and marks it; posting still refuses it.
    ``also_lock``: accounts of the payment that follows in the same transaction.
    ``at_counter``: a POS checkout, which has checked ``pos:sell``, discounts and approvals.
    ``offers``: of a POS checkout, per line; their saving is already in the line discounts."""
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="sales_invoice_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return SalesInvoiceDetailOut.model_validate(cached)

    if payload.post_immediately and not at_counter and actor_role is not None and (
        not has_permission(actor_role, "sales:post")
    ):
        raise ForbiddenError("Posting sales invoices requires sales:post permission")

    customer = _resolve_customer(db, payload.customer_id)
    loc = _resolve_location_opt(db, scope, payload.location_id)
    inv_date = payload.invoice_date or business_today()
    due_date = payload.due_date or (inv_date + timedelta(days=customer.payment_terms_days or 30))

    lines, subtotal, disc_total, total = build_invoice_lines(
        db,
        payload.lines,
        customer_id=customer.id,
        branch_id=branch_id,
        on_date=payload.invoice_date,
    )
    offer_total = Decimal("0")
    for line, offer in zip(lines, offers or [None] * len(lines), strict=True):
        if offer is not None:
            offer.put_on(line)
            offer_total += offer.amount
    sys_settings = get_system_settings(db)
    inv_num = next_sequence_codes(db, prefix=sys_settings.invoice_prefix, count=1)[0]

    inv = SalesInvoice(
        branch_id=branch_id,
        invoice_number=inv_num,
        customer_id=customer.id,
        location_id=loc.id,
        invoice_date=inv_date,
        due_date=due_date,
        status=SalesInvoiceStatus.DRAFT.value,
        subtotal=subtotal,
        discount_total=disc_total,
        offer_discount_total=offer_total,
        total=total,
        notes=payload.notes,
        created_by=actor_id,
        lines=lines,
    )
    db.add(inv)
    db.flush()

    if payload.post_immediately:
        _post_sales_invoice_locked(
            db,
            inv,
            actor_id=actor_id,
            actor_role=actor_role,
            allow_credit_limit_override=payload.allow_credit_limit_override,
            credit_limit_override_reason=payload.credit_limit_override_reason,
            detailed_exposure=scope.is_group,
            override=_override(payload),
            also_lock=also_lock,
            paid_now=paid_now,
        )
    else:
        enforce_minimum(
            db,
            inv,
            actor_id=actor_id,
            actor_role=actor_role,
            override=_override(payload),
            flag_only=flag_low_prices,
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="sales_invoice.post" if payload.post_immediately else "sales_invoice.create_draft",
        entity_type="sales_invoice",
        entity_id=str(inv.id),
        details={
            "invoice_number": inv.invoice_number,
            "customer_id": str(customer.id),
            "total": str(inv.total),
            "status": inv.status,
        },
    )
    db.flush()
    db.expire_all()
    detail = get_sales_invoice_detail(db, inv.id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="sales_invoice_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=detail.model_dump(mode="json"),
            actor_id=actor_id,
        )
    if commit:
        db.commit()
    return detail


def create_invoice_from_shipment(
    db: Session,
    payload: SalesInvoiceFromShipmentRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
    idempotency_key: str | None = None,
) -> SalesInvoiceDetailOut:
    """Create a Sales Invoice from a confirmed Shipment without double-deducting stock.

    Shipments (a hidden module) are not branch-aware and only use head-office locations; the
    invoice lands on the branch of the shipment's source location, which must be the active
    write branch (404 when the user cannot access it, 422 for another accessible branch).
    """
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db,
        scope="invoice_from_shipment",
        key=idempotency_key,
        request_hash=req_hash,
    )
    if cached is not None:
        return SalesInvoiceDetailOut.model_validate(cached)

    if payload.post_immediately and actor_role is not None and not has_permission(
        actor_role, "sales:post"
    ):
        raise ForbiddenError("Posting sales invoices requires sales:post permission")

    shipment = db.scalar(
        select(Shipment)
        .options(
            selectinload(Shipment.items).selectinload(ShipmentItem.item),
            selectinload(Shipment.serials).selectinload(ShipmentSerial.serial_unit),
        )
        .where(Shipment.id == payload.shipment_id)
        .with_for_update(of=Shipment)
    )
    if shipment is None:
        raise NotFoundError("Shipment not found")
    if shipment.status in {ShipmentStatus.DRAFT.value, ShipmentStatus.CANCELLED.value}:
        raise ConflictError(
            f"Shipment '{shipment.shipment_code}' in status '{shipment.status}' "
            "must be confirmed before invoicing"
        )
    assert_location_in_scope(
        db, scope, shipment.source_location_id, for_write=True, message="Shipment not found"
    )
    if shipment.invoice_id is not None:
        raise ConflictError(
            f"Shipment '{shipment.shipment_code}' has already been converted to an invoice"
        )

    cust_id = payload.customer_id or shipment.recipient_id
    if cust_id is None:
        raise ValidationDomainError(
            "Select customer_id for shipment without a linked directory customer"
        )
    customer = _resolve_customer(db, cust_id)

    overrides_by_si = {ov.shipment_item_id: ov for ov in payload.line_overrides}
    serials_by_si: dict[uuid.UUID, list[str]] = {}
    for ss in shipment.serials:
        serials_by_si.setdefault(ss.shipment_item_id, []).append(ss.serial_unit.serial_number)

    inv_date = payload.invoice_date or shipment.shipment_date or date.today()
    due_date = payload.due_date or (
        inv_date + timedelta(days=customer.payment_terms_days or 30)
    )

    inv_lines: list[SalesInvoiceLine] = []
    subtotal = Decimal("0")
    disc_total = Decimal("0")
    net_total = Decimal("0")

    prices = DefaultPrices.load(
        db,
        {si.item_id for si in shipment.items},
        customer_id=customer.id,
        branch_id=branch_id,
        on_date=inv_date,
    )
    for idx, si in enumerate(shipment.items, start=1):
        ov = overrides_by_si.get(si.id)
        # Shipments are counted in the base unit.
        shipped = LineEntry(si.quantity, Decimal("0"), Decimal("0"))
        raw_price = ov.unit_price if ov is not None else None
        if raw_price is None:
            raw_price = si.unit_price
        if raw_price is None:
            raw_price = prices.price_of(si.item, shipped)
        shipped = with_price(shipped, raw_price, default_base_price=Decimal("0"))
        l_sub = shipped.gross
        disc_pct, disc_amt, l_net, desc = _compute_line_pricing(
            item=si.item,
            line_sub=l_sub,
            discount_percent=ov.discount_percent if ov else Decimal("0"),
            raw_discount_amount=ov.discount_amount if ov else None,
            raw_description=ov.description if ov else si.notes,
        )
        subtotal += l_sub
        disc_total += disc_amt
        net_total += l_net
        inv_lines.append(
            SalesInvoiceLine(
                line_no=idx,
                item_id=si.item_id,
                shipment_item_id=si.id,
                description=desc,
                quantity=si.quantity,
                unit_price=shipped.unit_price,
                discount_percent=disc_pct,
                discount_amount=disc_amt,
                line_subtotal=l_sub,
                line_total=l_net,
                cogs_unit_cost=si.unit_cost or Decimal("0"),
                cogs_total=quantize_money(si.quantity * (si.unit_cost or Decimal("0"))),
                serial_numbers=sorted(serials_by_si.get(si.id, [])),
            )
        )

    sys_settings = get_system_settings(db)
    inv_num = next_sequence_codes(db, prefix=sys_settings.invoice_prefix, count=1)[0]

    inv = SalesInvoice(
        branch_id=branch_id,  # = the shipment source location's branch (checked above)
        invoice_number=inv_num,
        customer_id=customer.id,
        shipment_id=shipment.id,
        location_id=shipment.source_location_id,
        invoice_date=inv_date,
        due_date=due_date,
        status=SalesInvoiceStatus.DRAFT.value,
        subtotal=quantize_money(subtotal),
        discount_total=quantize_money(disc_total),
        total=quantize_money(net_total),
        notes=payload.notes or shipment.notes,
        created_by=actor_id,
        lines=inv_lines,
    )
    db.add(inv)
    db.flush()
    shipment.invoice_id = inv.id

    if payload.post_immediately:
        _post_sales_invoice_locked(
            db,
            inv,
            actor_id=actor_id,
            actor_role=actor_role,
            allow_credit_limit_override=payload.allow_credit_limit_override,
            credit_limit_override_reason=payload.credit_limit_override_reason,
            detailed_exposure=scope.is_group,
            override=_override(payload),
        )
    else:
        enforce_minimum(
            db, inv, actor_id=actor_id, actor_role=actor_role, override=_override(payload)
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="sales_invoice.create_from_shipment",
        entity_type="sales_invoice",
        entity_id=str(inv.id),
        details={
            "invoice_number": inv.invoice_number,
            "shipment_code": shipment.shipment_code,
            "posted": payload.post_immediately,
        },
    )
    db.flush()
    db.expire_all()
    detail = get_sales_invoice_detail(db, inv.id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="invoice_from_shipment",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=detail.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return detail


def update_draft_sales_invoice(
    db: Session,
    invoice_id: uuid.UUID,
    payload: SalesInvoiceUpdateDraftRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
) -> SalesInvoiceDetailOut:
    _assert_invoice_in_scope(db, scope, invoice_id, for_write=True)
    inv = db.scalar(
        select(SalesInvoice)
        .options(selectinload(SalesInvoice.lines))
        .where(SalesInvoice.id == invoice_id)
        .with_for_update(of=SalesInvoice)
        .execution_options(populate_existing=True)
    )
    if inv is None:
        raise NotFoundError("Sales invoice not found")
    if inv.status != SalesInvoiceStatus.DRAFT.value:
        raise ConflictError(
            "Posted sales invoices cannot be edited; reverse and issue a new invoice instead."
        )

    new_customer = payload.customer_id is not None and payload.customer_id != inv.customer_id
    if payload.customer_id is not None:
        inv.customer_id = _resolve_customer(db, payload.customer_id).id
    if new_customer:
        clear_approvals(inv.lines)
    if payload.location_id is not None and inv.shipment_id is None:
        inv.location_id = _resolve_location_opt(db, scope, payload.location_id).id
    if payload.invoice_date is not None:
        inv.invoice_date = payload.invoice_date
    if payload.due_date is not None:
        inv.due_date = payload.due_date
    if "notes" in payload.model_fields_set:
        inv.notes = payload.notes

    if payload.lines is not None:
        if inv.shipment_id is not None:
            raise ConflictError("Cannot replace line items on a shipment-linked invoice draft")
        old_lines = list(inv.lines)
        inv.lines.clear()
        db.flush()
        new_lines, sub, disc, tot = build_invoice_lines(
            db,
            payload.lines,
            kept_units(old_lines),
            customer_id=inv.customer_id,
            branch_id=inv.branch_id,
            on_date=inv.invoice_date,
        )
        carry_approvals(old_lines, new_lines)
        inv.lines.extend(new_lines)
        inv.subtotal = sub
        inv.discount_total = disc
        inv.total = tot
    if new_customer or payload.lines is not None or payload.allow_min_price_override:
        db.flush()
        enforce_minimum(
            db, inv, actor_id=actor_id, actor_role=actor_role, override=_override(payload)
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="sales_invoice.update_draft",
        entity_type="sales_invoice",
        entity_id=str(inv.id),
        details={"invoice_number": inv.invoice_number, "total": str(inv.total)},
    )
    db.commit()
    return get_sales_invoice_detail(db, inv.id)


def delete_draft_sales_invoice(
    db: Session, invoice_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> None:
    _assert_invoice_in_scope(db, scope, invoice_id, for_write=True)
    inv = db.scalar(
        select(SalesInvoice)
        .where(SalesInvoice.id == invoice_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if inv is None:
        raise NotFoundError("Sales invoice not found")
    if inv.status != SalesInvoiceStatus.DRAFT.value:
        raise ConflictError(
            "Posted sales invoices cannot be deleted; use Reversal instead."
        )
    if inv.shipment_id is not None:
        sh = db.get(Shipment, inv.shipment_id)
        if sh is not None:
            sh.invoice_id = None
    if inv.quotation_id is not None:
        q = db.get(Quotation, inv.quotation_id)
        if q is not None:
            q.converted_invoice_id = None
            q.status = QuotationStatus.ACCEPTED.value
    inv_num = inv.invoice_number
    db.delete(inv)
    record_audit(
        db,
        actor_id=actor_id,
        action="sales_invoice.delete_draft",
        entity_type="sales_invoice",
        entity_id=str(invoice_id),
        details={"invoice_number": inv_num},
    )
    db.commit()


def post_sales_invoice(
    db: Session,
    invoice_id: uuid.UUID,
    payload: SalesInvoicePostRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    actor_role: PermissionHolder | None = None,
) -> SalesInvoiceDetailOut:
    _assert_invoice_in_scope(db, scope, invoice_id, for_write=True)
    inv = db.scalar(
        select(SalesInvoice)
        .options(selectinload(SalesInvoice.lines))
        .where(SalesInvoice.id == invoice_id)
        .with_for_update(of=SalesInvoice)
        .execution_options(populate_existing=True)
    )
    if inv is None:
        raise NotFoundError("Sales invoice not found")

    _post_sales_invoice_locked(
        db,
        inv,
        actor_id=actor_id,
        actor_role=actor_role,
        allow_credit_limit_override=payload.allow_credit_limit_override,
        credit_limit_override_reason=payload.credit_limit_override_reason,
        detailed_exposure=scope.is_group,
        override=_override(payload),
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="sales_invoice.post",
        entity_type="sales_invoice",
        entity_id=str(inv.id),
        details={"invoice_number": inv.invoice_number, "total": str(inv.total)},
    )
    db.commit()
    return get_sales_invoice_detail(db, inv.id)


def reverse_sales_invoice(
    db: Session,
    invoice_id: uuid.UUID,
    payload: SalesInvoiceReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    commit: bool = True,
) -> SalesInvoiceDetailOut:
    _assert_invoice_in_scope(db, scope, invoice_id, for_write=True)
    inv = db.scalar(
        select(SalesInvoice)
        .options(selectinload(SalesInvoice.lines).selectinload(SalesInvoiceLine.item))
        .where(SalesInvoice.id == invoice_id)
        .with_for_update(of=SalesInvoice)
        .execution_options(populate_existing=True)
    )
    if inv is None:
        raise NotFoundError("Sales invoice not found")
    if inv.status == SalesInvoiceStatus.REVERSED.value:
        raise ConflictError("Sales invoice is already reversed")
    if inv.status == SalesInvoiceStatus.DRAFT.value:
        raise ConflictError("Draft invoices can be deleted directly instead of reversed")
    if inv.amount_paid > Decimal("0") or inv.amount_credited > Decimal("0"):
        raise ConflictError(
            "Cannot reverse an invoice with customer payments or sales return credits; "
            "reverse payments or returns first."
        )

    loc = db.get(Location, inv.location_id)
    assert loc is not None
    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ar_acc_id = acc_defaults["ar"]
    sales_acc_id = acc_defaults["sales"]
    cogs_acc_id = acc_defaults["cogs"]
    sni_acc_id = acc_defaults["sni"]
    inv_default_id = acc_defaults["inventory"]
    assert ar_acc_id and sales_acc_id and cogs_acc_id and sni_acc_id and inv_default_id

    if inv.shipment_id is None:
        # One order for all documents (by item), so that two of them cannot wait for each other.
        for item_id in sorted(
            {ln.item_id for ln in inv.lines if ln.item.item_type != ItemType.SERVICE.value},
            key=str,
        ):
            lock_or_create_balance(db, item_id=item_id, location_id=loc.id)
        lock_item_costs(db, (ln.item_id for ln in inv.lines))

    rev_lines: list[JournalLineInput] = []
    # Cost differences of goods that arrive for stock below zero; posted in the same journal.
    settlement_lines: list[JournalLineInput] = []
    restored: list[StockMovement] = []
    if inv.total > Decimal("0"):
        rev_lines.append(
            JournalLineInput(
                account_id=ar_acc_id,
                debit=Decimal("0"),
                credit=inv.total,
                recipient_id=inv.customer_id,
                location_id=loc.id,
                description=f"Reverse AR on {inv.invoice_number}",
            )
        )

    rev_by_account: dict[uuid.UUID, Decimal] = {}
    for ln in inv.lines:
        item = ln.item
        if ln.line_total > Decimal("0"):
            rev_acc = item.sales_account_id or sales_acc_id
            rev_by_account[rev_acc] = rev_by_account.get(rev_acc, Decimal("0")) + ln.line_total

        if inv.shipment_id is not None and ln.shipment_item_id is not None:
            if ln.cogs_total > Decimal("0"):
                line_cogs_acc = item.cogs_account_id or cogs_acc_id
                rev_lines.append(
                    JournalLineInput(
                        account_id=sni_acc_id,
                        debit=ln.cogs_total,
                        credit=Decimal("0"),
                        recipient_id=inv.customer_id,
                        location_id=loc.id,
                        item_id=item.id,
                        description=f"Restore SNI on reversal of {inv.invoice_number}",
                    )
                )
                rev_lines.append(
                    JournalLineInput(
                        account_id=line_cogs_acc,
                        debit=Decimal("0"),
                        credit=ln.cogs_total,
                        recipient_id=inv.customer_id,
                        location_id=loc.id,
                        item_id=item.id,
                        description=f"Reverse COGS on {inv.invoice_number}",
                    )
                )
        elif item.item_type != ItemType.SERVICE.value:
            update_weighted_average_cost(
                db,
                item=item,
                added_qty=ln.quantity,
                incoming_unit_cost=ln.cogs_unit_cost,
                location_id=loc.id,
            )
            movement = apply_stock_movement(
                db,
                item=item,
                location_id=loc.id,
                quantity_delta=ln.quantity,
                movement_type=MovementType.REVERSAL,
                performed_by=actor_id,
                dest_location_id=loc.id,
                reference_type=MovementReferenceType.REVERSAL,
                reference_id=inv.invoice_number,
                reversed_movement_id=ln.stock_movement_id,
                unit_cost=ln.cogs_unit_cost,
                total_cost=quantize_cost(ln.cogs_total),
                reason=f"Reverse Invoice {inv.invoice_number}: {payload.reason.strip()}",
                lock_already_held=True,
                settlement_lines=settlement_lines,
            )
            restored.append(movement)
            if ln.serial_numbers:
                sus = list(
                    db.scalars(
                        select(SerialUnit)
                        .where(SerialUnit.serial_number.in_(list(ln.serial_numbers)))
                        .with_for_update()
                    ).all()
                )
                for su in sus:
                    if su.status != SerialStatus.SHIPPED.value:
                        raise ConflictError(
                            f"Serial '{su.serial_number}' status changed from "
                            f"'{SerialStatus.SHIPPED.value}' and cannot reverse"
                        )
                    su.status = SerialStatus.IN_STOCK.value
                    su.current_location_id = loc.id
                    su.notes = f"Restored on reversal of {inv.invoice_number}"
            if ln.cogs_total > Decimal("0"):
                line_cogs_acc = item.cogs_account_id or cogs_acc_id
                line_inv_acc = (
                    item.inventory_account_id or loc.inventory_account_id or inv_default_id
                )
                rev_lines.append(
                    JournalLineInput(
                        account_id=line_inv_acc,
                        debit=ln.cogs_total,
                        credit=Decimal("0"),
                        recipient_id=inv.customer_id,
                        location_id=loc.id,
                        item_id=item.id,
                        description=f"Restore inventory on reversal of {inv.invoice_number}",
                    )
                )
                rev_lines.append(
                    JournalLineInput(
                        account_id=line_cogs_acc,
                        debit=Decimal("0"),
                        credit=ln.cogs_total,
                        recipient_id=inv.customer_id,
                        location_id=loc.id,
                        item_id=item.id,
                        description=f"Reverse COGS on {inv.invoice_number}",
                    )
                )

    for rev_acc, amt in rev_by_account.items():
        if amt > Decimal("0"):
            rev_lines.append(
                JournalLineInput(
                    account_id=rev_acc,
                    debit=quantize_money(amt),
                    credit=Decimal("0"),
                    recipient_id=inv.customer_id,
                    location_id=loc.id,
                    description=f"Reverse Sales Revenue on {inv.invoice_number}",
                )
            )

    if inv.shipment_id is None:
        db.execute(
            delete(ServiceSubscription).where(
                ServiceSubscription.reference_label == inv.invoice_number,
                ServiceSubscription.renewal_count == 0,
            )
        )
    else:
        sh = db.get(Shipment, inv.shipment_id)
        if sh is not None:
            sh.invoice_id = None

    if inv.quotation_id is not None:
        q = db.get(Quotation, inv.quotation_id)
        if q is not None and q.converted_invoice_id == inv.id:
            q.converted_invoice_id = None
            q.status = QuotationStatus.ACCEPTED.value

    rev_lines.extend(settlement_lines)
    # Without an invoice journal (no price, no cost) only a cost difference is posted.
    if rev_lines and (inv.journal_entry_id is not None or settlement_lines):
        rev_je = create_and_post_journal_entry(
            db,
            entry_date=payload.reversal_date or date.today(),
            memo=f"Reverse Sales Invoice {inv.invoice_number}: {payload.reason.strip()}",
            lines=rev_lines,
            source_type=JournalSourceType.REVERSAL,
            source_id=str(inv.id),
            source_reference=inv.invoice_number,
            reversed_entry_id=inv.journal_entry_id,
            actor_id=actor_id,
            branch_id=inv.branch_id,
            commit=False,
        )
        orig_je = (
            db.get(JournalEntry, inv.journal_entry_id) if inv.journal_entry_id else None
        )
        if orig_je is not None:
            orig_je.status = JournalStatus.REVERSED.value
        inv.reversal_journal_entry_id = rev_je.id
        for movement in restored:
            movement.journal_entry_id = rev_je.id

    inv.status = SalesInvoiceStatus.REVERSED.value
    inv.reversed_by = actor_id
    inv.reversed_at = datetime.now(UTC)
    inv.reversal_reason = payload.reason.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="sales_invoice.reverse",
        entity_type="sales_invoice",
        entity_id=str(inv.id),
        details={"invoice_number": inv.invoice_number, "reason": inv.reversal_reason},
    )
    db.flush()
    if commit:
        db.commit()
    return get_sales_invoice_detail(db, inv.id)


# ─────────────────────────────────────────────────────────────────────────────
# Customer Payments
# ─────────────────────────────────────────────────────────────────────────────


def _to_customer_payment_out(
    p: CustomerPayment, users: dict[uuid.UUID, str], codes: dict[uuid.UUID, str]
) -> CustomerPaymentOut:
    return CustomerPaymentOut(
        id=p.id,
        branch_id=p.branch_id,
        branch_code=codes.get(p.branch_id, ""),
        payment_number=p.payment_number,
        customer_id=p.customer_id,
        customer_name=p.customer.name,
        payment_date=p.payment_date,
        deposit_account_id=p.deposit_account_id,
        deposit_account_code=p.deposit_account.code,
        deposit_account_name=p.deposit_account.name,
        payment_method=p.payment_method,
        reference_number=p.reference_number,
        total_amount=p.total_amount,
        payment_mode_id=p.payment_mode_id,
        payment_mode_name=p.payment_mode.name if p.payment_mode else None,
        charge_amount=p.charge_amount,
        drawer_session_id=p.drawer_session_id,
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
            CustomerPaymentAllocationOut(
                id=a.id,
                invoice_id=a.invoice_id,
                invoice_number=a.invoice.invoice_number,
                amount_applied=a.amount_applied,
            )
            for a in p.allocations
        ],
    )


def get_customer_payment(
    db: Session, payment_id: uuid.UUID, *, scope: BranchScope | None = None
) -> CustomerPaymentOut:
    """One payment; with a scope (API reads) a payment of another branch is 404."""
    if scope is not None:
        _assert_payment_in_scope(db, scope, payment_id, for_write=False)
    p = db.scalar(
        select(CustomerPayment)
        .options(
            selectinload(CustomerPayment.customer),
            selectinload(CustomerPayment.deposit_account),
            selectinload(CustomerPayment.payment_mode),
            selectinload(CustomerPayment.allocations).selectinload(
                CustomerPaymentAllocation.invoice
            ),
        )
        .where(CustomerPayment.id == payment_id)
    )
    if p is None:
        raise NotFoundError("Customer payment not found")
    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    return _to_customer_payment_out(p, users, branch_codes(db))


def _payments_stmt(
    scope: BranchScope, customer_id: uuid.UUID | None
) -> Select[CustomerPayment]:
    stmt = scope.filter(select(CustomerPayment), CustomerPayment.branch_id)
    if customer_id is not None:
        stmt = stmt.where(CustomerPayment.customer_id == customer_id)
    return stmt


def _payments_out(
    db: Session, stmt: Select[CustomerPayment]
) -> list[CustomerPaymentOut]:
    rows = db.scalars(
        stmt.options(
            selectinload(CustomerPayment.customer),
            selectinload(CustomerPayment.deposit_account),
            selectinload(CustomerPayment.payment_mode),
            selectinload(CustomerPayment.allocations).selectinload(
                CustomerPaymentAllocation.invoice
            ),
        )
    ).all()
    users = dict(
        db.execute(
            select(User.id, User.username).where(User.id.in_({p.created_by for p in rows}))
        )
        .tuples()
        .all()
    )
    codes = branch_codes(db)
    return [_to_customer_payment_out(p, users, codes) for p in rows]


NEWEST_PAYMENT = (
    CustomerPayment.payment_date.desc(),
    CustomerPayment.created_at.desc(),
    CustomerPayment.id.desc(),
)


def list_customer_payments(
    db: Session,
    *,
    customer_id: uuid.UUID | None = None,
    limit: int = 500,
    scope: BranchScope,
) -> list[CustomerPaymentOut]:
    """The newest payments. Pages use ``page_customer_payments``."""
    return _payments_out(
        db, _payments_stmt(scope, customer_id).order_by(*NEWEST_PAYMENT).limit(limit)
    )


def page_customer_payments(
    db: Session,
    *,
    customer_id: uuid.UUID | None = None,
    search: str | None = None,
    sort: str | None = None,
    page: int = 1,
    page_size: int = 50,
    scope: BranchScope,
) -> tuple[list[CustomerPaymentOut], int]:
    stmt = (
        _payments_stmt(scope, customer_id)
        .join(Recipient, Recipient.id == CustomerPayment.customer_id)
        .join(Account, Account.id == CustomerPayment.deposit_account_id)
    )
    term = (search or "").replace("\x00", "").strip()
    if term:
        stmt = stmt.where(
            or_(
                CustomerPayment.payment_number.icontains(term, autoescape=True),
                CustomerPayment.reference_number.icontains(term, autoescape=True),
                Recipient.name.icontains(term, autoescape=True),
                Recipient.phone.icontains(term, autoescape=True),
            )
        )
    order = order_by_sort(
        sort,
        {
            "payment_number": CustomerPayment.payment_number,
            "customer": Recipient.name,
            "payment_date": CustomerPayment.payment_date,
            "deposit_account": Account.code,
            "status": CustomerPayment.status,
            "total_amount": CustomerPayment.total_amount,
        },
    )
    total = _count(db, stmt.with_only_columns(CustomerPayment.id))
    rows = _payments_out(
        db,
        stmt.order_by(*order, *NEWEST_PAYMENT).offset((page - 1) * page_size).limit(page_size),
    )
    return rows, total


def create_customer_payment(
    db: Session,
    payload: CustomerPaymentCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
    session: DrawerSession | None = None,
    commit: bool = True,
) -> CustomerPaymentOut:
    """Receive a customer payment in the active write branch; every allocated invoice must
    belong to that branch (another branch's invoice: 404 if inaccessible, else 422).

    ``session``: the own open drawer the sale belongs to, already locked (Quick Sale). Call it
    once per payment method with ``commit=False`` to split a bill."""
    doc_branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(doc_branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="customer_payment_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return CustomerPaymentOut.model_validate(cached)

    customer = _resolve_customer(db, payload.customer_id)
    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ar_acc_id = acc_defaults["ar"]
    resolved: ResolvedMode | None = None
    if payload.payment_mode_id is not None:
        resolved = resolve_payment_mode(
            db,
            payload.payment_mode_id,
            branch_id=doc_branch_id,
            reference=payload.reference_number,
            session=session or open_session_of(db, actor_id, branch_id=doc_branch_id),
        )
        dep_acc_id: uuid.UUID | None = resolved.account_id
    else:
        dep_acc_id = payload.deposit_account_id or acc_defaults["bank"]
    if ar_acc_id is None or dep_acc_id is None:
        raise ValidationDomainError("Default AR or Deposit Bank/Cash account is not set")
    dep_acc = _validate_deposit_bank_account(db, dep_acc_id)

    seen: set[uuid.UUID] = set()
    for alloc in payload.allocations:
        if alloc.invoice_id in seen:
            raise ValidationDomainError("Duplicate sales invoice in payment allocations")
        seen.add(alloc.invoice_id)

    inv_ids = sorted(seen, key=str)
    db.flush()
    locked_invs: dict[uuid.UUID, SalesInvoice] = {
        inv.id: inv
        for inv in db.scalars(
            select(SalesInvoice)
            .where(SalesInvoice.id.in_(inv_ids))
            .order_by(SalesInvoice.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    }

    total_amount = Decimal("0")
    alloc_rows: list[CustomerPaymentAllocation] = []
    inv_labels: list[str] = []

    for alloc in payload.allocations:
        inv = locked_invs.get(alloc.invoice_id)
        if inv is None:
            raise NotFoundError(f"Sales invoice {alloc.invoice_id} not found")
        assert_document_in_branch(
            scope,
            inv.branch_id,
            doc_branch_id,
            not_found=f"Sales invoice {alloc.invoice_id} not found",
            label=f"Invoice '{inv.invoice_number}'",
        )
        if inv.customer_id != customer.id:
            raise ValidationDomainError(
                f"Invoice '{inv.invoice_number}' belongs to another customer"
            )
        if inv.status not in {
            SalesInvoiceStatus.POSTED.value,
            SalesInvoiceStatus.PARTIALLY_PAID.value,
        }:
            raise ConflictError(
                f"Invoice '{inv.invoice_number}' with status '{inv.status}' cannot receive payment"
            )
        applied = quantize_money(alloc.amount_applied)
        remaining = _compute_invoice_balance_due(inv)
        if applied > remaining:
            raise ConflictError(
                f"Payment {applied} exceeds remaining balance {remaining} on '{inv.invoice_number}'"
            )
        inv.amount_paid = quantize_money(inv.amount_paid + applied)
        new_rem = _compute_invoice_balance_due(inv)
        inv.status = (
            SalesInvoiceStatus.PAID.value
            if new_rem == Decimal("0")
            else SalesInvoiceStatus.PARTIALLY_PAID.value
        )
        total_amount += applied
        inv_labels.append(inv.invoice_number)
        alloc_rows.append(
            CustomerPaymentAllocation(invoice_id=inv.id, amount_applied=applied)
        )

    total_amount = quantize_money(total_amount)
    pay_date = cash_date(db, dep_acc.id, payload.payment_date)
    charge = resolved.charge(total_amount) if resolved is not None else Decimal("0")
    charge_acc_id = resolved.charge_account_id if resolved is not None else None
    method = resolved.method if resolved is not None else payload.payment_method
    via = resolved.mode.name if resolved is not None else payload.payment_method.value
    # A Quick Sale holds these accounts already (``also_lock``); the number comes after them.
    lock_accounts(db, [dep_acc.id, ar_acc_id, charge_acc_id])
    if resolved is not None:
        refuse_used_txn_ref(db, resolved, branch_id=doc_branch_id)
    sys_settings = get_system_settings(db)
    payment_number = next_sequence_codes(
        db, prefix=sys_settings.customer_payment_prefix, count=1
    )[0]
    payment_id = uuid.uuid4()
    money_lines: list[JournalLineInput] = []
    if total_amount > charge:
        money_lines.append(
            JournalLineInput(
                account_id=dep_acc.id,
                debit=quantize_money(total_amount - charge),
                credit=Decimal("0"),
                recipient_id=customer.id,
                description=f"Received into {dep_acc.name} ({via})",
            )
        )
    if charge > Decimal("0"):
        assert charge_acc_id is not None
        money_lines.append(
            JournalLineInput(
                account_id=charge_acc_id,
                debit=charge,
                credit=Decimal("0"),
                recipient_id=customer.id,
                description=f"{via} charge on {payment_number}",
            )
        )

    je = create_and_post_journal_entry(
        db,
        entry_date=pay_date,
        memo=f"Customer Payment {payment_number} from {customer.name} ({', '.join(inv_labels)})",
        lines=[
            *money_lines,
            JournalLineInput(
                account_id=ar_acc_id,
                debit=Decimal("0"),
                credit=total_amount,
                recipient_id=customer.id,
                description=f"Clear AR for {', '.join(inv_labels)}",
            ),
        ],
        source_type=JournalSourceType.CUSTOMER_PAYMENT,
        source_id=str(payment_id),
        source_reference=payment_number,
        actor_id=actor_id,
        branch_id=doc_branch_id,
        commit=False,
    )
    if session is None:
        # Cash put into a drawer by choosing its account.
        drawer_session_id = db.scalar(
            select(JournalLine.drawer_session_id).where(
                JournalLine.journal_entry_id == je.id, JournalLine.drawer_session_id.is_not(None)
            )
        )
    else:
        drawer_session_id = session.id

    payment = CustomerPayment(
        branch_id=doc_branch_id,
        id=payment_id,
        payment_number=payment_number,
        customer_id=customer.id,
        payment_date=pay_date,
        deposit_account_id=dep_acc.id,
        payment_method=method.value,
        payment_mode_id=resolved.mode.id if resolved is not None else None,
        charge_amount=charge,
        drawer_session_id=drawer_session_id,
        mfs_txn_ref=resolved.txn_ref if resolved is not None else None,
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
        action="customer_payment.create",
        entity_type="customer_payment",
        entity_id=str(payment_id),
        details={
            "payment_number": payment_number,
            "customer_id": str(customer.id),
            "total_amount": str(total_amount),
            "method": via,
            "charge": str(charge),
            "invoices": inv_labels,
        },
    )
    db.flush()
    db.expire_all()
    out = get_customer_payment(db, payment_id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="customer_payment_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    if commit:
        db.commit()
    return out


def reverse_customer_payment(
    db: Session,
    payment_id: uuid.UUID,
    payload: CustomerPaymentReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    commit: bool = True,
) -> CustomerPaymentOut:
    _assert_payment_in_scope(db, scope, payment_id, for_write=True)
    payment = db.scalar(
        select(CustomerPayment)
        .options(selectinload(CustomerPayment.allocations))
        .where(CustomerPayment.id == payment_id)
        .with_for_update(of=CustomerPayment)
    )
    if payment is None:
        raise NotFoundError("Customer payment not found")
    if payment.status == "reversed":
        raise ConflictError("Customer payment is already reversed")

    inv_ids = sorted({a.invoice_id for a in payment.allocations}, key=str)
    locked_invs: dict[uuid.UUID, SalesInvoice] = {
        inv.id: inv
        for inv in db.scalars(
            select(SalesInvoice)
            .where(SalesInvoice.id.in_(inv_ids))
            .order_by(SalesInvoice.id.asc())
            .with_for_update()
        ).all()
    }
    for alloc in payment.allocations:
        inv = locked_invs[alloc.invoice_id]
        inv.amount_paid = quantize_money(max(Decimal("0"), inv.amount_paid - alloc.amount_applied))
        settled = inv.amount_paid + inv.amount_credited
        if settled >= inv.total:
            inv.status = SalesInvoiceStatus.PAID.value
        elif settled > Decimal("0"):
            inv.status = SalesInvoiceStatus.PARTIALLY_PAID.value
        else:
            inv.status = SalesInvoiceStatus.POSTED.value

    # The mirror of what was posted, with the charge and the accounts of that time.
    original_lines = db.scalars(
        select(JournalLine)
        .where(JournalLine.journal_entry_id == payment.journal_entry_id)
        .order_by(JournalLine.line_no.desc())
    ).all()

    rev_je = create_and_post_journal_entry(
        db,
        entry_date=reversal_date(db, payment.journal_entry_id, payload.reversal_date),
        memo=f"Reverse Customer Payment {payment.payment_number}: {payload.reason.strip()}",
        lines=[
            JournalLineInput(
                account_id=line.account_id,
                debit=line.credit,
                credit=line.debit,
                recipient_id=line.recipient_id,
                branch_id=line.branch_id,
                description=(
                    f"Restore AR on reversal of {payment.payment_number}"
                    if line.credit > Decimal("0")
                    else f"Reverse deposit on {payment.payment_number}"
                    if line.account_id == payment.deposit_account_id
                    else f"Reverse charge on {payment.payment_number}"
                ),
            )
            for line in original_lines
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
        action="customer_payment.reverse",
        entity_type="customer_payment",
        entity_id=str(payment.id),
        details={"payment_number": payment.payment_number, "reason": payment.reversal_reason},
    )
    db.flush()
    if commit:
        db.commit()
    return get_customer_payment(db, payment.id)


# ─────────────────────────────────────────────────────────────────────────────
# AR & Shipped-Not-Invoiced (SNI 1400) Reconciliation
# ─────────────────────────────────────────────────────────────────────────────


def reconcile_receivables(db: Session) -> ReceivablesReconciliationOut:
    """Verify AR (1100) and SNI (1400) match open Invoices and uninvoiced Shipment COGS.

    Company-wide on purpose (all branches): the AR/SNI control accounts are company totals."""
    bootstrap_accounting_defaults(db)
    acc_defaults = get_settings_for_account_resolution(db)
    ar_acc = db.get(Account, acc_defaults["ar"]) if acc_defaults["ar"] else None
    sni_acc = db.get(Account, acc_defaults["sni"]) if acc_defaults["sni"] else None

    ar_gl_balance = quantize_money(ar_acc.current_balance) if ar_acc else Decimal("0")
    sni_gl_balance = quantize_money(sni_acc.current_balance) if sni_acc else Decimal("0")

    open_invs = db.scalars(
        select(SalesInvoice).where(
            SalesInvoice.status.in_(
                [
                    SalesInvoiceStatus.POSTED.value,
                    SalesInvoiceStatus.PARTIALLY_PAID.value,
                    SalesInvoiceStatus.PAID.value,
                ]
            )
        )
    ).all()
    open_invoices_balance = quantize_money(
        sum((_compute_invoice_balance_due(inv) for inv in open_invs), Decimal("0"))
    )

    unapplied_raw = db.scalar(
        select(
            func.coalesce(
                func.sum(SalesReturn.credit_left), 0
            )
        ).where(SalesReturn.status == SalesReturnStatus.POSTED.value)
    )
    unapplied_sales_credits = quantize_money(Decimal(unapplied_raw or 0))
    subledger_ar_balance = quantize_money(open_invoices_balance - unapplied_sales_credits)
    ar_variance = quantize_money(subledger_ar_balance - ar_gl_balance)

    active_shipments = db.scalars(
        select(Shipment)
        .options(
            selectinload(Shipment.items).selectinload(ShipmentItem.item),
            selectinload(Shipment.returns).selectinload(ShipmentReturn.items),
        )
        .where(
            Shipment.invoice_id.is_(None),
            Shipment.status.in_(
                [
                    ShipmentStatus.PREPARED.value,
                    ShipmentStatus.DISPATCHED.value,
                    ShipmentStatus.IN_TRANSIT.value,
                    ShipmentStatus.OUT_FOR_DELIVERY.value,
                    ShipmentStatus.DELIVERED.value,
                    ShipmentStatus.DELIVERY_FAILED.value,
                    ShipmentStatus.RETURNED.value,
                ]
            ),
        )
    ).all()
    sni_val = Decimal("0")
    for sh in active_shipments:
        if sh.journal_entry_id is None:
            continue
        item_costs: dict[uuid.UUID, Decimal] = {}
        for si in sh.items:
            if si.item.item_type == ItemType.SERVICE.value:
                continue
            cost = quantize_cost(si.unit_cost or Decimal("0"))
            item_costs[si.item_id] = cost
            sni_val += quantize_money(si.quantity * cost)
        for ret in sh.returns:
            for ri in ret.items:
                if ri.disposition_status == ReturnDisposition.RELEASED_TO_STOCK.value:
                    sni_val -= quantize_money(
                        ri.quantity * item_costs.get(ri.item_id, Decimal("0"))
                    )
    uninvoiced_shipments_cogs = quantize_money(sni_val)
    sni_variance = quantize_money(uninvoiced_shipments_cogs - sni_gl_balance)

    return ReceivablesReconciliationOut(
        ar_gl_balance=ar_gl_balance,
        open_invoices_balance=open_invoices_balance,
        unapplied_sales_credits=unapplied_sales_credits,
        subledger_ar_balance=subledger_ar_balance,
        ar_variance=ar_variance,
        is_ar_reconciled=(ar_variance == Decimal("0")),
        sni_gl_balance=sni_gl_balance,
        uninvoiced_shipments_cogs=uninvoiced_shipments_cogs,
        sni_variance=sni_variance,
        is_sni_reconciled=(sni_variance == Decimal("0")),
    )
