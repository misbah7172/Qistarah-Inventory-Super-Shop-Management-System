"""Schemas for recurring 12-month / periodic service subscriptions and renewals."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class ServiceSubscriptionCreateRequest(BaseModel):
    service_item_id: uuid.UUID
    recipient_id: uuid.UUID | None = None
    party_name: str | None = Field(default=None, max_length=160)
    direction: Literal["customer", "vendor"] = "customer"
    reference_label: str | None = Field(default=None, max_length=160)
    billing_period_months: int | None = Field(default=None, ge=1, le=120)
    periods_per_cycle: int = Field(default=1, ge=1, le=60)
    start_date: date | None = None
    next_renewal_date: date | None = None
    recurring_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    recurring_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    auto_renew: bool = True
    notes: str | None = Field(default=None, max_length=1000)


class ServiceSubscriptionUpdateRequest(BaseModel):
    reference_label: str | None = Field(default=None, max_length=160)
    billing_period_months: int | None = Field(default=None, ge=1, le=120)
    recurring_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    recurring_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    auto_renew: bool | None = None
    status: Literal["active", "paused", "cancelled"] | None = None
    next_renewal_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)


class ServiceSubscriptionRenewRequest(BaseModel):
    periods: int = Field(default=1, ge=1, le=60)
    reset_from_today: bool = False
    recurring_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    recurring_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class ServiceSubscriptionOut(BaseModel):
    id: uuid.UUID
    subscription_code: str
    service_item_id: uuid.UUID
    service_sku: str
    service_name: str
    service_unit: str
    recipient_id: uuid.UUID | None
    party_name: str
    direction: str
    reference_label: str | None
    billing_period_months: int
    periods_per_cycle: int
    start_date: date
    last_renewed_date: date | None
    next_renewal_date: date
    days_until_renewal: int
    renewal_status: str
    recurring_cost: Decimal | None
    recurring_price: Decimal | None
    auto_renew: bool
    status: str
    renewal_count: int
    source_shipment_id: uuid.UUID | None
    source_po_id: uuid.UUID | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
