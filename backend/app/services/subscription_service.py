"""Recurring service subscription management, calendar renewal math, and reporting."""

import calendar
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.enums import ItemType
from app.models.catalogue import InventoryItem
from app.models.service_subscription import ServiceSubscription
from app.models.shipment import Recipient
from app.schemas.service_subscription import (
    ServiceSubscriptionCreateRequest,
    ServiceSubscriptionOut,
    ServiceSubscriptionRenewRequest,
    ServiceSubscriptionUpdateRequest,
)
from app.services.audit_service import record_audit
from app.services.inventory_service import quantize_cost
from app.services.sequence_service import next_sequence_codes


def add_calendar_months(start: date, months: int) -> date:
    """Advance a date by exact calendar months while clamping end-of-month dates."""
    total_months = (start.year * 12 + (start.month - 1)) + months
    year, month_idx = divmod(total_months, 12)
    month = month_idx + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def compute_renewal_state(status: str, next_renewal_date: date) -> tuple[int, str]:
    days_left = (next_renewal_date - date.today()).days
    if status != "active":
        return days_left, status
    if days_left < 0:
        return days_left, "overdue"
    if days_left <= 30:
        return days_left, "due_soon"
    return days_left, "active"


def _to_out(sub: ServiceSubscription) -> ServiceSubscriptionOut:
    days_left, renewal_status = compute_renewal_state(sub.status, sub.next_renewal_date)
    return ServiceSubscriptionOut(
        id=sub.id,
        subscription_code=sub.subscription_code,
        service_item_id=sub.service_item_id,
        service_sku=sub.service_item.sku,
        service_name=sub.service_item.name,
        service_unit=sub.service_item.unit_of_measure,
        recipient_id=sub.recipient_id,
        party_name=sub.party_name,
        direction=sub.direction,
        reference_label=sub.reference_label,
        billing_period_months=sub.billing_period_months,
        periods_per_cycle=sub.periods_per_cycle,
        start_date=sub.start_date,
        last_renewed_date=sub.last_renewed_date,
        next_renewal_date=sub.next_renewal_date,
        days_until_renewal=days_left,
        renewal_status=renewal_status,
        recurring_cost=sub.recurring_cost,
        recurring_price=sub.recurring_price,
        auto_renew=sub.auto_renew,
        status=sub.status,
        renewal_count=sub.renewal_count,
        source_shipment_id=sub.source_shipment_id,
        source_po_id=sub.source_po_id,
        notes=sub.notes,
        created_at=sub.created_at,
        updated_at=sub.updated_at,
    )


def create_subscription_record(
    db: Session,
    *,
    service_item: InventoryItem,
    recipient_id: uuid.UUID | None,
    party_name: str | None,
    direction: str,
    reference_label: str | None,
    billing_period_months: int | None,
    periods_per_cycle: int,
    start_date: date | None,
    next_renewal_date: date | None,
    recurring_cost: Decimal | None,
    recurring_price: Decimal | None,
    auto_renew: bool,
    notes: str | None,
    actor_id: uuid.UUID,
    source_shipment_id: uuid.UUID | None = None,
    source_po_id: uuid.UUID | None = None,
) -> ServiceSubscription:
    """Create a ServiceSubscription row inside an existing DB transaction."""
    resolved_party = party_name.strip() if party_name and party_name.strip() else ""
    if recipient_id is not None:
        rec = db.get(Recipient, recipient_id)
        if rec is None:
            raise NotFoundError("Selected customer or vendor recipient not found")
        if not resolved_party:
            resolved_party = rec.company_name or rec.name

    if not resolved_party:
        raise ValidationDomainError("Select a customer/vendor or enter a party name")

    eff_period = billing_period_months or service_item.billing_period_months or 12
    eff_periods_cycle = max(1, periods_per_cycle)
    eff_start = start_date or date.today()
    eff_next = next_renewal_date or add_calendar_months(
        eff_start, eff_period * eff_periods_cycle
    )
    eff_cost = quantize_cost(
        recurring_cost if recurring_cost is not None else service_item.unit_cost
    )
    eff_price = (
        quantize_cost(recurring_price)
        if recurring_price is not None
        else (
            quantize_cost(service_item.selling_price)
            if service_item.selling_price is not None
            else None
        )
    )

    code = next_sequence_codes(db, prefix="QST-SUB", count=1)[0]
    sub = ServiceSubscription(
        subscription_code=code,
        service_item_id=service_item.id,
        recipient_id=recipient_id,
        party_name=resolved_party,
        direction=direction,
        reference_label=reference_label.strip() if reference_label else None,
        billing_period_months=eff_period,
        periods_per_cycle=eff_periods_cycle,
        start_date=eff_start,
        last_renewed_date=None,
        next_renewal_date=eff_next,
        recurring_cost=eff_cost,
        recurring_price=eff_price,
        auto_renew=auto_renew,
        status="active",
        renewal_count=0,
        source_shipment_id=source_shipment_id,
        source_po_id=source_po_id,
        notes=notes,
        created_by=actor_id,
    )
    db.add(sub)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="service_subscription.create",
        entity_type="service_subscription",
        entity_id=str(sub.id),
        details={
            "subscription_code": code,
            "service_sku": service_item.sku,
            "direction": direction,
            "party_name": resolved_party,
            "billing_period_months": eff_period,
            "next_renewal_date": eff_next.isoformat(),
        },
    )
    return sub


