"""Phase 40 (opening import): older imports get their branch, and the way back refuses first."""

from typing import Any

import pytest
from sqlalchemy import text

from tests.opening_setup import Opening
from tests.test_document_posting_characterization import shop
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "e2b7d4f1a693"
BRANCHES = text("SELECT batch_code, branch_id::text FROM opening_import_batches ORDER BY 1")


def test_downgrade_refuses_then_drops_and_the_branches_come_back(shop: Any) -> None:
    setup = Opening(shop)
    db = setup.db
    for sku in ("PAN", "POT"):
        setup.item(sku)
    setup.load("products", "sku,name", "NEW,New")
    setup.open("PAN,B2WH,2,,5,,,,", branch="all")
    setup.open("PAN,MAIN,2,,0,,,,")  # no journal
    setup.open("POT,MAIN,1,,5,,,,", "POT,B2WH,1,,5,,,,", branch="all")
    wrong = setup.open("NEW,MAIN,1,,5,,,,")
    before = db.execute(BRANCHES).all()
    assert [b for _, b in before] == [None, setup.b2, setup.ho, None, setup.ho]
    db.close()
    setup.undo(wrong)
    db.close()
    with pytest.raises(RuntimeError, match="show 1 undone imports"):
        _alembic("downgrade", BEFORE)

    journals = text("SELECT count(*), sum(debit) FROM journal_lines")
    kept = db.execute(journals).one()
    db.close()
    try:
        _alembic("downgrade", BEFORE, drop_undo="yes")
        assert db.execute(journals).one() == kept
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.execute(BRANCHES).all() == before
    setup.check()
