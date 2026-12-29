"""Phase 36 (stock rules): nothing is lost silently on the way back, and up again works."""

from typing import Any

import pytest
from sqlalchemy import text

from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    get_settings_for_account_resolution,
)
from tests.test_document_posting_characterization import shop
from tests.test_negative_stock import Neg
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "c3e8a1f5d702"


def test_downgrade_refuses_then_drops_and_comes_back(shop: Any) -> None:
    neg = Neg(shop)
    db = neg.db

    def refused(message: str, **x: str) -> None:
        db.close()
        with pytest.raises(RuntimeError, match=message):
            _alembic("downgrade", BEFORE, **x)

    neg.allow()
    item = neg.stocked("PAN", "10")
    neg.level(neg.b2, item, "4")
    neg.ok(f"/api/items/{item}/negative-stock", {"policy": "allow", "reason": "Test"},
           method="PUT")
    for reason in ("expiry", "loss", "sample"):
        neg.adjust(item, reason=reason, direction="decrease", quantity="1")
    neg.sell(item, "9")
    # Below zero is refused also with the flag: the older version cannot hold it.
    refused("1 stock balances are below zero", drop_stock_rules="yes")
    neg.buy(item, "5", "120")
    refused(
        "1 branch reorder settings, 1 cost settlements, 1 items with their own negative stock "
        "policy, 1 company setting that allows negative stock, 3 adjustments"
    )
    journals = "SELECT count(*), sum(debit) FROM journal_lines"
    before = db.execute(text(journals)).one()
    db.close()
    try:
        _alembic("downgrade", BEFORE, drop_stock_rules="yes")
        reasons = text("SELECT reason_category FROM stock_adjustments ORDER BY reference_code")
        assert list(db.scalars(reasons)) == ["damaged", "shrinkage", "internal_use"]
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.execute(text(journals)).one() == before
    assert db.execute(
        text("SELECT allow_negative_stock, default_samples_account_id FROM system_settings")
    ).one() == (False, None)
    assert db.scalar(text("SELECT negative_stock_policy FROM inventory_items")) == "inherit"
    # The next start wires the accounts again.
    bootstrap_accounting_defaults(db)
    db.commit()
    accounts = get_settings_for_account_resolution(db)
    assert accounts["samples"] and accounts["negative_stock"]
    neg.check()
