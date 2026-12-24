"""ERP Phase 6 reports: P&L, Balance Sheet, Trial Balance, ledger, aging, sales/purchases.

Every report follows the request branch scope (``X-Branch-Id``); object payloads carry
``branch_scope`` and every response (also CSV and list reports) the ``X-Branch-Scope``
header (branch codes or ``all``). The balance sheet is consolidated: 'All branches' only.
"""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.reports import financial_reports as fr
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.financial_reports import (
    AccountLedgerOut,
    AgingReportOut,
    BalanceSheetOut,
    ProfitAndLossOut,
    PurchasesByVendorRow,
    SalesByCustomerRow,
    SalesByItemRow,
    TrialBalanceOut,
)
from app.services.branch_guard import BRANCH_SCOPE_HEADER, scope_header_value
from app.services.cost_redaction import redact_costs

router = APIRouter(prefix="/reports", tags=["financial-reports"])


def _year_start() -> date:
    return date(date.today().year, 1, 1)


def _csv(rows: list[dict[str, Any]], filename: str, scope_value: str) -> Response:
    return Response(
        content=dict_rows_to_csv(rows),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            BRANCH_SCOPE_HEADER: scope_value,
        },
    )


def _statement_rows(sections: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sec in sections:
        for ln in sec.lines:
            rows.append(
                {"section": sec.title, "code": ln.code or "", "account": ln.name,
                 "amount": str(ln.amount)}
            )
        rows.append({"section": sec.title, "code": "", "account": f"Total {sec.title}",
                     "amount": str(sec.total)})
    return rows


def _model_rows(items: list[BaseModel]) -> list[dict[str, Any]]:
    return [i.model_dump(mode="json") for i in items]


@router.get("/profit-and-loss", response_model=ProfitAndLossOut)
def profit_and_loss_endpoint(
    response: Response,
    start_date: date | None = None,
    end_date: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    out = fr.profit_and_loss(
        db, start_date or _year_start(), end_date or date.today(), scope=scope
    )
    if export == "csv":
        rows = _statement_rows(out.sections)
        rows += [
            {"section": "", "code": "", "account": "Gross Profit", "amount": str(out.gross_profit)},
            {"section": "", "code": "", "account": "Net Income", "amount": str(out.net_income)},
        ]
        return _csv(rows, "profit_and_loss.csv", sv)
    return out


@router.get("/balance-sheet", response_model=BalanceSheetOut)
def balance_sheet_endpoint(
    response: Response,
    as_of: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    out = fr.balance_sheet(db, as_of or date.today(), scope=scope)
    if export == "csv":
        return _csv(_statement_rows(out.sections), "balance_sheet.csv", sv)
    return out


@router.get("/trial-balance", response_model=TrialBalanceOut)
def trial_balance_endpoint(
    response: Response,
    as_of: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    out = fr.trial_balance(db, as_of or date.today(), scope=scope)
    if export == "csv":
        return _csv(_model_rows(list(out.lines)), "trial_balance.csv", sv)
    return out


@router.get("/account-ledger", response_model=AccountLedgerOut)
def account_ledger_endpoint(
    response: Response,
    account_id: uuid.UUID,
    start_date: date | None = None,
    end_date: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    out = fr.account_ledger(
        db, account_id, start_date or _year_start(), end_date or date.today(), scope=scope
    )
    if export == "csv":
        return _csv(_model_rows(list(out.lines)), f"ledger_{out.code}.csv", sv)
    return out


def _aging_csv(out: AgingReportOut, filename: str, scope_value: str) -> Response:
    rows = [
        r.model_dump(mode="json", exclude={"documents", "party_id"})
        for r in [*out.rows, out.totals]
    ]
    return _csv(rows, filename, scope_value)


@router.get("/ar-aging", response_model=AgingReportOut)
def ar_aging_endpoint(
    response: Response,
    as_of: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    out = fr.receivables_aging(db, as_of or date.today(), scope=scope)
    return _aging_csv(out, "ar_aging.csv", sv) if export == "csv" else out


@router.get("/ap-aging", response_model=AgingReportOut)
def ap_aging_endpoint(
    response: Response,
    as_of: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    out = fr.payables_aging(db, as_of or date.today(), scope=scope)
    return _aging_csv(out, "ap_aging.csv", sv) if export == "csv" else out


@router.get("/sales-by-customer", response_model=list[SalesByCustomerRow])
def sales_by_customer_endpoint(
    response: Response,
    start_date: date | None = None,
    end_date: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    rows = fr.sales_by_customer(
        db, start_date or _year_start(), end_date or date.today(), scope=scope
    )
    rows = redact_costs(rows, _user)  # COGS, gross profit, margin need costs:read
    return _csv(_model_rows(list(rows)), "sales_by_customer.csv", sv) if export == "csv" else rows


@router.get("/sales-by-item", response_model=list[SalesByItemRow])
def sales_by_item_endpoint(
    response: Response,
    start_date: date | None = None,
    end_date: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    rows = fr.sales_by_item(
        db, start_date or _year_start(), end_date or date.today(), scope=scope
    )
    rows = redact_costs(rows, _user)  # COGS, gross profit, margin need costs:read
    return _csv(_model_rows(list(rows)), "sales_by_item.csv", sv) if export == "csv" else rows


@router.get("/purchases-by-vendor", response_model=list[PurchasesByVendorRow])
def purchases_by_vendor_endpoint(
    response: Response,
    start_date: date | None = None,
    end_date: date | None = None,
    export: str | None = None,
    _user: User = Depends(require_permission("payables:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Any:
    sv = scope_header_value(db, scope)
    response.headers[BRANCH_SCOPE_HEADER] = sv
    rows = fr.purchases_by_vendor(
        db, start_date or _year_start(), end_date or date.today(), scope=scope
    )
    return _csv(_model_rows(list(rows)), "purchases_by_vendor.csv", sv) if export == "csv" else rows
