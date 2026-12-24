"""API routes for recurring 12-month / periodic service subscriptions and renewals."""

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.service_subscription import (
    ServiceSubscriptionCreateRequest,
    ServiceSubscriptionOut,
    ServiceSubscriptionRenewRequest,
    ServiceSubscriptionUpdateRequest,
)
from app.services.cost_redaction import assert_can_write_costs, redact_costs
from app.services.subscription_service import (
    create_subscription,
    delete_subscription,
    list_subscriptions,
    renew_subscription,
    update_subscription,
)

router = APIRouter(
    prefix="/service-subscriptions",
    tags=["service_subscriptions"],
    route_class=cost_redacting_route(),
)

SUBSCRIPTION_EXPORT_COLUMNS = [
    "subscription_code",
    "direction",
    "service_sku",
    "service_name",
    "party_name",
    "reference",
    "billing_period_months",
    "periods_per_cycle",
    "start_date",
    "last_renewed_date",
    "next_renewal_date",
    "days_until_renewal",
    "renewal_status",
    "status",
    "recurring_cost",
    "recurring_price",
    "auto_renew",
    "renewal_count",
    "notes",
]


@router.get("/export")
def export_service_subscriptions_endpoint(
    service_item_id: uuid.UUID | None = None,
    direction: str | None = None,
    status_filter: str | None = None,
    due_within_days: int | None = None,
    search: str | None = None,
    current_user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    subs = list_subscriptions(
        db,
        service_item_id=service_item_id,
        direction=direction,
        status_filter=status_filter,
        due_within_days=due_within_days,
        search=search,
    )
    rows = [
        {
            "subscription_code": s.subscription_code,
            "direction": s.direction,
            "service_sku": s.service_sku,
            "service_name": s.service_name,
            "party_name": s.party_name,
            "reference": s.reference_label or "",
            "billing_period_months": s.billing_period_months,
            "periods_per_cycle": s.periods_per_cycle,
            "start_date": s.start_date.isoformat(),
            "last_renewed_date": s.last_renewed_date.isoformat() if s.last_renewed_date else "",
            "next_renewal_date": s.next_renewal_date.isoformat(),
            "days_until_renewal": s.days_until_renewal,
            "renewal_status": s.renewal_status,
            "status": s.status,
            "recurring_cost": str(s.recurring_cost),
            "recurring_price": str(s.recurring_price) if s.recurring_price is not None else "",
            "auto_renew": s.auto_renew,
            "renewal_count": s.renewal_count,
            "notes": s.notes or "",
        }
        for s in subs
    ]
    redact_costs(rows, current_user)  # recurring_cost -> empty cells
    csv_text = dict_rows_to_csv(rows, fieldnames=SUBSCRIPTION_EXPORT_COLUMNS)
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="recurring_service_schedules.csv"'},
    )


@router.get("", response_model=list[ServiceSubscriptionOut])
def list_service_subscriptions_endpoint(
    service_item_id: uuid.UUID | None = None,
    direction: str | None = None,
    status_filter: str | None = None,
    due_within_days: int | None = None,
    search: str | None = None,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ServiceSubscriptionOut]:
    return list_subscriptions(
        db,
        service_item_id=service_item_id,
        direction=direction,
        status_filter=status_filter,
        due_within_days=due_within_days,
        search=search,
    )


@router.post("", response_model=ServiceSubscriptionOut, status_code=status.HTTP_201_CREATED)
def create_service_subscription_endpoint(
    payload: ServiceSubscriptionCreateRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ServiceSubscriptionOut:
    assert_can_write_costs(payload, current_user)
    return create_subscription(db, payload, actor_id=current_user.id)


@router.post("/{sub_id}/renew", response_model=ServiceSubscriptionOut)
def renew_service_subscription_endpoint(
    sub_id: uuid.UUID,
    payload: ServiceSubscriptionRenewRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ServiceSubscriptionOut:
    assert_can_write_costs(payload, current_user)
    return renew_subscription(db, sub_id, payload, actor_id=current_user.id)


@router.patch("/{sub_id}", response_model=ServiceSubscriptionOut)
def update_service_subscription_endpoint(
    sub_id: uuid.UUID,
    payload: ServiceSubscriptionUpdateRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ServiceSubscriptionOut:
    assert_can_write_costs(payload, current_user)
    return update_subscription(db, sub_id, payload, actor_id=current_user.id)


@router.delete("/{sub_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_service_subscription_endpoint(
    sub_id: uuid.UUID,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_subscription(db, sub_id, actor_id=current_user.id)
