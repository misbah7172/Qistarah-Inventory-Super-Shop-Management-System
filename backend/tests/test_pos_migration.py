"""Phase 42 (checkout) on a database with counter sales, and the way back."""

from typing import Any

import pytest
from sqlalchemy import text

from app.domain.pricing import business_today
from tests.cash_till import set_clock
from tests.test_document_posting_characterization import shop
from tests.test_pos_checkout import Counter
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "a9d4e7b2c581"
TOTALS = text("SELECT invoice_number, subtotal, discount_total, total FROM sales_invoices")
GRANTS = text(
    "SELECT r.code, p.permission FROM role_permissions p JOIN roles r ON r.id = p.role_id "
    "WHERE p.permission IN ('pos:sell', 'pos:approve') ORDER BY 1, 2"
)
LIMITS = text(
    "SELECT code, max_line_discount_pct, max_invoice_discount_pct FROM roles ORDER BY code"
)


def test_there_and_back(shop: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, business_today(), "12:00")
    c = Counter(shop)
    cart = c.cart(bill_discount_percent="10")
    c.sell(cart, ("cash", "90"), approval_id=c.ask(cart)["id"])
    db = c.db
    totals, grants, limits = (db.execute(q).all() for q in (TOTALS, GRANTS, LIMITS))
    db.close()
    with pytest.raises(RuntimeError, match="lose 1 approvals .* of 1 invoices"):
        _alembic("downgrade", BEFORE)
    try:
        _alembic("downgrade", BEFORE, drop_approvals="yes")
        assert db.execute(TOTALS).all() == totals
        # As on a real phase-41 database, where an admin has set a limit for one of the roles.
        db.execute(text(
            "DELETE FROM role_permissions p USING roles r WHERE r.id = p.role_id AND "
            "(p.permission = 'pos:approve' OR (p.permission = 'pos:sell' AND "
            "r.code IN ('cashier', 'branch_manager')))"
        ))
        db.execute(text(
            "UPDATE roles SET max_line_discount_pct = NULL, max_invoice_discount_pct = NULL"
        ))
        db.execute(text("UPDATE roles SET max_line_discount_pct = 2 WHERE code = 'cashier'"))
        db.commit()
        without = db.execute(GRANTS).all()
        db.close()
        _alembic("upgrade", "head")
        assert db.execute(GRANTS).all() == grants
        db.close()
        _alembic("downgrade", BEFORE)
        assert db.execute(GRANTS).all() == without
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.execute(TOTALS).all() == totals
    assert db.execute(GRANTS).all() == grants
    after = {row[0]: row[1:] for row in db.execute(LIMITS)}
    assert after["cashier"] == (2, None)  # what an admin chose stays
    assert after["branch_manager"] == (15, 15)
    assert {row[0] for row in limits} == set(after)
    assert db.scalar(text("SELECT sum(bill_discount_total) FROM sales_invoices")) == 0
    c.check()
