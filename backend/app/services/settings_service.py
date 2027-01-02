"""System settings and audit log service."""

import uuid
from collections.abc import Iterable
from datetime import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.enums import AccountType
from app.domain.permissions import SUPER_ADMIN, has_permission
from app.models.accounting import Account
from app.models.auth import User
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem, ItemUnit
from app.models.settings import AuditLog, SystemSetting
from app.schemas.settings import AuditLogOut, ScaleBarcodeFormat, SystemSettingUpdateRequest
from app.services.audit_service import record_audit
from app.services.cash_guard import refuse_drawer
from app.services.cost_redaction import redact_audit_details

SECURITY_SETTING_FIELDS = ("idle_timeout_minutes", "single_active_session")


def get_system_settings(db: Session) -> SystemSetting:
    """Return singleton settings row (creating default if missing)."""
    settings = db.get(SystemSetting, 1)
    if settings is None:
        settings = SystemSetting(id=1)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


def _set_scale_formats(
    db: Session, formats: list[ScaleBarcodeFormat]
) -> dict[str, object] | None:
    """Replace the scale formats; returns the change for the audit log. The row lock keeps new
    barcodes (which hold it shared) out of a prefix while it is being checked."""
    settings = db.scalar(
        select(SystemSetting)
        .where(SystemSetting.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert settings is not None
    old = settings.scale_barcode_formats
    new = [row.model_dump(mode="json") for row in formats]
    if new == old:
        return None
    known = {row["prefix"] for row in old}
    for prefix in (row.prefix for row in formats if row.prefix not in known):
        used = db.execute(
            select(Barcode.barcode_value, InventoryItem.sku)
            .join(InventoryItem, InventoryItem.id == Barcode.item_id)
            .where(
                Barcode.is_active, Barcode.scan_key.regexp_match(f"^{prefix}[0-9]{{11}}$")
            )
            .order_by(Barcode.scan_key)
            .limit(3)
        ).all()
        if used:
            examples = ", ".join(f"{row.barcode_value} ({row.sku})" for row in used)
            raise ConflictError(
                f"Prefix {prefix} is already used by item barcodes: {examples}. "
                "Use another prefix in the scale, or remove these barcodes"
            )
    settings.scale_barcode_formats = new
    return {"from": old, "to": new}


LATER_ACCOUNT_TYPES = {
    "default_negative_stock_account_id": (AccountType.COGS.value, AccountType.EXPENSE.value),
    "default_samples_account_id": (AccountType.EXPENSE.value,),
    "default_payment_charge_account_id": (AccountType.EXPENSE.value,),
    "default_cash_over_short_account_id": (AccountType.EXPENSE.value,),
}


def _check_account(db: Session, account_id: uuid.UUID, types: tuple[str, ...]) -> None:
    account = db.get(Account, account_id)
    if account is None:
        raise NotFoundError("Account not found")
    if not account.is_active:
        raise ConflictError(f"Account '{account.code} - {account.name}' is inactive")
    if account.account_type not in types:
        raise ValidationDomainError(
            f"Account '{account.code} - {account.name}' must be of type {' or '.join(types)}"
        )


def update_system_settings(
    db: Session, payload: SystemSettingUpdateRequest, *, actor: User
) -> SystemSetting:
    """Update system settings and log the change.

    The security settings (idle timeout, single active session) also need ``users:manage``.
    """
    security = {
        field: getattr(payload, field)
        for field in SECURITY_SETTING_FIELDS
        if getattr(payload, field) is not None
    }
    if security and not has_permission(actor, "users:manage"):
        raise ForbiddenError("Permission 'users:manage' required to change security settings")

    settings = get_system_settings(db)
    changes: dict[str, object] = {}

    # First: it reads the settings row again.
    if payload.scale_barcode_formats is not None:
        scale_change = _set_scale_formats(db, payload.scale_barcode_formats)
        if scale_change is not None:
            changes["scale_barcode_formats"] = scale_change

    for field, new_value in security.items():
        old_value = getattr(settings, field)
        if new_value != old_value:
            setattr(settings, field, new_value)
            changes[field] = {"from": old_value, "to": new_value}

    if payload.company_name is not None:
        settings.company_name = payload.company_name.strip()
        changes["company_name"] = settings.company_name
    if "company_name_bn" in payload.model_fields_set:
        settings.company_name_bn = (payload.company_name_bn or "").strip() or None
        changes["company_name_bn"] = settings.company_name_bn
    if payload.print_language is not None:
        settings.print_language = payload.print_language
        changes["print_language"] = settings.print_language
    if payload.serial_prefix_custom_module is not None:
        settings.serial_prefix_custom_module = payload.serial_prefix_custom_module
        changes["serial_prefix_custom_module"] = settings.serial_prefix_custom_module
    if payload.serial_prefix_finished_device is not None:
        settings.serial_prefix_finished_device = payload.serial_prefix_finished_device
        changes["serial_prefix_finished_device"] = settings.serial_prefix_finished_device
    if payload.serial_prefix_factory_module is not None:
        settings.serial_prefix_factory_module = payload.serial_prefix_factory_module
        changes["serial_prefix_factory_module"] = settings.serial_prefix_factory_module
    if payload.shipment_prefix is not None:
        settings.shipment_prefix = payload.shipment_prefix
        changes["shipment_prefix"] = settings.shipment_prefix
    if payload.transfer_prefix is not None:
        settings.transfer_prefix = payload.transfer_prefix
        changes["transfer_prefix"] = settings.transfer_prefix
    if payload.po_prefix is not None:
        settings.po_prefix = payload.po_prefix
        changes["po_prefix"] = settings.po_prefix
    if payload.bill_prefix is not None:
        settings.bill_prefix = payload.bill_prefix
        changes["bill_prefix"] = settings.bill_prefix
    if payload.bill_payment_prefix is not None:
        settings.bill_payment_prefix = payload.bill_payment_prefix
        changes["bill_payment_prefix"] = settings.bill_payment_prefix
    if payload.expense_prefix is not None:
        settings.expense_prefix = payload.expense_prefix
        changes["expense_prefix"] = settings.expense_prefix
    if payload.purchase_return_prefix is not None:
        settings.purchase_return_prefix = payload.purchase_return_prefix
        changes["purchase_return_prefix"] = settings.purchase_return_prefix
    if payload.quotation_prefix is not None:
        settings.quotation_prefix = payload.quotation_prefix
        changes["quotation_prefix"] = settings.quotation_prefix
    if payload.invoice_prefix is not None:
        settings.invoice_prefix = payload.invoice_prefix
        changes["invoice_prefix"] = settings.invoice_prefix
    if payload.customer_payment_prefix is not None:
        settings.customer_payment_prefix = payload.customer_payment_prefix
        changes["customer_payment_prefix"] = settings.customer_payment_prefix
    if payload.sales_return_prefix is not None:
        settings.sales_return_prefix = payload.sales_return_prefix
        changes["sales_return_prefix"] = settings.sales_return_prefix
    if payload.default_label_size is not None:
        settings.default_label_size = payload.default_label_size
        changes["default_label_size"] = settings.default_label_size
    if payload.currency_code is not None:
        settings.currency_code = payload.currency_code.strip().upper()
        changes["currency_code"] = settings.currency_code
    if payload.currency_symbol is not None:
        settings.currency_symbol = payload.currency_symbol.strip() or "৳"
        changes["currency_symbol"] = settings.currency_symbol
    if payload.allowed_units is not None:
        settings.allowed_units = [u.strip().lower() for u in payload.allowed_units if u.strip()]
        changes["allowed_units"] = settings.allowed_units
    if payload.fiscal_year_start_month is not None:
        settings.fiscal_year_start_month = payload.fiscal_year_start_month
        changes["fiscal_year_start_month"] = settings.fiscal_year_start_month
    if payload.near_expiry_days is not None:
        settings.near_expiry_days = payload.near_expiry_days
        changes["near_expiry_days"] = settings.near_expiry_days
    if "accounting_go_live_date" in payload.model_fields_set:
        settings.accounting_go_live_date = payload.accounting_go_live_date
        changes["accounting_go_live_date"] = (
            payload.accounting_go_live_date.isoformat()
            if payload.accounting_go_live_date
            else None
        )
    for acc_field in (
        "default_inventory_account_id",
        "default_inventory_in_transit_account_id",
        "default_grni_account_id",
        "default_ap_account_id",
        "default_ar_account_id",
        "default_sales_account_id",
        "default_cogs_account_id",
        "default_opening_equity_account_id",
        "default_retained_earnings_account_id",
        "default_inventory_adj_account_id",
        "default_bank_account_id",
        "default_ppv_account_id",
        "default_unbilled_clearing_account_id",
        "default_sni_account_id",
        "default_sales_returns_account_id",
        "default_negative_stock_account_id",
        "default_samples_account_id",
        "default_payment_charge_account_id",
        "default_cash_over_short_account_id",
    ):
        if acc_field in payload.model_fields_set:
            val = getattr(payload, acc_field)
            if val is not None and acc_field in LATER_ACCOUNT_TYPES:
                _check_account(db, val, LATER_ACCOUNT_TYPES[acc_field])
            if val is not None and acc_field == "default_bank_account_id":
                refuse_drawer(db, val, "the default bank account")
            setattr(settings, acc_field, val)
            changes[acc_field] = str(val) if val else None

    record_audit(
        db,
        actor_id=actor.id,
        action="settings.update",
        entity_type="system_settings",
        entity_id="1",
        details=changes,
    )
    db.commit()
    db.refresh(settings)
    return settings


def set_shop_day_end(db: Session, ends_at: time, *, actor: User) -> SystemSetting:
    """When the shop day ends. Only the Super Admin role may change it (owner decision), so a
    permission that could be given to other roles is not enough. Saved entries keep their dates;
    open cash drawers follow the new time at once."""
    if actor.role.code != SUPER_ADMIN or not actor.role.is_active:
        raise ForbiddenError("Only the Super Admin can change when the shop day ends")
    get_system_settings(db)  # creates the row when it is missing
    settings = db.scalars(
        select(SystemSetting)
        .where(SystemSetting.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    old = settings.shop_day_ends_at
    if old != ends_at:
        settings.shop_day_ends_at = ends_at
        record_audit(
            db,
            actor_id=actor.id,
            action="settings.shop_day",
            entity_type="system_settings",
            entity_id="1",
            details={"from": old.strftime("%H:%M"), "to": ends_at.strftime("%H:%M")},
        )
    db.commit()
    return settings


def set_return_days(db: Session, days: int | None, *, actor_id: uuid.UUID) -> SystemSetting:
    """Until how many days after the sale goods may come back (None = no limit)."""
    get_system_settings(db)  # creates the row when it is missing
    settings = db.scalars(
        select(SystemSetting)
        .where(SystemSetting.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    old = settings.return_days
    if old != days:
        settings.return_days = days
        record_audit(
            db,
            actor_id=actor_id,
            action="settings.return_days",
            entity_type="system_settings",
            entity_id="1",
            details={"from": old, "to": days},
        )
    db.commit()
    return settings


def allowed_units_of(settings: SystemSetting) -> list[str]:
    return [u.strip().lower() for u in (settings.allowed_units or []) if u.strip()]


def append_allowed_units(db: Session, units: Iterable[str], *, actor_id: uuid.UUID) -> None:
    """Add clean unit names that are not in the list yet, under the lock of the settings row.
    The caller commits."""
    settings = db.scalar(
        select(SystemSetting)
        .where(SystemSetting.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert settings is not None
    known = dict.fromkeys(allowed_units_of(settings))
    added = [unit for unit in dict.fromkeys(units) if unit not in known]
    if added:
        settings.allowed_units = [*known, *added]
    for unit in added:
        record_audit(
            db,
            actor_id=actor_id,
            action="settings.add_unit",
            entity_type="system_settings",
            entity_id="1",
            details={"unit": unit},
        )
    db.flush()


def add_allowed_unit(
    db: Session, *, unit: str, actor_id: uuid.UUID
) -> SystemSetting:
    """Append a normalized unit of measure to SystemSetting.allowed_units."""
    clean = unit.strip().lower()
    if not clean or len(clean) > 24 or any(ord(ch) < 32 for ch in clean):
        raise ValidationDomainError("Unit of measure must be 1-24 valid characters")

    settings = get_system_settings(db)
    if clean not in allowed_units_of(settings):
        append_allowed_units(db, [clean], actor_id=actor_id)
        db.commit()
        db.refresh(settings)
    return settings


def remove_allowed_unit(
    db: Session, *, unit: str, actor_id: uuid.UUID
) -> SystemSetting:
    """Remove an unused unit of measure from SystemSetting.allowed_units."""
    clean = unit.strip().lower()
    if clean == "pcs":
        raise ValidationDomainError("Core whole-unit 'pcs' cannot be removed")

    in_use_sku = db.scalar(
        select(InventoryItem.sku)
        .where(func.lower(InventoryItem.unit_of_measure) == clean)
        .limit(1)
    )
    if in_use_sku is not None:
        raise ConflictError(
            f"Unit '{clean}' is currently used by item '{in_use_sku}' and cannot be removed"
        )

    pack_sku = db.scalar(
        select(InventoryItem.sku)
        .join(ItemUnit, ItemUnit.item_id == InventoryItem.id)
        .where(ItemUnit.unit_code == clean)
        .limit(1)
    )
    if pack_sku is not None:
        raise ConflictError(
            f"Unit '{clean}' is a pack unit of item '{pack_sku}' and cannot be removed"
        )

    settings = get_system_settings(db)
    existing = [u.strip().lower() for u in (settings.allowed_units or []) if u.strip()]
    settings.allowed_units = [u for u in existing if u != clean]
    record_audit(
        db,
        actor_id=actor_id,
        action="settings.remove_unit",
        entity_type="system_settings",
        entity_id="1",
        details={"unit": clean},
    )
    db.commit()
    db.refresh(settings)
    return settings


def list_audit_logs(db: Session, *, user: User, limit: int = 100) -> list[AuditLogOut]:
    rows = db.execute(
        select(AuditLog, User.username)
        .outerjoin(User, AuditLog.actor_id == User.id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
    ).all()
    return [
        AuditLogOut(
            id=log.id,
            actor_id=log.actor_id,
            actor_username=username,
            action=log.action,
            entity_type=log.entity_type,
            entity_id=log.entity_id,
            details=redact_audit_details(log.details, log.entity_type, user),
            created_at=log.created_at,
        )
        for log, username in rows
    ]
