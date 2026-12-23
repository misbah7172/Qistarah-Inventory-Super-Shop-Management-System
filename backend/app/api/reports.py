"""Reporting and CSV export API routes."""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.models.auth import User
from app.reports.inventory_reports import (
    dict_rows_to_csv,
    report_embedded_grouped,
    report_embedded_valuation,
    report_inventory_valuation,
    report_loose_stock,
    report_low_stock,
    report_manufacturing_history,
    report_serial_traceability,
    report_total_accounted,
    report_warehouse_valuation,
    report_where_used,
)
from app.reports.purchasing_reports import report_open_po_items, report_purchase_orders
from app.reports.shipment_reports import (
    report_cogs_summary,
    report_delivered_items,
    report_items_in_transit,
    report_shipment_by_recipient,
    report_shipment_by_serial,
    report_shipment_history,
    report_shipment_returns,
    report_shipped_by_vendor,
)
from app.services.subscription_service import report_recurring_services

router = APIRouter(prefix="/reports", tags=["reports"])


def _format_or_csv(rows: list[dict[str, Any]], *, filename: str, as_csv: bool) -> Any:
    if as_csv:
        csv_text = dict_rows_to_csv(rows)
        return Response(
            content=csv_text,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return rows


@router.get("/loose-stock")
def loose_stock_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_loose_stock(db), filename="loose_stock.csv", as_csv=(export == "csv")
    )


@router.get("/embedded-components")
def embedded_components_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_embedded_grouped(db),
        filename="embedded_components.csv",
        as_csv=(export == "csv"),
    )


@router.get("/total-accounted")
def total_accounted_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_total_accounted(db),
        filename="total_accounted.csv",
        as_csv=(export == "csv"),
    )


@router.get("/low-stock")
def low_stock_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_low_stock(db), filename="low_stock.csv", as_csv=(export == "csv")
    )


@router.get("/manufacturing-history")
def manufacturing_history_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_manufacturing_history(db),
        filename="manufacturing_history.csv",
        as_csv=(export == "csv"),
    )


@router.get("/where-used")
def where_used_endpoint(
    item_id: uuid.UUID | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_where_used(db, item_id=item_id),
        filename="where_used.csv",
        as_csv=(export == "csv"),
    )


@router.get("/serial-traceability")
def serial_traceability_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_serial_traceability(db),
        filename="serial_traceability.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/history")
def shipment_history_report_endpoint(
    date_from: date | None = None,
    date_to: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_shipment_history(db, date_from=date_from, date_to=date_to),
        filename="shipment_history.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/in-transit")
def shipment_in_transit_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_items_in_transit(db),
        filename="items_in_transit.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/delivered")
def shipment_delivered_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_delivered_items(db),
        filename="delivered_items.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/by-vendor")
def shipment_by_vendor_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_shipped_by_vendor(db),
        filename="shipped_by_vendor.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/by-serial")
def shipment_by_serial_endpoint(
    serial_number: str | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_shipment_by_serial(db, serial_number=serial_number),
        filename="shipments_by_serial.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/by-recipient")
def shipment_by_recipient_endpoint(
    recipient_id: uuid.UUID | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_shipment_by_recipient(db, recipient_id=recipient_id),
        filename="shipments_by_recipient.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/returns")
def shipment_returns_report_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_shipment_returns(db),
        filename="shipment_returns.csv",
        as_csv=(export == "csv"),
    )


@router.get("/valuation")
def inventory_valuation_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_inventory_valuation(db),
        filename="inventory_valuation.csv",
        as_csv=(export == "csv"),
    )


@router.get("/warehouse-valuation")
def warehouse_valuation_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_warehouse_valuation(db),
        filename="warehouse_valuation.csv",
        as_csv=(export == "csv"),
    )


@router.get("/embedded-valuation")
def embedded_valuation_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_embedded_valuation(db),
        filename="embedded_valuation.csv",
        as_csv=(export == "csv"),
    )


@router.get("/shipments/cogs")
def shipment_cogs_endpoint(
    date_from: date | None = None,
    date_to: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_cogs_summary(db, date_from=date_from, date_to=date_to),
        filename="shipment_cogs.csv",
        as_csv=(export == "csv"),
    )


@router.get("/purchase-orders")
def purchase_orders_report_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_purchase_orders(db),
        filename="purchase_orders.csv",
        as_csv=(export == "csv"),
    )


@router.get("/open-po-items")
def open_po_items_report_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_open_po_items(db),
        filename="open_purchase_orders.csv",
        as_csv=(export == "csv"),
    )


@router.get("/recurring-services")
def recurring_services_report_endpoint(
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_recurring_services(db),
        filename="recurring_services.csv",
        as_csv=(export == "csv"),
    )

