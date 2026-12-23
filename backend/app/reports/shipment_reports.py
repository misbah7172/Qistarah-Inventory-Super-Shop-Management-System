"""Shipment history, transit, vendor, serial, and return reports."""

import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.domain.enums import ShipmentStatus
from app.models.manufacturing import SerialUnit
from app.models.shipment import (
    Shipment,
    ShipmentItem,
    ShipmentReturn,
    ShipmentReturnItem,
    ShipmentSerial,
)

IN_TRANSIT_STATUSES = {
    ShipmentStatus.DISPATCHED.value,
    ShipmentStatus.IN_TRANSIT.value,
    ShipmentStatus.OUT_FOR_DELIVERY.value,
}


def report_shipment_history(
    db: Session, *, date_from: date | None = None, date_to: date | None = None
) -> list[dict[str, Any]]:
    stmt = (
        select(Shipment)
        .options(selectinload(Shipment.items).selectinload(ShipmentItem.item))
        .order_by(Shipment.created_at.desc())
    )
    if date_from is not None:
        stmt = stmt.where(Shipment.shipment_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Shipment.shipment_date <= date_to)

    shipments = db.scalars(stmt).all()
    return [
        {
            "shipment_code": sh.shipment_code,
            "status": sh.status,
            "recipient_name": sh.snap_recipient_name,
            "company_name": sh.snap_company_name or "",
            "destination": f"{sh.snap_city}, {sh.snap_country}",
            "courier": sh.courier_name or "",
            "tracking_number": sh.tracking_number or "",
            "total_units": str(sum((si.quantity for si in sh.items), Decimal("0"))),
            "shipment_date": sh.shipment_date.isoformat() if sh.shipment_date else "",
            "expected_delivery": (
                sh.expected_delivery_date.isoformat() if sh.expected_delivery_date else ""
            ),
            "actual_delivery": (
                sh.actual_delivery_date.isoformat() if sh.actual_delivery_date else ""
            ),
        }
        for sh in shipments
    ]


def report_items_in_transit(db: Session) -> list[dict[str, Any]]:
    shipments = db.scalars(
        select(Shipment)
        .options(selectinload(Shipment.items).selectinload(ShipmentItem.item))
        .where(Shipment.status.in_(IN_TRANSIT_STATUSES))
        .order_by(Shipment.created_at.desc())
    ).all()
    rows: list[dict[str, Any]] = []
    for sh in shipments:
        for si in sh.items:
            rows.append(
                {
                    "shipment_code": sh.shipment_code,
                    "status": sh.status,
                    "recipient": sh.snap_recipient_name,
                    "current_location": sh.current_location or "",
                    "courier": sh.courier_name or "",
                    "tracking_number": sh.tracking_number or "",
                    "item_sku": si.item.sku,
                    "item_name": si.item.name,
                    "item_type": si.item.item_type,
                    "quantity": str(si.quantity),
                }
            )
    return rows


def report_delivered_items(db: Session) -> list[dict[str, Any]]:
    shipments = db.scalars(
        select(Shipment)
        .options(selectinload(Shipment.items).selectinload(ShipmentItem.item))
        .where(Shipment.status == ShipmentStatus.DELIVERED.value)
        .order_by(Shipment.actual_delivery_date.desc())
    ).all()
    rows: list[dict[str, Any]] = []
    for sh in shipments:
        for si in sh.items:
            rows.append(
                {
                    "shipment_code": sh.shipment_code,
                    "recipient": sh.snap_recipient_name,
                    "destination": f"{sh.snap_city}, {sh.snap_country}",
                    "item_sku": si.item.sku,
                    "item_name": si.item.name,
                    "item_type": si.item.item_type,
                    "quantity": str(si.quantity),
                    "delivered_date": (
                        sh.actual_delivery_date.isoformat() if sh.actual_delivery_date else ""
                    ),
                }
            )
    return rows


def report_shipped_by_vendor(db: Session) -> list[dict[str, Any]]:
    shipments = db.scalars(
        select(Shipment)
        .options(selectinload(Shipment.items).selectinload(ShipmentItem.item))
        .where(
            Shipment.status.notin_(
                [ShipmentStatus.DRAFT.value, ShipmentStatus.CANCELLED.value]
            )
        )
    ).all()

    agg: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    meta: dict[tuple[str, str], tuple[str, str]] = {}
    for sh in shipments:
        rec_label = sh.snap_recipient_name
        for si in sh.items:
            key = (rec_label, si.item.sku)
            agg[key] += si.quantity
            meta[key] = (si.item.name, si.item.item_type)

    return [
        {
            "recipient": rec_label,
            "item_sku": sku,
            "item_name": meta[(rec_label, sku)][0],
            "item_type": meta[(rec_label, sku)][1],
            "total_shipped_qty": str(qty),
        }
        for (rec_label, sku), qty in sorted(agg.items())
    ]