def create_subscription(
    db: Session,
    payload: ServiceSubscriptionCreateRequest,
    *,
    actor_id: uuid.UUID,
) -> ServiceSubscriptionOut:
    item = db.get(InventoryItem, payload.service_item_id)
    if item is None or item.is_archived:
        raise NotFoundError("Active service item not found")
    if item.item_type != ItemType.SERVICE.value:
        raise ValidationDomainError(
            f"Item '{item.sku}' is type '{item.item_type}', not a service"
        )

    sub = create_subscription_record(
        db,
        service_item=item,
        recipient_id=payload.recipient_id,
        party_name=payload.party_name,
        direction=payload.direction,
        reference_label=payload.reference_label,
        billing_period_months=payload.billing_period_months,
        periods_per_cycle=payload.periods_per_cycle,
        start_date=payload.start_date,
        next_renewal_date=payload.next_renewal_date,
        recurring_cost=payload.recurring_cost,
        recurring_price=payload.recurring_price,
        auto_renew=payload.auto_renew,
        notes=payload.notes,
        actor_id=actor_id,
    )
    db.commit()
    return get_subscription(db, sub.id)


def get_subscription(db: Session, sub_id: uuid.UUID) -> ServiceSubscriptionOut:
    sub = db.scalar(
        select(ServiceSubscription)
        .options(selectinload(ServiceSubscription.service_item))
        .where(ServiceSubscription.id == sub_id)
    )
    if sub is None:
        raise NotFoundError("Service subscription not found")
    return _to_out(sub)


def list_subscriptions(
    db: Session,
    *,
    service_item_id: uuid.UUID | None = None,
    direction: str | None = None,
    status_filter: str | None = None,
    due_within_days: int | None = None,
    search: str | None = None,
) -> list[ServiceSubscriptionOut]:
    stmt = (
        select(ServiceSubscription)
        .options(selectinload(ServiceSubscription.service_item))
        .join(InventoryItem, ServiceSubscription.service_item_id == InventoryItem.id)
        .order_by(
            ServiceSubscription.next_renewal_date.asc(),
            ServiceSubscription.created_at.desc(),
        )
    )
    if service_item_id is not None:
        stmt = stmt.where(ServiceSubscription.service_item_id == service_item_id)
    if direction:
        stmt = stmt.where(ServiceSubscription.direction == direction)
    if status_filter in {"active", "paused", "cancelled"}:
        stmt = stmt.where(ServiceSubscription.status == status_filter)
    if search and search.strip():
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                ServiceSubscription.subscription_code.ilike(term),
                ServiceSubscription.party_name.ilike(term),
                ServiceSubscription.reference_label.ilike(term),
                InventoryItem.sku.ilike(term),
                InventoryItem.name.ilike(term),
            )
        )

    rows = [_to_out(s) for s in db.scalars(stmt).all()]
    if status_filter in {"due_soon", "overdue"}:
        rows = [r for r in rows if r.renewal_status == status_filter]
    if due_within_days is not None:
        rows = [
            r for r in rows if r.status == "active" and r.days_until_renewal <= due_within_days
        ]
    return rows


