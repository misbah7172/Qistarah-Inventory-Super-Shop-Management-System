"""Recipient and multi-address management service."""

import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.enums import RecipientType
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.pricing import WALK_IN_NAME
from app.models.accounting import JournalLine
from app.models.payables import Expense, PurchaseReturn, VendorBill, VendorPayment
from app.models.purchasing import PurchaseOrder
from app.models.sales import CustomerPayment, Quotation, SalesInvoice, SalesReturn
from app.models.shipment import Recipient, RecipientAddress, Shipment
from app.schemas.shipment import (
    RecipientAddressCreateRequest,
    RecipientAddressOut,
    RecipientAddressUpdateRequest,
    RecipientCreateRequest,
    RecipientOut,
    RecipientUpdateRequest,
)
from app.services.audit_service import record_audit
from app.services.price_list_service import assert_tier_for_customer
from app.services.settings_service import get_system_settings


def list_recipients(
    db: Session, *, search: str | None = None, include_archived: bool = False
) -> list[RecipientOut]:
    stmt = (
        select(Recipient)
        .options(selectinload(Recipient.addresses))
        .order_by(Recipient.name.asc())
    )
    if not include_archived:
        stmt = stmt.where(Recipient.is_archived.is_(False))
    if search and search.strip():
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            or_(
                Recipient.name.ilike(term),
                Recipient.company_name.ilike(term),
                Recipient.contact_person.ilike(term),
                Recipient.phone.ilike(term),
            )
        )
    recs = db.scalars(stmt).all()
    return [RecipientOut.model_validate(r) for r in recs]


def get_recipient(db: Session, recipient_id: uuid.UUID) -> RecipientOut:
    rec = db.scalar(
        select(Recipient)
        .options(selectinload(Recipient.addresses))
        .where(Recipient.id == recipient_id)
    )
    if rec is None:
        raise NotFoundError("Recipient not found")
    return RecipientOut.model_validate(rec)


def _check_price_tier(
    db: Session,
    tier_id: uuid.UUID | None,
    recipient_type: str,
    name: str,
    actor_role: PermissionHolder | None,
) -> None:
    """A price group decides what the customer pays, so head office sets it."""
    if not has_permission(actor_role, "prices:manage"):
        raise ForbiddenError("Changing a customer's price group requires prices:manage")
    if tier_id is None:
        return
    if recipient_type == RecipientType.CUSTOMER.value and name.strip() == WALK_IN_NAME:
        raise ValidationDomainError(f"'{WALK_IN_NAME}' always pays retail prices")
    assert_tier_for_customer(db, tier_id)


def create_recipient(
    db: Session,
    payload: RecipientCreateRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None = None,
) -> RecipientOut:
    if payload.price_tier_id is not None:
        _check_price_tier(
            db, payload.price_tier_id, payload.recipient_type.value, payload.name, actor_role
        )
    rec = Recipient(
        recipient_type=payload.recipient_type.value,
        name=payload.name.strip(),
        company_name=payload.company_name.strip() if payload.company_name else None,
        contact_person=payload.contact_person.strip() if payload.contact_person else None,
        phone=payload.phone.strip() if payload.phone else None,
        email=payload.email.strip() if payload.email else None,
        tax_number=payload.tax_number.strip() if payload.tax_number else None,
        payment_terms_days=payload.payment_terms_days,
        credit_limit=payload.credit_limit,
        default_currency=(
            (payload.default_currency or "").strip() or get_system_settings(db).currency_code
        ).upper(),
        price_tier_id=payload.price_tier_id,
        notes=payload.notes,
        is_archived=False,
    )
    db.add(rec)
    db.flush()

    if payload.initial_address is not None:
        addr = payload.initial_address
        db.add(
            RecipientAddress(
                recipient_id=rec.id,
                label=addr.label.strip(),
                address_line=addr.address_line.strip(),
                city=addr.city.strip(),
                district_state=addr.district_state.strip() if addr.district_state else None,
                postal_code=addr.postal_code.strip() if addr.postal_code else None,
                country=addr.country.strip(),
                is_default=True,
                is_archived=False,
            )
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="recipient.create",
        entity_type="recipient",
        entity_id=str(rec.id),
        details={"name": rec.name, "type": rec.recipient_type},
    )
    db.commit()
    return get_recipient(db, rec.id)


