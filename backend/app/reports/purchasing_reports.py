"""Purchase order summary and open-item receiving reports."""

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.domain.branch_scope import BranchScope
from app.domain.enums import PurchaseOrderStatus
from app.models.purchasing import PurchaseOrder, PurchaseOrderItem
from app.services.unit_service import value_of_part


def report_purchase_orders(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """Purchase orders of the scope's branches."""
    orders = db.scalars(
        scope.filter(
            select(PurchaseOrder)
            .options(
                selectinload(PurchaseOrder.destination_location),
                selectinload(PurchaseOrder.items),
            )
            .order_by(PurchaseOrder.created_at.desc()),
            PurchaseOrder.branch_id,
        )
    ).all()
    rows: list[dict[str, Any]] = []
    for po in orders:
        ordered_qty = sum((pi.quantity_ordered for pi in po.items), Decimal("0"))
        received_qty = sum((pi.quantity_received for pi in po.items), Decimal("0"))
        total_cost = sum((pi.line_total for pi in po.items), Decimal("0.0000"))
        rows.append(
            {
                "po_number": po.po_number,
                "status": po.status,
                "supplier": po.supplier_name,
                "destination": po.destination_location.code,
                "order_date": po.order_date.isoformat() if po.order_date else "",
                "expected_date": po.expected_date.isoformat() if po.expected_date else "",
                "ordered_qty": str(ordered_qty),
                "received_qty": str(received_qty),
                "remaining_qty": str(max(Decimal("0"), ordered_qty - received_qty)),
                "total_cost": str(total_cost),
            }
        )
    return rows


def report_open_po_items(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """Open PO lines of the scope's branches."""
    orders = db.scalars(
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.items).selectinload(PurchaseOrderItem.item))
        .where(
            PurchaseOrder.status.in_(
                [
                    PurchaseOrderStatus.ORDERED.value,
                    PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
                ]
            )
        )
        .where(scope.clause(PurchaseOrder.branch_id))
        .order_by(PurchaseOrder.expected_date.asc(), PurchaseOrder.created_at.desc())
    ).all()
    rows: list[dict[str, Any]] = []
    for po in orders:
        for pi in po.items:
            remaining = pi.quantity_ordered - pi.quantity_received
            if remaining <= Decimal("0"):
                continue
            rows.append(
                {
                    "po_number": po.po_number,
                    "supplier": po.supplier_name,
                    "expected_date": po.expected_date.isoformat() if po.expected_date else "",
                    "sku": pi.item.sku,
                    "item_name": pi.item.name,
                    "ordered_qty": str(pi.quantity_ordered),
                    "received_qty": str(pi.quantity_received),
                    "on_order_qty": str(remaining),
                    "unit_cost": str(pi.unit_cost),
                    "open_value": str(
                        value_of_part(
                            total=pi.line_total,
                            quantity=pi.quantity_ordered,
                            part=remaining,
                            unit_price=pi.unit_cost,
                            is_pack=pi.entered_unit_code is not None,
                        )
                    ),
                }
            )
    return rows