def renew_subscription(
    db: Session,
    sub_id: uuid.UUID,
    payload: ServiceSubscriptionRenewRequest,
    *,
    actor_id: uuid.UUID,
) -> ServiceSubscriptionOut:
    sub = db.scalar(
        select(ServiceSubscription)
        .options(selectinload(ServiceSubscription.service_item))
        .where(ServiceSubscription.id == sub_id)
        .with_for_update(of=ServiceSubscription)
    )
    if sub is None:
        raise NotFoundError("Service subscription not found")
    if sub.status == "cancelled":
        raise ConflictError("Cancelled subscription cannot be renewed; reactivate it first")

    today = date.today()
    base_date = today if payload.reset_from_today else sub.next_renewal_date
    next_due = add_calendar_months(base_date, sub.billing_period_months * payload.periods)

    sub.last_renewed_date = today
    sub.next_renewal_date = next_due
    sub.renewal_count += payload.periods
    sub.status = "active"
    if payload.recurring_cost is not None:
        sub.recurring_cost = quantize_cost(payload.recurring_cost)
    if payload.recurring_price is not None:
        sub.recurring_price = quantize_cost(payload.recurring_price)
    if payload.notes is not None and payload.notes.strip():
        sub.notes = payload.notes.strip()

    record_audit(
        db,
        actor_id=actor_id,
        action="service_subscription.renew",
        entity_type="service_subscription",
        entity_id=str(sub.id),
        details={
            "subscription_code": sub.subscription_code,
            "periods": payload.periods,
            "next_renewal_date": next_due.isoformat(),
            "renewal_count": sub.renewal_count,
        },
    )
    db.commit()
    return get_subscription(db, sub.id)


def update_subscription(
    db: Session,
    sub_id: uuid.UUID,
    payload: ServiceSubscriptionUpdateRequest,
    *,
    actor_id: uuid.UUID,
) -> ServiceSubscriptionOut:
    sub = db.scalar(
        select(ServiceSubscription)
        .options(selectinload(ServiceSubscription.service_item))
        .where(ServiceSubscription.id == sub_id)
        .with_for_update(of=ServiceSubscription)
    )
    if sub is None:
        raise NotFoundError("Service subscription not found")

    if payload.reference_label is not None:
        sub.reference_label = payload.reference_label.strip() or None
    if payload.billing_period_months is not None:
        sub.billing_period_months = payload.billing_period_months
    if payload.recurring_cost is not None:
        sub.recurring_cost = quantize_cost(payload.recurring_cost)
    if "recurring_price" in payload.model_fields_set:
        sub.recurring_price = (
            quantize_cost(payload.recurring_price)
            if payload.recurring_price is not None
            else None
        )
    if payload.auto_renew is not None:
        sub.auto_renew = payload.auto_renew
    if payload.status is not None:
        sub.status = payload.status
    if payload.next_renewal_date is not None:
        sub.next_renewal_date = payload.next_renewal_date
    if payload.notes is not None:
        sub.notes = payload.notes

    record_audit(
        db,
        actor_id=actor_id,
        action="service_subscription.update",
        entity_type="service_subscription",
        entity_id=str(sub.id),
        details={"subscription_code": sub.subscription_code, "status": sub.status},
    )
    db.commit()
    return get_subscription(db, sub.id)


def delete_subscription(
    db: Session, sub_id: uuid.UUID, *, actor_id: uuid.UUID
) -> None:
    sub = db.get(ServiceSubscription, sub_id)
    if sub is None:
        raise NotFoundError("Service subscription not found")
    code = sub.subscription_code
    db.delete(sub)
    record_audit(
        db,
        actor_id=actor_id,
        action="service_subscription.delete",
        entity_type="service_subscription",
        entity_id=str(sub_id),
        details={"subscription_code": code},
    )
    db.commit()


def report_recurring_services(db: Session) -> list[dict[str, Any]]:
    """Return recurring service renewal schedule rows for reporting & CSV export."""
    subs = list_subscriptions(db)
    return [
        {
            "subscription_code": s.subscription_code,
            "direction": s.direction,
            "service_sku": s.service_sku,
            "service_name": s.service_name,
            "party_name": s.party_name,
            "reference": s.reference_label or "",
            "period_months": s.billing_period_months,
            "start_date": s.start_date.isoformat(),
            "next_renewal_date": s.next_renewal_date.isoformat(),
            "days_until_renewal": s.days_until_renewal,
            "renewal_status": s.renewal_status,
            "recurring_cost": str(s.recurring_cost),
            "recurring_price": str(s.recurring_price) if s.recurring_price is not None else "",
            "auto_renew": s.auto_renew,
            "renewal_count": s.renewal_count,
        }
        for s in subs
    ]
