"""System settings and audit log schemas."""

import uuid
from datetime import date, datetime, time
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.domain.barcodes import MAX_SCALE_FORMATS, SCALE_DIVISORS, SCALE_PREFIXES
from app.domain.enums import NegativeStockPolicy


class ScaleBarcodeFormat(BaseModel):
    """How the weighing scale fills its 13 digits (see ``app.domain.barcodes.ScaleFormat``)."""

    model_config = ConfigDict(extra="forbid")

    prefix: StrictStr
    # The scale code has at most 6 digits, the value at least 4.
    item_digits: Annotated[StrictInt, Field(ge=4, le=6)]
    value_type: Literal["weight", "price"]
    value_digits: Annotated[StrictInt, Field(ge=4, le=6)]
    divisor: StrictInt
    verify_check_digit: StrictBool = True

    @field_validator("prefix")
    @classmethod
    def _known_prefix(cls, value: str) -> str:
        if value not in SCALE_PREFIXES:
            raise ValueError("Use prefix 02 or 20 to 28 (29 is for our own barcodes)")
        return value

    @field_validator("divisor")
    @classmethod
    def _known_divisor(cls, value: int) -> int:
        if value not in SCALE_DIVISORS:
            raise ValueError("Use 1, 10, 100, 1000 or 10000")
        return value

    @model_validator(mode="after")
    def _thirteen_digits(self) -> "ScaleBarcodeFormat":
        if self.item_digits + self.value_digits != 10:
            raise ValueError("Item digits and value digits must add up to 10")
        return self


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
    customer_refund_prefix: str = "QST-RFND"
    default_label_size: str
    currency_code: str
    currency_symbol: str
    allowed_units: list[str]
    # Empty: scale labels are not read.
    scale_barcode_formats: list[ScaleBarcodeFormat] = Field(default_factory=list)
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
    default_negative_stock_account_id: uuid.UUID | None = None
    default_samples_account_id: uuid.UUID | None = None
    default_payment_charge_account_id: uuid.UUID | None = None
    default_cash_over_short_account_id: uuid.UUID | None = None
    # Read-only here: PUT /settings/shop-day changes it (Super Admin).
    shop_day_ends_at: time = time(6)
    return_days: int | None = 7
    print_language: Literal["en", "bn", "both"] = "en"
    company_name_bn: str | None = None
    # Read-only here: PUT and DELETE /settings/logo change it.
    logo_id: uuid.UUID | None = None
    # Warn about batches that expire within this many days.
    near_expiry_days: int = 30
    # Read-only here: PUT /settings/negative-stock changes it.
    allow_negative_stock: bool = False
    updated_at: datetime


Reason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)
]


class NegativeStockSettingRequest(BaseModel):
    """May sales take stock below zero? Items can have their own policy."""

    model_config = ConfigDict(extra="forbid")

    allow: StrictBool
    reason: Reason


def _shop_day_end(value: time) -> time:
    if value.tzinfo is not None or value.second or value.microsecond:
        raise ValueError("Use whole minutes, like 06:00")
    if value > time(12):
        raise ValueError("Choose a time from 00:00 to 12:00")
    return value


class ShopDayRequest(BaseModel):
    """Sales before this time still count for the day before; 00:00 = until midnight."""

    model_config = ConfigDict(extra="forbid")

    shop_day_ends_at: Annotated[time, AfterValidator(_shop_day_end)]


class ReturnDaysRequest(BaseModel):
    """Days after the sale in which goods come back; null = no limit."""

    model_config = ConfigDict(extra="forbid")

    return_days: Annotated[int, Field(ge=0, le=3650, strict=True)] | None


class ItemNegativeStockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: NegativeStockPolicy
    reason: Reason


class SystemSettingUpdateRequest(BaseModel):
    company_name: str | None = Field(default=None, min_length=1, max_length=128)
    # null clears it.
    company_name_bn: str | None = Field(default=None, max_length=128)
    print_language: Literal["en", "bn", "both"] | None = None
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
    scale_barcode_formats: (
        Annotated[list[ScaleBarcodeFormat], Field(max_length=MAX_SCALE_FORMATS)] | None
    ) = None
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    near_expiry_days: int | None = Field(default=None, ge=0, le=365)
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
    default_negative_stock_account_id: uuid.UUID | None = None
    default_samples_account_id: uuid.UUID | None = None
    default_payment_charge_account_id: uuid.UUID | None = None
    default_cash_over_short_account_id: uuid.UUID | None = None

    @field_validator("scale_barcode_formats")
    @classmethod
    def _one_format_per_prefix(
        cls, value: list[ScaleBarcodeFormat] | None
    ) -> list[ScaleBarcodeFormat] | None:
        prefixes = [row.prefix for row in value or ()]
        double = next((p for p in prefixes if prefixes.count(p) > 1), None)
        if double is not None:
            raise ValueError(f"Prefix {double} is in the list twice")
        return value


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
