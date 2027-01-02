"""Figures of the dashboard. A part is ``None`` when the user may not see it."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel


class StockFigures(BaseModel):
    products: int  # active, without services
    units_available: Decimal
    stock_value: Decimal | None  # costs:read


class MoneyFigures(BaseModel):
    """Money in the safes, cash drawers, mobile wallets and bank accounts.

    ``is_company``: the real balances of the accounts. Otherwise only what the selected branch
    put in and took out; a bank account that branches share has another balance."""

    is_company: bool
    total: Decimal
    cash: Decimal
    mobile: Decimal
    bank: Decimal


class SalesFigures(BaseModel):
    day: date
    invoices: int
    total: Decimal
    returns: Decimal


class DebtFigures(BaseModel):
    customers_owe: Decimal
    we_owe: Decimal


class DashboardSummaryOut(BaseModel):
    stock: StockFigures
    money: MoneyFigures | None  # banking:read or accounting:read
    sales_today: SalesFigures | None  # reports:read
    debts: DebtFigures | None  # accounting:read
    open_purchase_orders: int | None  # purchase_orders:read
