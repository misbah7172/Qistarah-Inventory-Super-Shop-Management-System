"""System settings and audit log schemas."""

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SystemSettingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    company_name: str
    serial_prefix_custom_module: str
    serial_prefix_finished_device: str
    serial_prefix_factory_module: str
    shipment_prefix: str
    transfer_prefix: str = "QST-XFR"
    po_prefix: str
    bill_prefix: str = "QST-BILL"
    bill_payment_prefix: str = "QST-PAY"
    expense_prefix: str = "QST-EXP"
    purchase_return_prefix: str = "QST-PRET"
    quotation_prefix: str = "QST-QT"
    invoice_prefix: str = "QST-INV"
    customer_payment_prefix: str = "QST-RCPT"
    sales_return_prefix: str = "QST-SRET"
    default_label_size: str
    currency_code: str
    currency_symbol: str
    allowed_units: list[str]
    fiscal_year_start_month: int = 1
    idle_timeout_minutes: int = 30
    single_active_session: bool = False
    accounting_go_live_date: date | None = None
    default_inventory_account_id: uuid.UUID | None = None
    default_inventory_in_transit_account_id: uuid.UUID | None = None
    default_grni_account_id: uuid.UUID | None = None
    default_ap_account_id: uuid.UUID | None = None
    default_ar_account_id: uuid.UUID | None = None
    default_sales_account_id: uuid.UUID | None = None
    default_cogs_account_id: uuid.UUID | None = None
    default_opening_equity_account_id: uuid.UUID | None = None
    default_retained_earnings_account_id: uuid.UUID | None = None
    default_inventory_adj_account_id: uuid.UUID | None = None
    default_bank_account_id: uuid.UUID | None = None
    default_ppv_account_id: uuid.UUID | None = None
    default_unbilled_clearing_account_id: uuid.UUID | None = None
    default_sni_account_id: uuid.UUID | None = None
    default_sales_returns_account_id: uuid.UUID | None = None
    default_interbranch_clearing_account_id: uuid.UUID | None = None
    updated_at: datetime


class SystemSettingUpdateRequest(BaseModel):
    company_name: str | None = Field(default=None, min_length=1, max_length=128)
    serial_prefix_custom_module: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    serial_prefix_finished_device: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    serial_prefix_factory_module: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    shipment_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    transfer_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    po_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    bill_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    bill_payment_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    expense_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    purchase_return_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    quotation_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    invoice_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    customer_payment_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    sales_return_prefix: str | None = Field(
        default=None, min_length=2, max_length=24, pattern=r"^[A-Z0-9-]+$"
    )
    default_label_size: str | None = Field(default=None, min_length=2, max_length=32)
    currency_code: str | None = Field(
        default=None, min_length=2, max_length=8, pattern=r"^[A-Z0-9]+$"
    )
    currency_symbol: str | None = Field(default=None, min_length=1, max_length=8)
    allowed_units: list[str] | None = None
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    # Security settings: also need users:manage (settings_service).
    idle_timeout_minutes: int | None = Field(default=None, ge=5, le=1440)
    single_active_session: bool | None = None
    accounting_go_live_date: date | None = None
    default_inventory_account_id: uuid.UUID | None = None
    default_inventory_in_transit_account_id: uuid.UUID | None = None
    default_grni_account_id: uuid.UUID | None = None
    default_ap_account_id: uuid.UUID | None = None
    default_ar_account_id: uuid.UUID | None = None
    default_sales_account_id: uuid.UUID | None = None
    default_cogs_account_id: uuid.UUID | None = None
    default_opening_equity_account_id: uuid.UUID | None = None
    default_retained_earnings_account_id: uuid.UUID | None = None
    default_inventory_adj_account_id: uuid.UUID | None = None
    default_bank_account_id: uuid.UUID | None = None
    default_ppv_account_id: uuid.UUID | None = None
    default_unbilled_clearing_account_id: uuid.UUID | None = None
    default_sni_account_id: uuid.UUID | None = None
    default_sales_returns_account_id: uuid.UUID | None = None


class UnitAddRequest(BaseModel):
    unit: str = Field(min_length=1, max_length=24)


class AuditLogOut(BaseModel):
    id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_username: str | None
    action: str
    entity_type: str
    entity_id: str
    details: dict[str, Any]
    created_at: datetime
