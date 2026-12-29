"""Reporting and CSV export API routes.

Branch scope (Phase 1 part 2d): every report takes the request scope and answers with the
``X-Branch-Scope`` header (branch codes or ``all``) so the UI can label it.
- Stock reports (loose / low stock, valuation, warehouse valuation) cover the stock of the
  scope's branches (location branch); purchase-order reports the scope's POs; serial
  traceability the serials located in the scope's branches.
- Hidden-module reports (manufacturing, BOM / embedded components, shipments) are head-office
  reports: they return rows only while the head office is in scope (empty otherwise).
- Recurring services (service subscriptions) are shared master data and are not filtered.
"""

import uuid
from collections.abc import Callable
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.domain.enums import BatchStatus
from app.models.auth import User
from app.reports.inventory_reports import (
    dict_rows_to_csv,
    report_embedded_grouped,
    report_embedded_valuation,
    report_inventory_valuation,
    report_loose_stock,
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
from app.reports.stock_rules_reports import (
    report_adjustments_by_reason,
    report_batch_expiry,
    report_cost_settlements,
    report_low_stock,
    report_negative_stock,
)
from app.services.branch_guard import BRANCH_SCOPE_HEADER, scope_header_value
from app.services.branch_service import default_branch_id
from app.services.cost_redaction import redact_costs
from app.services.subscription_service import report_recurring_services

router = APIRouter(prefix="/reports", tags=["reports"])


def _format_or_csv(
    rows: list[dict[str, Any]],
    *,
    filename: str,
    as_csv: bool,
    db: Session,
    scope: BranchScope,
    response: Response,
    user: User,
) -> Any:
    # Cost columns (unit cost, stock value, COGS, margin, PO cost) are blank without costs:read.
    rows = redact_costs(rows, user)
    scope_value = scope_header_value(db, scope)
    if as_csv:
        csv_text = dict_rows_to_csv(rows)
        return Response(
            content=csv_text,
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                BRANCH_SCOPE_HEADER: scope_value,
            },
        )
    response.headers[BRANCH_SCOPE_HEADER] = scope_value
    return rows


def _head_office_rows(
    db: Session, scope: BranchScope, build: Callable[[], list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Hidden modules live on the head office: rows only while it is in scope."""
    return build() if scope.is_visible(default_branch_id(db)) else []


@router.get("/loose-stock")
def loose_stock_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_loose_stock(db, scope=scope),
        filename="loose_stock.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/embedded-components")
def embedded_components_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_embedded_grouped(db)),
        filename="embedded_components.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/total-accounted")
def total_accounted_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_total_accounted(db)),
        filename="total_accounted.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/low-stock")
def low_stock_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_low_stock(db, scope=scope),
        filename="low_stock.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/batch-expiry")
def batch_expiry_endpoint(
    response: Response,
    status: list[BatchStatus] = Query(default=[], max_length=4),  # noqa: B008
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_batch_expiry(db, scope=scope, statuses=status),
        filename="batch_expiry.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/manufacturing-history")
def manufacturing_history_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_manufacturing_history(db)),
        filename="manufacturing_history.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/where-used")
def where_used_endpoint(
    response: Response,
    item_id: uuid.UUID | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_where_used(db, item_id=item_id)),
        filename="where_used.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/serial-traceability")
def serial_traceability_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_serial_traceability(db, scope=scope),
        filename="serial_traceability.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/history")
def shipment_history_report_endpoint(
    response: Response,
    date_from: date | None = None,
    date_to: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(
            db,
            scope,
            lambda: report_shipment_history(db, date_from=date_from, date_to=date_to),
        ),
        filename="shipment_history.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/in-transit")
def shipment_in_transit_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_items_in_transit(db)),
        filename="items_in_transit.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/delivered")
def shipment_delivered_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_delivered_items(db)),
        filename="delivered_items.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/by-vendor")
def shipment_by_vendor_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_shipped_by_vendor(db)),
        filename="shipped_by_vendor.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/by-serial")
def shipment_by_serial_endpoint(
    response: Response,
    serial_number: str | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(
            db, scope, lambda: report_shipment_by_serial(db, serial_number=serial_number)
        ),
        filename="shipments_by_serial.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/by-recipient")
def shipment_by_recipient_endpoint(
    response: Response,
    recipient_id: uuid.UUID | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(
            db, scope, lambda: report_shipment_by_recipient(db, recipient_id=recipient_id)
        ),
        filename="shipments_by_recipient.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/returns")
def shipment_returns_report_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_shipment_returns(db)),
        filename="shipment_returns.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/valuation")
def inventory_valuation_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_inventory_valuation(db, scope=scope),
        filename="inventory_valuation.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/warehouse-valuation")
def warehouse_valuation_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_warehouse_valuation(db, scope=scope),
        filename="warehouse_valuation.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/embedded-valuation")
def embedded_valuation_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(db, scope, lambda: report_embedded_valuation(db)),
        filename="embedded_valuation.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/shipments/cogs")
def shipment_cogs_endpoint(
    response: Response,
    date_from: date | None = None,
    date_to: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        _head_office_rows(
            db, scope, lambda: report_cogs_summary(db, date_from=date_from, date_to=date_to)
        ),
        filename="shipment_cogs.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/purchase-orders")
def purchase_orders_report_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_purchase_orders(db, scope=scope),
        filename="purchase_orders.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/open-po-items")
def open_po_items_report_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_open_po_items(db, scope=scope),
        filename="open_purchase_orders.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/recurring-services")
def recurring_services_report_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    return _format_or_csv(
        report_recurring_services(db),
        filename="recurring_services.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/adjustments-by-reason")
def adjustments_by_reason_endpoint(
    response: Response,
    start_date: date | None = None,
    end_date: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    """Cost of approved stock adjustments per reason, less reversals, by posting date."""
    end = end_date or date.today()
    start = start_date or end.replace(day=1)
    return _format_or_csv(
        report_adjustments_by_reason(db, start, end, scope=scope),
        filename="adjustments_by_reason.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/negative-stock")
def negative_stock_endpoint(
    response: Response,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    """Stock below zero now."""
    return _format_or_csv(
        report_negative_stock(db, scope=scope),
        filename="negative_stock.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )


@router.get("/negative-stock-costs")
def negative_stock_costs_endpoint(
    response: Response,
    start_date: date | None = None,
    end_date: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("reports:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    """Cost differences posted when goods arrived for stock below zero."""
    end = end_date or date.today()
    start = start_date or end.replace(day=1)
    return _format_or_csv(
        report_cost_settlements(db, start, end, scope=scope),
        filename="negative_stock_costs.csv",
        as_csv=(export == "csv"),
        db=db,
        scope=scope,
        response=response,
        user=_user,
    )