def update_recipient(
    db: Session,
    recipient_id: uuid.UUID,
    payload: RecipientUpdateRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None = None,
) -> RecipientOut:
    rec = db.scalar(
        select(Recipient)
        .where(Recipient.id == recipient_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if rec is None:
        raise NotFoundError("Recipient not found")

    old_tier_id = rec.price_tier_id
    if payload.recipient_type is not None:
        rec.recipient_type = payload.recipient_type.value
    if payload.name is not None:
        rec.name = payload.name.strip()
    if payload.company_name is not None:
        rec.company_name = payload.company_name.strip() or None
    if payload.contact_person is not None:
        rec.contact_person = payload.contact_person.strip() or None
    if payload.phone is not None:
        rec.phone = payload.phone.strip() or None
    if payload.email is not None:
        rec.email = payload.email.strip() or None
    if payload.tax_number is not None:
        rec.tax_number = payload.tax_number.strip() or None
    if payload.payment_terms_days is not None:
        rec.payment_terms_days = payload.payment_terms_days
    if "credit_limit" in payload.model_fields_set:
        rec.credit_limit = payload.credit_limit
    if payload.default_currency is not None:
        rec.default_currency = payload.default_currency.strip().upper() or rec.default_currency
    if payload.notes is not None:
        rec.notes = payload.notes
    if payload.is_archived is not None:
        rec.is_archived = payload.is_archived
    if "price_tier_id" in payload.model_fields_set and payload.price_tier_id != old_tier_id:
        _check_price_tier(db, payload.price_tier_id, rec.recipient_type, rec.name, actor_role)
        rec.price_tier_id = payload.price_tier_id
    elif rec.price_tier_id is not None and rec.name == WALK_IN_NAME:
        # Renamed to the walk-in customer.
        raise ValidationDomainError(f"'{WALK_IN_NAME}' always pays retail prices")

    record_audit(
        db,
        actor_id=actor_id,
        action="recipient.update",
        entity_type="recipient",
        entity_id=str(rec.id),
        details={
            "name": rec.name,
            "is_archived": rec.is_archived,
            **(
                {
                    "price_tier_id": {
                        "before": str(old_tier_id) if old_tier_id else None,
                        "after": str(rec.price_tier_id) if rec.price_tier_id else None,
                    }
                }
                if rec.price_tier_id != old_tier_id
                else {}
            ),
        },
    )
    db.commit()
    return get_recipient(db, rec.id)


def add_recipient_address(
    db: Session,
    recipient_id: uuid.UUID,
    payload: RecipientAddressCreateRequest,
    *,
    actor_id: uuid.UUID,
) -> RecipientAddressOut:
    rec = db.get(Recipient, recipient_id)
    if rec is None:
        raise NotFoundError("Recipient not found")

    existing_addrs = db.scalars(
        select(RecipientAddress).where(RecipientAddress.recipient_id == recipient_id)
    ).all()
    make_default = payload.is_default or len(existing_addrs) == 0
    if make_default:
        for ea in existing_addrs:
            ea.is_default = False

    addr = RecipientAddress(
        recipient_id=recipient_id,
        label=payload.label.strip(),
        address_line=payload.address_line.strip(),
        city=payload.city.strip(),
        district_state=payload.district_state.strip() if payload.district_state else None,
        postal_code=payload.postal_code.strip() if payload.postal_code else None,
        country=payload.country.strip(),
        is_default=make_default,
        is_archived=False,
    )
    db.add(addr)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="recipient_address.create",
        entity_type="recipient_address",
        entity_id=str(addr.id),
        details={"recipient_id": str(recipient_id), "label": addr.label},
    )
    db.commit()
    db.refresh(addr)
    return RecipientAddressOut.model_validate(addr)


def update_recipient_address(
    db: Session,
    recipient_id: uuid.UUID,
    address_id: uuid.UUID,
    payload: RecipientAddressUpdateRequest,
    *,
    actor_id: uuid.UUID,
) -> RecipientAddressOut:
    addr = db.scalar(
        select(RecipientAddress).where(
            RecipientAddress.id == address_id,
            RecipientAddress.recipient_id == recipient_id,
        )
    )
    if addr is None:
        raise NotFoundError("Recipient address not found")

    if payload.is_default is True:
        others = db.scalars(
            select(RecipientAddress).where(
                RecipientAddress.recipient_id == recipient_id,
                RecipientAddress.id != address_id,
            )
        ).all()
        for o in others:
            o.is_default = False
        addr.is_default = True
    elif payload.is_default is False:
        addr.is_default = False

    if payload.label is not None:
        addr.label = payload.label.strip()
    if payload.address_line is not None:
        addr.address_line = payload.address_line.strip()
    if payload.city is not None:
        addr.city = payload.city.strip()
    if payload.district_state is not None:
        addr.district_state = payload.district_state.strip() or None
    if payload.postal_code is not None:
        addr.postal_code = payload.postal_code.strip() or None
    if payload.country is not None:
        addr.country = payload.country.strip()
    if payload.is_archived is not None:
        addr.is_archived = payload.is_archived

    record_audit(
        db,
        actor_id=actor_id,
        action="recipient_address.update",
        entity_type="recipient_address",
        entity_id=str(addr.id),
        details={"recipient_id": str(recipient_id)},
    )
    db.commit()
    db.refresh(addr)
    return RecipientAddressOut.model_validate(addr)


def delete_recipient(
    db: Session, recipient_id: uuid.UUID, *, actor_id: uuid.UUID
) -> None:
    """Delete an unused recipient; reject if referenced by shipments or ERP transactions."""
    rec = db.get(Recipient, recipient_id)
    if rec is None:
        raise NotFoundError("Recipient not found")
    for ref_model, ref_col, label in (
        (Shipment, Shipment.recipient_id, "shipments"),
        (PurchaseOrder, PurchaseOrder.vendor_id, "purchase orders"),
        (VendorBill, VendorBill.vendor_id, "vendor bills"),
        (VendorPayment, VendorPayment.vendor_id, "vendor payments"),
        (Expense, Expense.vendor_id, "expenses"),
        (PurchaseReturn, PurchaseReturn.vendor_id, "purchase returns"),
        (Quotation, Quotation.customer_id, "quotations"),
        (SalesInvoice, SalesInvoice.customer_id, "sales invoices"),
        (CustomerPayment, CustomerPayment.customer_id, "customer payments"),
        (SalesReturn, SalesReturn.customer_id, "sales returns"),
        (JournalLine, JournalLine.recipient_id, "posted journal entries"),
    ):
        if db.scalar(select(ref_model.id).where(ref_col == recipient_id).limit(1)) is not None:
            raise ConflictError(
                f"Cannot delete recipient referenced by {label}; archive instead."
            )
    name = rec.name
    db.delete(rec)
    record_audit(
        db,
        actor_id=actor_id,
        action="recipient.delete",
        entity_type="recipient",
        entity_id=str(recipient_id),
        details={"name": name},
    )
    db.commit()


def delete_recipient_address(
    db: Session,
    recipient_id: uuid.UUID,
    address_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
) -> None:
    """Delete a saved address from a recipient."""
    addr = db.scalar(
        select(RecipientAddress).where(
            RecipientAddress.id == address_id,
            RecipientAddress.recipient_id == recipient_id,
        )
    )
    if addr is None:
        raise NotFoundError("Recipient address not found")
    label = addr.label
    db.delete(addr)
    record_audit(
        db,
        actor_id=actor_id,
        action="recipient_address.delete",
        entity_type="recipient_address",
        entity_id=str(address_id),
        details={"recipient_id": str(recipient_id), "label": label},
    )
    db.commit()
