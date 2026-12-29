"""Phase 37 (batches): the way back refuses first, keeps stock and journals, and up works again."""

import uuid
from typing import Any

import pytest
from sqlalchemy import text

from tests.test_document_posting_characterization import shop
from tests.test_negative_stock import Neg
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "d8b5f2c4e917"


def test_downgrade_refuses_then_drops_and_comes_back(shop: Any) -> None:
    neg = Neg(shop)
    db = neg.db
    item = neg.stocked("PAN", "10")

    def refused(message: str) -> None:
        db.commit()
        db.close()
        with pytest.raises(RuntimeError, match=message):
            _alembic("downgrade", BEFORE)

    granted = "SELECT count(*) FROM role_permissions WHERE permission = 'stock:batches'"
    correcting = granted.replace("stock:batches", "stock:batch_correct")
    assert db.scalar(text(granted)) == 3 and db.scalar(text(correcting)) == 2
    db.execute(text("UPDATE inventory_items SET track_expiry = true"))
    refused("1 items that track batches or expiry dates")
    db.execute(text("UPDATE inventory_items SET track_expiry = false"))
    db.execute(text("UPDATE system_settings SET near_expiry_days = 10"))
    refused("1 changed expiry warning period")
    db.execute(text("UPDATE system_settings SET near_expiry_days = 30"))
    db.execute(
        text(
            "INSERT INTO item_batches (id, item_id, batch_no, batch_key, expiry_date) "
            "VALUES (:id, :item, 'A', 'A', '2027-03-31')"
        ),
        {"id": uuid.uuid4(), "item": item},
    )
    refused("1 batches")

    journals = text("SELECT count(*), sum(debit) FROM journal_lines")
    stock = text("SELECT quantity_on_hand, unit_cost FROM inventory_balances")
    before = db.execute(journals).one(), db.execute(stock).all()
    db.close()
    try:
        _alembic("downgrade", BEFORE, drop_batches="yes")
        assert db.scalar(text(granted)) == db.scalar(text(correcting)) == 0
        assert (db.execute(journals).one(), db.execute(stock).all()) == before
        assert db.scalar(text("SELECT to_regclass('item_batches')")) is None
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.scalar(text(granted)) == 3 and db.scalar(text(correcting)) == 2
    assert (db.execute(journals).one(), db.execute(stock).all()) == before
    assert db.scalar(text("SELECT count(*) FROM item_batches")) == 0
    neg.check()


def test_correct_permission_comes_and_goes_with_audit(shop: Any) -> None:
    db = Neg(shop).db
    held = text(
        "SELECT r.code FROM role_permissions p JOIN roles r ON r.id = p.role_id "
        "WHERE p.permission = 'stock:batch_correct' ORDER BY r.code"
    )
    rows = text(
        "SELECT action, details->>'code' FROM audit_logs "
        "WHERE details->>'migration' = 'phase38_batch_correct' ORDER BY created_at, 1, 2"
    )
    db.execute(
        text(
            "INSERT INTO role_permissions (role_id, permission) "
            "SELECT id, 'stock:batch_correct' FROM roles WHERE code = 'viewer'"
        )
    )
    db.execute(text("DELETE FROM audit_logs"))
    db.commit()
    db.close()
    try:
        _alembic("downgrade", "a4e7c1d9b536")
        assert db.scalars(held).all() == []
        assert {tuple(r) for r in db.execute(rows)} == {
            ("role.system_revoke", code) for code in ("owner_admin", "super_admin", "viewer")
        }
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.scalars(held).all() == ["owner_admin", "super_admin"]
    assert {tuple(r) for r in db.execute(rows) if r[0] == "role.system_grant"} == {
        ("role.system_grant", code) for code in ("owner_admin", "super_admin")
    }
