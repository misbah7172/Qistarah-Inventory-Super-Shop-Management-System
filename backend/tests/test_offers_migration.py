"""Phase 46 (offers) on a database with older bills, and the way back."""

from typing import Any

import pytest
from sqlalchemy import text

from app.domain.pricing import business_today
from tests.cash_till import set_clock
from tests.test_document_posting_characterization import shop
from tests.test_offers import ONE_FREE, Offers
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "b8f2c6d4a917"
BILLS = text("SELECT invoice_number, total, discount_total FROM sales_invoices ORDER BY 1")
GRANTS = text(
    "SELECT r.code, p.permission FROM role_permissions p JOIN roles r ON r.id = p.role_id "
    "WHERE p.permission LIKE 'promotions:%' ORDER BY 1, 2"
)


def test_there_and_back(shop: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, business_today(), "12:00")
    c, db = Offers(shop), shop.db
    old = c.sell(c.cart("2", bill_discount_amount="10"), ("cash", "190"))
    bills, grants = db.execute(BILLS).all(), db.execute(GRANTS).all()
    assert len(grants) == 6
    db.close()
    try:
        _alembic("downgrade", BEFORE)
        assert db.execute(BILLS).all() == bills
        # As on a real phase-45 database; the tests empty the audit log that the way down reads.
        db.execute(text("DELETE FROM role_permissions WHERE permission LIKE 'promotions:%'"))
        db.commit()
        _alembic("upgrade", "head")
        assert db.execute(GRANTS).all() == grants
        db.close()
        _alembic("downgrade", BEFORE)
        assert db.execute(GRANTS).all() == []
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.execute(GRANTS).all() == grants and db.execute(BILLS).all() == bills
    c.give(old, "1", "95")
    c.check()
    c.offer(ONE_FREE)
    c.sell(c.cart("2"), ("cash", "100"))
    db.close()
    with pytest.raises(RuntimeError, match="1 lines of bills have an offer"):
        _alembic("downgrade", BEFORE)
    c.check()
