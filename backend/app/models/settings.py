"""System settings and administrative audit log models."""

import uuid
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Time,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


class SystemSetting(Base):
    """Singleton system configuration row."""

    __tablename__ = "system_settings"
    __table_args__ = (
        # Named ck_system_settings_idle_timeout_minutes by the metadata convention.
        CheckConstraint(
            "idle_timeout_minutes BETWEEN 5 AND 1440", name="idle_timeout_minutes"
        ),
        CheckConstraint("near_expiry_days BETWEEN 0 AND 365", name="near_expiry_days"),
        CheckConstraint(
            "shop_day_ends_at <= TIME '12:00' AND EXTRACT(SECOND FROM shop_day_ends_at) = 0",
            name="shop_day_ends_at",
        ),
        CheckConstraint("return_days BETWEEN 0 AND 3650", name="return_days"),
        CheckConstraint("print_language IN ('en', 'bn', 'both')", name="print_language"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    company_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="Qistarah Inventory"
    )
    serial_prefix_custom_module: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-CM"
    )
    serial_prefix_finished_device: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-FD"
    )
    serial_prefix_factory_module: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-FM"
    )
    shipment_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-SHP"
    )
    transfer_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-XFR", server_default="QST-XFR"
    )
    po_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-PO", server_default="QST-PO"
    )
    bill_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-BILL", server_default="QST-BILL"
    )
    bill_payment_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-PAY", server_default="QST-PAY"
    )
    expense_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-EXP", server_default="QST-EXP"
    )
    purchase_return_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-PRET", server_default="QST-PRET"
    )
    quotation_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-QT", server_default="QST-QT"
    )
    invoice_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-INV", server_default="QST-INV"
    )
    customer_payment_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-RCPT", server_default="QST-RCPT"
    )
    sales_return_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-SRET", server_default="QST-SRET"
    )
    customer_refund_prefix: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QST-RFND", server_default="QST-RFND"
    )
    default_label_size: Mapped[str] = mapped_column(
        String(32), nullable=False, default="50x30mm"
    )
    currency_code: Mapped[str] = mapped_column(
        String(8), nullable=False, default="BDT", server_default="BDT"
    )
    currency_symbol: Mapped[str] = mapped_column(
        String(8), nullable=False, default="৳", server_default="৳"
    )
    # [{"prefix": "20", "item_digits": 5, ...}]: app.domain.barcodes.ScaleFormat; [] = off.
    scale_barcode_formats: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    allowed_units: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: [
            "pcs",
            "m",
            "kg",
            "reel",
            "set",
            "service",
            "hr",
            "month",
            "year",
            "license",
        ],
    )
    fiscal_year_start_month: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    idle_timeout_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default="30"
    )
    single_active_session: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Changed only by ``stock_policy_service`` (``stock:negative_allow``).
    allow_negative_stock: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Batches that expire within this many days are listed as "expiring soon".
    near_expiry_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default="30"
    )
    # Sales before this time still count for the day before; 00:00 = the day ends at midnight.
    # Changed only by ``set_shop_day_end`` (Super Admin).
    shop_day_ends_at: Mapped[time] = mapped_column(
        Time, nullable=False, default=time(6), server_default="06:00:00"
    )
    # Goods come back until this many days after the sale; later only with ``sales:return_late``.
    # NULL = no limit.
    return_days: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=7, server_default="7"
    )
    # Receipts, invoices and return slips (``print_service``).
    print_language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="en", server_default="en"
    )
    company_name_bn: Mapped[str | None] = mapped_column(String(128), nullable=True)
    logo_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    accounting_go_live_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    default_inventory_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_inventory_in_transit_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_grni_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_ap_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_ar_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_sales_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_cogs_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_opening_equity_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_retained_earnings_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_inventory_adj_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_bank_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_ppv_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_unbilled_clearing_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_sni_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_sales_returns_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_interbranch_clearing_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_negative_stock_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_samples_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_payment_charge_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    default_cash_over_short_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )


class AuditLog(Base):
    """Immutable administrative and security action log."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_entity", "entity_type", "entity_id"),
        Index("ix_audit_logs_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
