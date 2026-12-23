"""Recurring service subscription and renewal schedule model."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.catalogue import InventoryItem
from app.models.shipment import Recipient


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class ServiceSubscription(Base):
    """Recurring 12-month or custom-period service agreement and renewal tracker."""

    __tablename__ = "service_subscriptions"
    __table_args__ = (
        CheckConstraint("billing_period_months > 0", name="positive_sub_period_months"),
        CheckConstraint("periods_per_cycle > 0", name="positive_sub_periods_per_cycle"),
        CheckConstraint("recurring_cost >= 0", name="non_negative_sub_cost"),
        Index("ix_service_subscriptions_renewal", "next_renewal_date"),
        Index("ix_service_subscriptions_status", "status"),
        Index("ix_service_subscriptions_service", "service_item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    subscription_code: Mapped[str] = mapped_column(
        String(48), unique=True, nullable=False, index=True
    )
    service_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("inventory_items.id", ondelete="CASCADE"),
        nullable=False,
    )
    recipient_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("recipients.id", ondelete="SET NULL"), nullable=True
    )
    party_name: Mapped[str] = mapped_column(String(160), nullable=False)
    direction: Mapped[str] = mapped_column(String(24), nullable=False, default="customer")
    reference_label: Mapped[str | None] = mapped_column(String(160), nullable=True)

    billing_period_months: Mapped[int] = mapped_column(
        Integer, nullable=False, default=12, server_default="12"
    )
    periods_per_cycle: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    last_renewed_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_renewal_date: Mapped[date] = mapped_column(Date, nullable=False)

    recurring_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    recurring_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    auto_renew: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="active", server_default="active"
    )
    renewal_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    source_shipment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("shipments.id", ondelete="SET NULL"), nullable=True
    )
    source_po_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("purchase_orders.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )

    service_item: Mapped[InventoryItem] = relationship()
    recipient: Mapped[Recipient | None] = relationship()
