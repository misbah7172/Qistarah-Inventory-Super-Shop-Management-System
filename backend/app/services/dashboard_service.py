"""Figures of the dashboard, each counted by the database over all rows of the scope's branches."""

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    ItemType,
    JournalStatus,
    PurchaseOrderStatus,
    SalesInvoiceStatus,
    SalesReturnStatus,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.branch import Branch
from app.models.cash import Counter, PaymentMode
from app.models.catalogue import InventoryItem, Location
from app.models.inventory import InventoryBalance
from app.models.purchasing import PurchaseOrder
from app.models.sales import SalesInvoice, SalesReturn
from app.schemas.dashboard import (
    DashboardSummaryOut,
    DebtFigures,
    MoneyFigures,
    SalesFigures,
    StockFigures,
)
from app.services.accounting_service import quantize_money
from app.services.cash_guard import shop_day
from app.services.cost_redaction import can_see_costs
from app.services.counter_service import CASH_ON_HAND_CODE
from app.services.expired_stock import expired_stmt

ZERO = Decimal("0")
MONEY = AccountSubtype.CASH_BANK.value
RECEIVABLE = AccountSubtype.ACCOUNTS_RECEIVABLE.value
PAYABLE = AccountSubtype.ACCOUNTS_PAYABLE.value


def dashboard_summary(
    db: Session, *, user: PermissionHolder, scope: BranchScope
) -> DashboardSummaryOut:
    sees_ledger = has_permission(user, "accounting:read")
    sees_money = sees_ledger or has_permission(user, "banking:read")
    money, debts = _ledger_figures(db, scope) if sees_money else (None, None)
    return DashboardSummaryOut(
        stock=_stock(db, scope, with_value=can_see_costs(user)),
        money=money,
        # Not for cashiers: with the sales of the day they would know the cash before counting it.
        sales_today=_sales_today(db, scope) if has_permission(user, "reports:read") else None,
        debts=debts if sees_ledger else None,
        open_purchase_orders=(
            _open_orders(db, scope) if has_permission(user, "purchase_orders:read") else None
        ),
    )


def _stock(db: Session, scope: BranchScope, *, with_value: bool) -> StockFigures:
    goods = InventoryItem.item_type != ItemType.SERVICE.value
    products = db.scalar(
        select(func.count())
        .select_from(InventoryItem)
        .where(goods, InventoryItem.is_archived.is_(False))
    )
    available, value = db.execute(
        scope.filter(
            select(
                func.sum(InventoryBalance.quantity_on_hand - InventoryBalance.quantity_reserved),
                func.sum(InventoryBalance.quantity_on_hand * InventoryBalance.unit_cost),
            )
            .join(Location, Location.id == InventoryBalance.location_id)
            .join(InventoryItem, InventoryItem.id == InventoryBalance.item_id)
            .where(goods),
            Location.branch_id,
        )
    ).one()
    expired = db.scalar(select(func.sum(expired_stmt(scope=scope).subquery().c.quantity)))
    return StockFigures(
        products=products or 0,
        units_available=(available or ZERO) - (expired or ZERO),
        stock_value=quantize_money(value or ZERO) if with_value else None,
    )


def _ledger_figures(db: Session, scope: BranchScope) -> tuple[MoneyFigures, DebtFigures]:
    cash_accounts = (
        set(db.scalars(select(Counter.cash_account_id)))
        | set(db.scalars(select(Branch.safe_account_id).where(Branch.safe_account_id.is_not(None))))
        | set(db.scalars(select(Account.id).where(Account.code == CASH_ON_HAND_CODE)))
    )
    used_by: dict[str, set[object]] = {"mfs": set(), "other": set()}
    for kind, account_id in db.execute(
        select(PaymentMode.kind, PaymentMode.settlement_account_id).where(
            PaymentMode.settlement_account_id.is_not(None)
        )
    ).tuples():
        used_by["mfs" if kind == "mfs" else "other"].add(account_id)
    wallets = used_by["mfs"] - used_by["other"]

    cash = mobile = bank = receivable = payable = ZERO
    for account_id, subtype, balance in db.execute(
        select(
            Account.id,
            Account.account_subtype,
            func.sum(JournalLine.debit - JournalLine.credit),
        )
        .join(JournalLine, JournalLine.account_id == Account.id)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(
            Account.account_subtype.in_([MONEY, RECEIVABLE, PAYABLE]),
            JournalEntry.status.in_([JournalStatus.POSTED.value, JournalStatus.REVERSED.value]),
            scope.clause(JournalLine.branch_id),
        )
        .group_by(Account.id)
    ).tuples():
        if subtype == RECEIVABLE:
            receivable += balance
        elif subtype == PAYABLE:
            payable -= balance
        elif account_id in cash_accounts:
            cash += balance
        elif account_id in wallets:
            mobile += balance
        else:
            bank += balance
    return (
        MoneyFigures(
            is_company=scope.is_all and scope.is_group,
            total=quantize_money(cash + mobile + bank),
            cash=quantize_money(cash),
            mobile=quantize_money(mobile),
            bank=quantize_money(bank),
        ),
        DebtFigures(customers_owe=quantize_money(receivable), we_owe=quantize_money(payable)),
    )


def _sales_today(db: Session, scope: BranchScope) -> SalesFigures:
    day = shop_day(db)
    invoices, total = db.execute(
        select(func.count(), func.sum(SalesInvoice.total)).where(
            SalesInvoice.invoice_date == day,
            SalesInvoice.status.not_in(
                [SalesInvoiceStatus.DRAFT.value, SalesInvoiceStatus.REVERSED.value]
            ),
            scope.clause(SalesInvoice.branch_id),
        )
    ).one()
    returns = db.scalar(
        select(func.sum(SalesReturn.total_amount)).where(
            SalesReturn.return_date == day,
            SalesReturn.status == SalesReturnStatus.POSTED.value,
            scope.clause(SalesReturn.branch_id),
        )
    )
    return SalesFigures(
        day=day,
        invoices=invoices,
        total=quantize_money(total or ZERO),
        returns=quantize_money(returns or ZERO),
    )


def _open_orders(db: Session, scope: BranchScope) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(PurchaseOrder)
            .where(
                PurchaseOrder.status.in_(
                    [
                        PurchaseOrderStatus.ORDERED.value,
                        PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
                    ]
                ),
                scope.clause(PurchaseOrder.branch_id),
            )
        )
        or 0
    )
