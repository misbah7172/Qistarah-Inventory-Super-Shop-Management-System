"""The first day of a new fiscal year: nobody has to create the year before selling."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from app.domain.pricing import business_today
from app.models.accounting import AccountingPeriod, FiscalYear
from app.models.settings import AuditLog
from app.schemas.accounting import FiscalYearCreateRequest
from app.services.accounting_service import (
    _create_fiscal_year_periods,
    bootstrap_accounting_defaults,
    create_fiscal_year,
    ensure_fiscal_year_of_today,
)
from tests.cash_till import Till, set_clock
from tests.conftest import make_user
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["shop"]  # fixture


def years(db: Any) -> list[tuple[date, date]]:
    rows = db.execute(
        select(FiscalYear.start_date, FiscalYear.end_date).order_by(FiscalYear.start_date)
    )
    return [tuple(row) for row in rows]


def test_the_first_sale_of_a_new_year_works(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    year = business_today().year
    set_clock(monkeypatch, business_today(), "12:00")
    till = Till(shop)
    assert years(till.db)[-1][1] == date(year, 12, 31)
    set_clock(monkeypatch, date(year + 1, 1, 1), "12:00")
    till.cashier.open("1000")
    till.cashier.sell("250")
    assert years(till.db)[-1] == (date(year + 1, 1, 1), date(year + 1, 12, 31))
    assert till.balance(till.account("4000")) in (Decimal(250), Decimal(-250))
    log = till.db.scalars(select(AuditLog).where(AuditLog.action == "fiscal_year.create")).all()
    assert [(entry.actor_id, entry.details["automatic"]) for entry in log] == [(None, True)]


def test_years_follow_the_last_one_without_gap(
    db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = db_session
    bootstrap_accounting_defaults(db)
    for row in db.scalars(select(FiscalYear)).all():
        db.delete(row)
    db.flush()
    _create_fiscal_year_periods(db, start_year=2026, start_month=7, name=None)
    db.commit()
    set_clock(monkeypatch, date(2027, 6, 30), "12:00")
    ensure_fiscal_year_of_today(db)
    assert len(years(db)) == 1
    set_clock(monkeypatch, date(2028, 7, 1), "12:00")
    ensure_fiscal_year_of_today(db)
    ensure_fiscal_year_of_today(db)
    db.commit()
    assert years(db)[1:] == [
        (date(2027, 7, 1), date(2028, 6, 30)),
        (date(2028, 7, 1), date(2029, 6, 30)),
    ]
    assert db.scalar(select(func.count()).select_from(AccountingPeriod)) == 36
    # A year made by hand in advance is used; nothing is added.
    admin = make_user(db, username="fyadmin", role="super_admin")
    create_fiscal_year(
        db, FiscalYearCreateRequest(year=2029, start_month=7), actor_id=admin.id
    )
    set_clock(monkeypatch, date(2029, 7, 1), "12:00")
    ensure_fiscal_year_of_today(db)
    assert len(years(db)) == 4


def test_nothing_stays_when_the_posting_fails(
    db_session: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    before = years(db_session)
    set_clock(monkeypatch, date(before[-1][1].year + 1, 1, 1), "12:00")
    ensure_fiscal_year_of_today(db_session)
    assert len(years(db_session)) == len(before) + 1
    db_session.rollback()
    assert years(db_session) == before
