"""Low stock, stock adjustments by reason, stock below zero, and batches with their expiry."""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Date, and_, cast, func, select
from sqlalchemy.orm import Session

from app.domain.branch_scope import BranchScope
from app.domain.enums import BatchStatus, MovementType, StockAdjustmentStatus
from app.models.accounting import Account, JournalEntry
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.stock_adjustment import StockAdjustment, StockAdjustmentLine
from app.models.stock_rules import StockCostSettlement
from app.services.batch_tracking_service import list_batches
from app.services.inventory_service import quantize_cost
from app.services.reorder_service import list_low_stock

ZERO = Decimal("0")


def report_low_stock(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """Items at or below their reorder level, one row per item and branch."""
    rows, _total = list_low_stock(db, scope=scope, page_size=None)
    return [
        {
            "branch": r.branch_code,
            "sku": r.sku,
            "name": r.name,
            "unit_of_measure": r.unit_of_measure,
            "on_hand": str(r.on_hand),
            "available_loose": str(r.available),
            "reorder_level": str(r.reorder_level),
            "on_order": str(r.on_order),
            "in_transit": str(r.in_transit),
            "stock_status": r.status,
        }
        for r in rows
    ]


@dataclass
class _ReasonTotal:
    documents: set[uuid.UUID] = field(default_factory=set)
    reversed_documents: set[uuid.UUID] = field(default_factory=set)
    lines: int = 0
    cost: Decimal = ZERO


def report_adjustments_by_reason(
    db: Session, start: date, end: date, *, scope: BranchScope
) -> list[dict[str, Any]]:
    """Cost of stock adjustments per reason and account.

    An adjustment counts on the date of its journal, and its reversal is taken off on the date of
    the reversal journal, so ``cost_value`` equals what these documents posted to the account in
    the period (positive = expense). Adjustments without a value have no journal and count on the
    day they were approved or reversed.
    """
    totals: defaultdict[tuple[str, uuid.UUID | None], _ReasonTotal] = defaultdict(_ReasonTotal)
    done = (StockAdjustmentStatus.APPROVED.value, StockAdjustmentStatus.REVERSED.value)
    for journal_column, stamp, statuses, sign in (
        (StockAdjustment.journal_entry_id, StockAdjustment.approved_at, done, -1),
        (
            StockAdjustment.reversal_journal_entry_id,
            StockAdjustment.reversed_at,
            (StockAdjustmentStatus.REVERSED.value,),
            1,
        ),
    ):
        # The posting date of an adjustment is a UTC date (see stock_adjustment_service).
        day = func.coalesce(JournalEntry.entry_date, cast(func.timezone("UTC", stamp), Date))
        stmt = (
            select(
                StockAdjustment.id,
                StockAdjustment.reason_category,
                StockAdjustment.offset_account_id,
                func.count(StockAdjustmentLine.id),
                func.sum(StockAdjustmentLine.line_cost_impact),
            )
            .join(StockAdjustmentLine, StockAdjustmentLine.adjustment_id == StockAdjustment.id)
            .outerjoin(JournalEntry, JournalEntry.id == journal_column)
            .where(StockAdjustment.status.in_(statuses), day >= start, day <= end)
            .group_by(StockAdjustment.id)
        )
        for adj_id, reason, account_id, lines, impact in db.execute(
            scope.filter(stmt, StockAdjustment.branch_id)
        ):
            total = totals[(reason, account_id)]
            if sign < 0:
                total.documents.add(adj_id)
                total.lines += lines
            else:
                total.reversed_documents.add(adj_id)
            total.cost += sign * impact
    accounts = {
        a.id: a
        for a in db.scalars(
            select(Account).where(Account.id.in_({key[1] for key in totals if key[1]}))
        )
    }
    out = []
    for (reason, account_id), total in sorted(totals.items(), key=lambda kv: str(kv[0])):
        account = accounts.get(account_id) if account_id is not None else None
        out.append(
            {
                "reason": reason,
                "account_code": account.code if account else "",
                "account_name": account.name if account else "",
                "adjustments": len(total.documents),
                "reversed_adjustments": len(total.reversed_documents),
                "lines": total.lines,
                "cost_value": str(quantize_cost(total.cost)),
            }
        )
    return out


def report_negative_stock(db: Session, *, scope: BranchScope) -> list[dict[str, Any]]:
    """Stock below zero now, the largest value first, with the last sale of the item there."""
    last_sale = (
        select(
            StockMovement.item_id,
            StockMovement.location_id,
            func.max(StockMovement.created_at).label("at"),
        )
        .join(
            InventoryBalance,
            and_(
                InventoryBalance.item_id == StockMovement.item_id,
                InventoryBalance.location_id == StockMovement.location_id,
                InventoryBalance.quantity_on_hand < 0,
            ),
        )
        .where(StockMovement.movement_type == MovementType.SALES_OUT.value)
        .group_by(StockMovement.item_id, StockMovement.location_id)
        .subquery()
    )
    stmt = (
        select(
            InventoryBalance, InventoryItem, Location, Branch.code, last_sale.c.at.label("sold_at")
        )
        .join(InventoryItem, InventoryItem.id == InventoryBalance.item_id)
        .join(Location, Location.id == InventoryBalance.location_id)
        .join(Branch, Branch.id == Location.branch_id)
        .outerjoin(
            last_sale,
            and_(
                last_sale.c.item_id == InventoryBalance.item_id,
                last_sale.c.location_id == InventoryBalance.location_id,
            ),
        )
        .where(InventoryBalance.quantity_on_hand < 0)
        .order_by(InventoryItem.name, Branch.code, Location.code)
    )
    return [
        {
            "branch": row.code,
            "location": loc.code,
            "sku": item.sku,
            "name": item.name,
            "unit_of_measure": item.unit_of_measure,
            "on_hand": str(bal.quantity_on_hand),
            "in_transit": str(bal.quantity_in_transit),
            "last_sale_at": row.sold_at.isoformat() if row.sold_at else "",
            "held_unit_cost": str(bal.unit_cost),
            "cost_value": str(quantize_cost(bal.quantity_on_hand * bal.unit_cost)),
        }
        for row in db.execute(scope.filter(stmt, Location.branch_id))
        for bal, item, loc in [(row.InventoryBalance, row.InventoryItem, row.Location)]
    ]


def report_cost_settlements(
    db: Session, start: date, end: date, *, scope: BranchScope
) -> list[dict[str, Any]]:
    """Every cost difference posted to 5050 in the period, by the date of its journal.

    A movement without a journal link (made before all reversals had one) counts on the UTC day
    it was made and shows no journal number.
    """
    day = func.coalesce(
        JournalEntry.entry_date, cast(func.timezone("UTC", StockCostSettlement.created_at), Date)
    )
    stmt = (
        select(StockCostSettlement, InventoryItem, Location.code, Branch.code, StockMovement,
               JournalEntry.entry_number, day.label("day"))
        .join(StockMovement, StockMovement.id == StockCostSettlement.stock_movement_id)
        .outerjoin(JournalEntry, JournalEntry.id == StockMovement.journal_entry_id)
        .join(InventoryItem, InventoryItem.id == StockCostSettlement.item_id)
        .join(Location, Location.id == StockCostSettlement.location_id)
        .join(Branch, Branch.id == StockCostSettlement.branch_id)
        .where(day >= start, day <= end)
        .order_by(day, JournalEntry.entry_number, InventoryItem.sku)
    )
    return [
        {
            "date": posted_on.isoformat(),
            "branch": branch_code,
            "location": location_code,
            "sku": item.sku,
            "name": item.name,
            "reference": movement.reference_id or "",
            "journal": entry_number or "",
            "quantity": str(row.quantity_settled),
            "unit_of_measure": item.unit_of_measure,
            "held_unit_cost": str(row.held_unit_cost),
            "incoming_unit_cost": str(row.incoming_unit_cost),
            "settlement_amount": str(row.amount),
        }
        for row, item, location_code, branch_code, movement, entry_number, posted_on in db.execute(
            scope.filter(stmt, StockCostSettlement.branch_id)
        )
    ]


def report_batch_expiry(
    db: Session, *, scope: BranchScope, statuses: Sequence[BatchStatus] = ()
) -> list[dict[str, Any]]:
    """Batches with stock per location, earliest expiry first; batches without a date last."""
    rows, _total = list_batches(db, scope=scope, statuses=statuses, page_size=None)
    rows.sort(key=lambda r: (r.expiry_date is None, r.expiry_date or date.max, r.item_sku))
    return [
        {
            "branch": r.branch_code,
            "location": r.location_code,
            "sku": r.item_sku,
            "name": r.item_name,
            "batch_no": r.batch_no,
            "mfg_date": r.mfg_date.isoformat() if r.mfg_date else "",
            "expiry_date": r.expiry_date.isoformat() if r.expiry_date else "",
            "days_left": r.days_left,
            "status": r.status.value,
            "quantity": str(r.quantity),
            "unit_of_measure": r.unit_of_measure,
            "stock_value": str(r.stock_value),
        }
        for r in rows
    ]
