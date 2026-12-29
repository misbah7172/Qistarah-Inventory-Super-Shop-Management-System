"""Phase 39 (stock take): the way back refuses first, takes only its own grants, and up works."""

import uuid
from typing import Any

import pytest
from sqlalchemy import text

from tests.stock_take import Take
from tests.test_batches import lot
from tests.test_document_posting_characterization import shop
from tests.test_negative_stock import Neg
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "c6d2f9a8e314"
HELD = text(
    "SELECT r.code, p.permission FROM role_permissions p JOIN roles r ON r.id = p.role_id "
    "WHERE p.permission IN ('stock:count', 'stock:count_approve')"
)


def test_downgrade_refuses_then_drops_and_comes_back(shop: Any) -> None:
    neg = Neg(shop)
    db = neg.db
    neg.stocked("PAN", "10")
    db.execute(
        text(
            "INSERT INTO stock_counts (id, number, branch_id, location_id, scope_kind, status, "
            "created_by) SELECT :id, 'QSH-CNT-00001', l.branch_id, l.id, 'all', 'counting', u.id "
            "FROM locations l, users u WHERE l.code = 'MAIN'"
        ),
        {"id": uuid.uuid4()},
    )
    db.commit()
    db.close()
    with pytest.raises(RuntimeError, match="lose 1 stock counts"):
        _alembic("downgrade", BEFORE)

    journals = text("SELECT count(*), sum(debit) FROM journal_lines")
    stock = text("SELECT quantity_on_hand, unit_cost FROM inventory_balances")
    before = db.execute(journals).one(), db.execute(stock).all()
    db.close()
    try:
        _alembic("downgrade", BEFORE, drop_counts="yes")
        assert db.scalar(text("SELECT to_regclass('stock_counts')")) is None
        assert (db.execute(journals).one(), db.execute(stock).all()) == before
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert db.scalar(text("SELECT count(*) FROM stock_counts")) == 0
    neg.check()


def test_downgrade_with_a_posted_count_keeps_stock_and_books(shop: Any) -> None:
    """The adjustment, its journal and the moves between batches belong to the stock."""
    take = Take(shop)
    db = take.db
    milk = take.tracked("MILK")
    take.buy_lots(milk, lot("A", "4", 30), lot("B", "6", 180), cost="10")
    take.start()
    take.enter(milk, *({"quantity": q, "batch": {"batch_id": take.batch_id(milk, n)}}
                       for n, q in (("A", "6"), ("B", "3"))))
    take.post()
    adjustment = take.adjustment()
    # Without the columns that later migrations add and their downgrade drops.
    kept = [text(f"SELECT to_jsonb(t) - 'drawer_session_id' FROM {t} t ORDER BY id") for t in (
        "journal_lines", "stock_movements", "stock_batch_entries", "inventory_balances",
        "stock_adjustments", "stock_adjustment_lines")]
    before = [db.execute(q).all() for q in kept]
    db.close()
    with pytest.raises(RuntimeError, match="lose 1 stock counts"):
        _alembic("downgrade", BEFORE)
    try:
        _alembic("downgrade", BEFORE, drop_counts="yes")
        assert [db.execute(q).all() for q in kept] == before
    finally:
        db.close()
        _alembic("upgrade", "head")
    take.check()
    assert take.lots(milk) == {"A": 6, "B": 3}
    # Without its count it is a normal adjustment, which can still be undone.
    take.undo_adjustment(adjustment)
    take.check()


def test_only_the_own_grants_are_taken_back(shop: Any) -> None:
    db = Neg(shop).db
    # As before phase 39: the manager had neither, an admin gave a viewer one of them.
    db.execute(
        text(
            "DELETE FROM role_permissions WHERE permission LIKE 'stock:count%' AND role_id = "
            "(SELECT id FROM roles WHERE code = 'branch_manager')"
        )
    )
    db.execute(
        text(
            "INSERT INTO role_permissions (role_id, permission) "
            "SELECT id, 'stock:count' FROM roles WHERE code IN ('viewer', 'branch_manager')"
        )
    )
    db.commit()
    before = {tuple(r) for r in db.execute(HELD)}
    db.close()
    try:
        _alembic("downgrade", BEFORE)
        assert {tuple(r) for r in db.execute(HELD)} == before
    finally:
        db.close()
        _alembic("upgrade", "head")
    added = {tuple(r) for r in db.execute(HELD)} - before
    assert added == {("branch_manager", "stock:count_approve")}
    db.close()
    try:
        _alembic("downgrade", BEFORE)
        assert {tuple(r) for r in db.execute(HELD)} == before
        actions = text(
            "SELECT action, details->>'permission' FROM audit_logs "
            "WHERE details->>'migration' = 'phase39_stock_counts' ORDER BY created_at"
        )
        assert [tuple(r) for r in db.execute(actions)] == [
            ("role.system_grant", "stock:count_approve"),
            ("role.system_revoke", "stock:count_approve"),
        ]
    finally:
        db.close()
        _alembic("upgrade", "head")
