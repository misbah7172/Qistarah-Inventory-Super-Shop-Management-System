"""Cash book and bank book (``app/reports/cash_book.py``). Read only."""

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.reports import cash_book as report
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.cash_book import BookGroup, CashBookOut, CashBookOverviewOut

router = APIRouter(prefix="/cash-book", tags=["cash-book"])


@router.get("", response_model=CashBookOverviewOut)
def cash_book_overview_endpoint(
    date_from: date | None = None,
    date_to: date | None = None,
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CashBookOverviewOut:
    """Every money account with its opening, in, out and closing. Without dates: today."""
    return report.cash_book_overview(db, date_from, date_to, scope=scope)


@router.get("/entries", response_model=CashBookOut)
def cash_book_endpoint(
    account_id: uuid.UUID | None = None,
    group: BookGroup | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=200, ge=1, le=report.MAX_PAGE),
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CashBookOut:
    """The book of one account (``account_id``) or of all accounts of a ``group``."""
    return report.cash_book(
        db, account_id=account_id, group=group, start=date_from, end=date_to, scope=scope,
        page=page, page_size=page_size,
    )


@router.get("/csv", response_class=Response)
def cash_book_csv_endpoint(
    account_id: uuid.UUID | None = None,
    group: BookGroup | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Every entry of the book, not only one page."""
    book = report.cash_book(
        db, account_id=account_id, group=group, start=date_from, end=date_to, scope=scope,
        page_size=None,
    )
    rows: list[dict[str, Any]] = [
        {"date": book.date_from, "what": "opening balance", "balance": book.opening}
    ]
    for e in book.entries:
        rows.append(
            {
                "date": e.entry_date, "entry": e.entry_number, "branch": e.branch_code,
                "what": f"undone: {e.undoes}" if e.undoes else e.source_type,
                "document": e.document, "bills": ", ".join(e.bills), "name": e.party,
                "reference": e.reference, "note": e.note, "made_by": e.made_by,
                "money_in": e.money_in or "", "money_out": e.money_out or "",
                "balance": e.balance,
            }
        )
    rows.append(
        {
            "date": book.date_to, "what": "closing balance", "money_in": book.money_in,
            "money_out": book.money_out, "balance": book.closing,
        }
    )
    columns = [
        "date", "entry", "branch", "what", "document", "bills", "name", "reference", "note",
        "made_by", "money_in", "money_out", "balance",
    ]
    return Response(
        content="\ufeff" + dict_rows_to_csv(rows, columns),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": "attachment; "
            f'filename="book_{book.code or book.group}_{book.date_from}_{book.date_to}.csv"'
        },
    )
