"""Phase 45 (returns at the counter) on a database with older returns, and the way back."""

from typing import Any

import pytest
from sqlalchemy import text

from app.domain.pricing import business_today
from tests.cash_till import set_clock
from tests.test_counter_returns import Returns
from tests.test_document_posting_characterization import shop
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "d7e3b9a1f548"
RETURNS = text("SELECT return_number, total_amount, credit_applied_to_invoice FROM sales_returns")
GRANTS = text(
    "SELECT r.code, p.permission FROM role_permissions p JOIN roles r ON r.id = p.role_id "
    "WHERE p.permission IN ('pos:return', 'sales:cancel', 'sales:return_late') ORDER BY 1, 2"
)


def test_there_and_back(shop: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, business_today(), "12:00")
    c, db = Returns(shop), shop.db
    sold = c.bill("2", customer_id=c.customer)
    c.take(c.back(sold), keep_credit="100")  # like a return of the office: credit, no refund
    returns, grants = db.execute(RETURNS).all(), db.execute(GRANTS).all()
    assert len(grants) == 9
    # owner_admin and super_admin had sales:cancel before.
    before = [("owner_admin", "sales:cancel"), ("super_admin", "sales:cancel")]
    db.close()
    try:
        _alembic("downgrade", BEFORE)
        assert db.execute(RETURNS).all() == returns
        # As on a real phase-44 database; the tests empty the audit log that the way down reads.
        db.execute(
            text(
                "DELETE FROM role_permissions p USING roles r WHERE r.id = p.role_id AND "
                "(p.permission IN ('pos:return', 'sales:return_late') "
                "OR (p.permission = 'sales:cancel' AND r.code = 'branch_manager'))"
            )
        )
        assert db.execute(GRANTS).all() == before
        db.commit()
        _alembic("upgrade", "head")
        assert db.execute(GRANTS).all() == grants
        db.close()
        _alembic("downgrade", BEFORE)
        assert db.execute(GRANTS).all() == before
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.execute(GRANTS).all() == grants
    # The credit of older returns can be used now.
    assert c.credit() == 100
    c.check()
    c.sell(c.cart("1", customer_id=c.customer), credit_amount="100")
    db.close()
    with pytest.raises(RuntimeError, match="1 refunds, exchanges or uses"):
        _alembic("downgrade", BEFORE)
    c.check()