def report_shipment_by_serial(
    db: Session, *, serial_number: str | None = None
) -> list[dict[str, Any]]:
    stmt = (
        select(ShipmentSerial, Shipment, SerialUnit)
        .join(Shipment, ShipmentSerial.shipment_id == Shipment.id)
        .join(SerialUnit, ShipmentSerial.serial_unit_id == SerialUnit.id)
        .options(selectinload(SerialUnit.item))
        .order_by(Shipment.created_at.desc())
    )
    if serial_number and serial_number.strip():
        stmt = stmt.where(SerialUnit.serial_number.ilike(f"%{serial_number.strip()}%"))

    return [
        {
            "serial_number": su.serial_number,
            "item_sku": su.item.sku,
            "item_name": su.item.name,
            "serial_status": su.status,
            "shipment_code": sh.shipment_code,
            "shipment_status": sh.status,
            "recipient": sh.snap_recipient_name,
            "destination": f"{sh.snap_city}, {sh.snap_country}",
            "tracking_number": sh.tracking_number or "",
        }
        for _ss, sh, su in db.execute(stmt).all()
    ]


def report_shipment_by_recipient(
    db: Session, *, recipient_id: uuid.UUID | None = None
) -> list[dict[str, Any]]:
    stmt = (
        select(Shipment)
        .options(selectinload(Shipment.items))
        .order_by(Shipment.snap_recipient_name.asc(), Shipment.created_at.desc())
    )
    if recipient_id is not None:
        stmt = stmt.where(Shipment.recipient_id == recipient_id)
    return [
        {
            "recipient": sh.snap_recipient_name,
            "company": sh.snap_company_name or "",
            "shipment_code": sh.shipment_code,
            "status": sh.status,
            "destination": f"{sh.snap_address_line}, {sh.snap_city}, {sh.snap_country}",
            "total_units": str(sum((si.quantity for si in sh.items), Decimal("0"))),
            "created_at": sh.created_at.isoformat(),
        }
        for sh in db.scalars(stmt).all()
    ]


def report_shipment_returns(db: Session) -> list[dict[str, Any]]:
    returns = db.scalars(
        select(ShipmentReturn)
        .options(
            selectinload(ShipmentReturn.shipment),
            selectinload(ShipmentReturn.items).selectinload(ShipmentReturnItem.item),
            selectinload(ShipmentReturn.items).selectinload(ShipmentReturnItem.serial_unit),
        )
        .order_by(ShipmentReturn.created_at.desc())
    ).all()
    rows: list[dict[str, Any]] = []
    for ret in returns:
        for ri in ret.items:
            rows.append(
                {
                    "return_code": ret.return_code,
                    "shipment_code": ret.shipment.shipment_code,
                    "recipient": ret.shipment.snap_recipient_name,
                    "item_sku": ri.item.sku,
                    "serial_number": ri.serial_unit.serial_number if ri.serial_unit else "",
                    "quantity": str(ri.quantity),
                    "condition": ri.condition,
                    "disposition_status": ri.disposition_status,
                    "reason": ret.reason,
                    "created_at": ret.created_at.isoformat(),
                }
            )
    return rows


def report_cogs_summary(
    db: Session, *, date_from: date | None = None, date_to: date | None = None
) -> list[dict[str, Any]]:
    """Shipped COGS, declared value/revenue, and gross margin report."""
    stmt = (
        select(Shipment)
        .options(selectinload(Shipment.items).selectinload(ShipmentItem.item))
        .where(
            Shipment.status.notin_(
                [ShipmentStatus.DRAFT.value, ShipmentStatus.CANCELLED.value]
            )
        )
        .order_by(Shipment.created_at.desc())
    )
    if date_from is not None:
        stmt = stmt.where(Shipment.shipment_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Shipment.shipment_date <= date_to)

    shipments = db.scalars(stmt).all()
    rows: list[dict[str, Any]] = []
    for sh in shipments:
        for si in sh.items:
            unit_cogs = si.unit_cost if si.unit_cost is not None else si.item.unit_cost
            total_cogs = (si.quantity * unit_cogs).quantize(Decimal("0.0001"))
            total_rev = (
                (si.quantity * si.unit_price).quantize(Decimal("0.0001"))
                if si.unit_price is not None
                else None
            )
            gross_margin = (
                (total_rev - total_cogs).quantize(Decimal("0.0001"))
                if total_rev is not None
                else None
            )
            rows.append(
                {
                    "shipment_code": sh.shipment_code,
                    "status": sh.status,
                    "recipient_name": sh.snap_recipient_name,
                    "shipment_date": sh.shipment_date.isoformat() if sh.shipment_date else "",
                    "item_sku": si.item.sku,
                    "item_name": si.item.name,
                    "quantity": str(si.quantity),
                    "unit_cogs": str(unit_cogs),
                    "total_cogs": str(total_cogs),
                    "unit_price": str(si.unit_price) if si.unit_price is not None else "",
                    "total_revenue": str(total_rev) if total_rev is not None else "",
                    "gross_margin": str(gross_margin) if gross_margin is not None else "",
                }
            )
    return rows
