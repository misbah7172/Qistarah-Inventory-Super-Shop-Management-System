"""Phase 41 (cash drawers) on a database with sales, and the way back."""

from typing import Any

import pytest
from sqlalchemy import text

from tests.cash_till import Till
from tests.test_document_posting_characterization import shop
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "f5c1a8e3d746"
JOURNALS = text("SELECT count(*), sum(debit), sum(credit) FROM journal_lines")
ACCOUNTS = text("SELECT code, name, account_subtype, current_balance FROM accounts ORDER BY code")
GRANTS = text(
    "SELECT r.code, p.permission FROM role_permissions p JOIN roles r ON r.id = p.role_id "
    "WHERE p.permission LIKE 'pos:%' OR p.permission = 'counters:manage' ORDER BY 1, 2"
)


def test_there_and_back_on_a_filled_database(shop: Any) -> None:
    till = Till(shop)
    db = till.db
    till.wallet()
    drawer = till.cashier.open("100")
    till.cashier.sell("500")
    till.cashier.sell("400", "bkash", reference_number="T1")
    till.cashier.close(drawer, "600")
    kept, accounts, grants = (db.execute(q).all() for q in (JOURNALS, ACCOUNTS, GRANTS))
    db.close()
    with pytest.raises(RuntimeError, match="lose 1 drawer sessions, 0 day closings and .* 2 pay"):
        _alembic("downgrade", BEFORE)
    try:
        _alembic("downgrade", BEFORE, drop_drawers="yes")
        assert db.execute(JOURNALS).all() == kept
        # As on a real phase-40 database: nobody has these rights yet. The way up grants and
        # logs them, the way back takes exactly those away again.
        db.execute(text(
            "DELETE FROM role_permissions p USING roles r WHERE r.id = p.role_id AND "
            "r.code IN ('cashier', 'branch_manager') AND "
            "(p.permission LIKE 'pos:%drawer' OR p.permission = 'pos:day_close')"
        ))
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

    # Nothing is guessed: no counter, no safe, no payment method on old payments.
    assert db.execute(JOURNALS).all() == kept
    assert db.execute(ACCOUNTS).all() == accounts
    assert db.execute(GRANTS).all() == grants
    assert db.execute(text(
        "SELECT count(*), count(payment_mode_id), count(drawer_session_id), sum(charge_amount) "
        "FROM customer_payments"
    )).one() == (2, 0, 0, 0)
    assert db.scalar(text("SELECT count(*) FROM counters")) == 0
    assert db.scalar(text("SELECT count(safe_account_id) FROM branches")) == 0
    # The shop goes on as before phase 41 until it makes a counter.
    line = {"item_id": till.item, "quantity": "1", "unit_price": "100"}
    sold = till.cashier.ok(
        "POST", "/sales/quick-sale", {"payment_method": "cash", "lines": [line]}
    )
    assert sold["payment"]["deposit_account_code"] == "1000"
    till.shop.reconcile()
