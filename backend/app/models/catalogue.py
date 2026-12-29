"""Catalogue models: categories, brands, storage locations, items, variants and item photos."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.engine.default import DefaultExecutionContext
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship
from sqlalchemy.sql.elements import ColumnElement

from app.core.database import Base
from app.domain.enums import ItemStatus, LocationType, NegativeStockPolicy
from app.domain.pricing import RETAIL_TIER_ID, business_today_sql
from app.models.price import ItemPrice


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class Category(Base):
    """Hierarchical or flat item category."""

    __tablename__ = "categories"
    __table_args__ = (CheckConstraint("parent_id <> id", name="not_own_parent"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(96), nullable=False, index=True)
    name_bn: Mapped[str | None] = mapped_column(String(96), nullable=True)
    slug: Mapped[str] = mapped_column(String(96), unique=True, nullable=False)
    # Two levels only (enforced in catalogue_service).
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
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

    items: Mapped[list["InventoryItem"]] = relationship(back_populates="category")
    parent: Mapped["Category | None"] = relationship(remote_side=[id])


class Location(Base):
    """Storage location such as warehouse, rack, shelf, or box."""

    __tablename__ = "locations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    location_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=LocationType.WAREHOUSE.value
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"), nullable=True
    )
    inventory_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    branch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("branches.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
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


class Brand(Base):
    """Product brand. ``name_key`` (``domain.text.match_key``) prevents near-duplicates."""

    __tablename__ = "brands"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    name_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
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


class ItemVariantGroup(Base):
    """Items that differ only in size / colour / material; every variant is a normal item."""

    __tablename__ = "item_variant_groups"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(attributes) = 'array'", name="attributes_is_array"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    name_bn: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # [{"key": "size", "values": ["20 cm", "24 cm"]}, ...]: a list keeps the order.
    attributes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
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


class ItemImage(Base):
    """Item photo. Rows are immutable, so several variants can share one."""

    __tablename__ = "item_images"
    __table_args__ = (CheckConstraint("size_bytes > 0", name="positive_size"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Paths relative to ATTACHMENTS_DIR, always with forward slashes.
    storage_path: Mapped[str] = mapped_column(String(500), unique=True, nullable=False)
    thumb_path: Mapped[str] = mapped_column(String(500), unique=True, nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )


class ItemUnit(Base):
    """Pack unit of an item: 1 ``unit_code`` = ``factor_to_base`` base units.

    The base unit itself (``InventoryItem.unit_of_measure``, factor 1) has no row here.
    """

    __tablename__ = "item_units"
    __table_args__ = (
        UniqueConstraint("item_id", "unit_code", name="uq_item_units_item_code"),
        # Target of the item_prices foreign key.
        UniqueConstraint("id", "item_id", name="uq_item_units_id_item"),
        CheckConstraint("factor_to_base > 0 AND factor_to_base <> 1", name="factor"),
        CheckConstraint("unit_code = lower(unit_code) AND unit_code <> ''", name="unit_code"),
        CheckConstraint(
            "is_active OR NOT (is_purchase_default OR is_sale_default)", name="default_is_active"
        ),
        Index(
            "uq_item_units_purchase_default",
            "item_id",
            unique=True,
            postgresql_where=text("is_purchase_default"),
        ),
        Index(
            "uq_item_units_sale_default",
            "item_id",
            unique=True,
            postgresql_where=text("is_sale_default"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False
    )
    unit_code: Mapped[str] = mapped_column(String(24), nullable=False)
    factor_to_base: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    # Neither flag set on any unit = the base unit is the default.
    is_purchase_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_sale_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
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


def _whole_units_default(context: DefaultExecutionContext) -> bool:
    """New items counted in pieces only take whole quantities unless told otherwise."""
    unit = context.get_current_parameters()["unit_of_measure"]  # type: ignore[no-untyped-call]
    return str(unit).lower() == "pcs"


class InventoryItem(Base):
    """Unified catalogue definition for physical products, modules, machines, and services."""

    __tablename__ = "inventory_items"
    __table_args__ = (
        CheckConstraint("min_stock_threshold >= 0", name="non_negative_min_threshold"),
        CheckConstraint("unit_cost >= 0", name="non_negative_unit_cost"),
        CheckConstraint(
            "billing_period_months IS NULL OR billing_period_months > 0",
            name="positive_billing_period_months",
        ),
        Index("ix_inventory_items_type_archived", "item_type", "is_archived"),
        Index("ix_inventory_items_part_number", "part_number"),
        Index("ix_inventory_items_sku_lower", text("lower(sku)")),
        CheckConstraint("scale_code BETWEEN 1 AND 999999", name="scale_code_range"),
        CheckConstraint("vat_rate >= 0 AND vat_rate <= 100", name="vat_rate_range"),
        CheckConstraint("status IN ('active', 'discontinued', 'archived')", name="status_values"),
        CheckConstraint(
            "negative_stock_policy IN ('inherit', 'allow', 'block')",
            name="negative_stock_policy_values",
        ),
        CheckConstraint(
            "NOT (track_batch OR track_expiry) OR (item_type = 'goods' AND NOT is_serialized)",
            name="batch_tracking_goods_only",
        ),
        CheckConstraint(
            "(variant_group_id IS NULL) = (variant_attributes IS NULL)",
            name="variant_group_and_attributes",
        ),
        # One item per option combination (jsonb equality ignores key order).
        Index(
            "uq_inventory_items_variant_combination",
            "variant_group_id",
            "variant_attributes",
            unique=True,
            postgresql_where=text("variant_group_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    sku: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    name_bn: Mapped[str | None] = mapped_column(String(160), nullable=True)
    item_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    inventory_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    sales_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    cogs_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    expense_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    supplier: Mapped[str | None] = mapped_column(String(128), nullable=True)
    part_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    unit_of_measure: Mapped[str] = mapped_column(String(24), nullable=False, default="pcs")
    whole_units_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=_whole_units_default, server_default="true"
    )
    min_stock_threshold: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    # Number of the item in the weighing scale (labels like 20 12345 01250 9); no barcode.
    scale_code: Mapped[int | None] = mapped_column(Integer, unique=True, nullable=True)
    # Head office only: branch prices of this item are ignored and cannot be set.
    price_locked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Read it as ``selling_price``.
    _retail_price: Mapped[Decimal | None] = column_property(
        select(ItemPrice.price)
        .where(
            ItemPrice.item_id == id,
            ItemPrice.tier_id == RETAIL_TIER_ID,
            ItemPrice.item_unit_id.is_(None),
            ItemPrice.branch_id.is_(None),
            ItemPrice.effective_from <= business_today_sql(),
        )
        .order_by(ItemPrice.effective_from.desc())
        .limit(1)
        .correlate_except(ItemPrice)
        .scalar_subquery()
    )
    # Stored and shown only: no sales, purchasing or posting code reads these two yet.
    hs_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    vat_rate: Mapped[Decimal] = mapped_column(
        Numeric(7, 4), nullable=False, default=Decimal("0"), server_default="0"
    )
    is_serialized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Batch number / expiry date asked for on every receipt. Changed only by
    # ``batch_tracking_service`` (and set when the item is created).
    track_batch: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    track_expiry: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_recurring: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    billing_period_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ItemStatus.ACTIVE.value, server_default="active"
    )
    # Changed only by ``stock_policy_service``; read through ``inventory_service.negative_allowed``.
    negative_stock_policy: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=NegativeStockPolicy.INHERIT.value,
        server_default="inherit",
    )
    # Generated by PostgreSQL from ``status``: never assign it.
    is_archived: Mapped[bool] = mapped_column(
        Boolean, Computed("status = 'archived'", persisted=True), nullable=False
    )
    image_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("item_images.id", ondelete="RESTRICT"), nullable=True
    )
    variant_group_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("item_variant_groups.id", ondelete="RESTRICT"), nullable=True
    )
    variant_attributes: Mapped[dict[str, str] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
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

    category: Mapped[Category | None] = relationship(back_populates="items")
    # Lazy on purpose: an eager outer join would break SELECT ... FOR UPDATE.
    brand_ref: Mapped[Brand | None] = relationship()
    units: Mapped[list[ItemUnit]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by=ItemUnit.unit_code
    )

    @property
    def tracks_batches(self) -> bool:
        """Every quantity of the item belongs to a batch (by number, expiry date or both)."""
        return self.track_batch or self.track_expiry

    @hybrid_property
    def selling_price(self) -> Decimal | None:
        """Today's head-office retail price of the base unit, from the price list (read-only:
        assigning it or passing it to the constructor raises AttributeError). Write prices
        with ``pricing_service``."""
        return self._retail_price

    @selling_price.inplace.expression
    @classmethod
    def _selling_price_expression(cls) -> ColumnElement[Decimal | None]:
        return cls._retail_price.expression

    @property
    def brand(self) -> str | None:
        """Brand name (read-only); set ``brand_id`` to change it."""
        return self.brand_ref.name if self.brand_ref is not None else None
