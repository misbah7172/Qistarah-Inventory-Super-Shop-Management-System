"""Offers of the shop (phase 46): the counter applies them by itself."""

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Promotion(Base):
    """One offer. Bills keep their own copy of the rule, so changing it touches no old bill."""

    __tablename__ = "promotions"
    __table_args__ = (
        CheckConstraint(
            "applies_to IN ('all', 'products', 'categories')", name="applies_to_values"
        ),
        CheckConstraint(
            "(applies_to = 'products') = (cardinality(item_ids) > 0) AND "
            "(applies_to = 'categories') = (cardinality(category_ids) > 0)",
            name="has_its_goods",
        ),
        CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="dates_in_order"),
        CheckConstraint(
            "branch_ids IS NULL OR cardinality(branch_ids) > 0", name="has_branches"
        ),
        CheckConstraint(
            "(below_minimum_confirmed_by IS NULL) = (below_minimum_confirmed_at IS NULL)",
            name="confirmed_by_somebody",
        ),
        Index("ix_promotions_running", "starts_on", postgresql_where=text("is_active")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    name_bn: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # ``OfferRule`` of domain/offers.py.
    rule: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    applies_to: Mapped[str] = mapped_column(String(16), nullable=False)
    item_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, default=list, server_default="{}"
    )
    # A category includes its sub-categories.
    category_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, default=list, server_default="{}"
    )
    branch_ids: Mapped[list[uuid.UUID] | None] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=True  # NULL = every branch
    )
    # Shop days, both included; no end = until somebody stops it.
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    allow_extra_discount: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Also for customers with a price group of their own (wholesale, dealer ...).
    for_price_groups: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Who allowed it to go below the minimum price. Without, it skips such goods.
    below_minimum_confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    below_minimum_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
