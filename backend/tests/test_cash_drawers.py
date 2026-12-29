"""Counters and cash drawers: the worked day of the plan, blind counting, moves, reopening."""

import json
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, text

from app.domain.pricing import business_today
from app.models.accounting import Account, JournalEntry
from app.models.cash import Counter, DrawerSession, PaymentMode
from app.models.settings import AuditLog
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.cash_till import Person, Till, money, set_clock
from tests.conftest import set_role_permissions
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["shop"]  # fixture


@pytest.fixture()
def till(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> Till:
    # At noon the shop day is the date, also when the tests run after midnight.
    set_clock(monkeypatch, business_today(), "12:00")
    return Till(shop)


def test_the_worked_day(till: Till) -> None:
    """Section 4 of the plan, to the last paisa."""
    wallet = till.wallet()
    cashier = till.cashier
    drawer = cashier.open("2000")
    assert drawer["business_date"] == business_today().isoformat()
    assert till.balance(till.drawer) == 2000 and till.balance(till.safe) == 8000

    sold = cashier.sell("500", amount_tendered="1000")
    assert money(sold["change_due"]) == 500
    assert sold["payment"]["deposit_account_id"] == till.drawer
    paid = cashier.sell("400", "bkash", reference_number="9ab c1")["payment"]
    assert money(paid["charge_amount"]) == Decimal("7.40")
    assert till.lines(paid["journal_entry_id"]) == {
        "1020": Decimal("392.60"), "6110": Decimal("7.40"), "1100": -400,
    }
    tea = cashier.ok("POST", "/expenses", cashier.expense(till.drawer, "150"))
    cashier.move(drawer, "to_safe", "300")
    assert till.balance(till.drawer) == 2050
    till.check()

    closed = cashier.close(drawer, "2040", note="Gave too much change")
    assert [money(closed[k]) for k in ("expected_cash", "counted_cash", "difference")] == [
        2050, 2040, -10,
    ]
    session = till.session(drawer)
    assert till.lines(session.closing_journal_entry_id) == {
        "1000": 2040, "6400": 10, "1000-HO-C1": -2050,
    }
    entry = till.db.get(JournalEntry, session.closing_journal_entry_id)
    assert entry is not None and entry.source_type == "drawer_session"
    assert till.balance(till.drawer) == 0
    assert till.balance(till.safe) == 10340
    assert till.balance(wallet) == Decimal("392.60")
    assert till.balance(till.account("6110")) == Decimal("7.40")
    assert till.balance(till.account("6000")) == 150
    assert till.balance(till.account("6400")) == 10
    assert till.balance(till.account("4000")) == 900
    assert tea["total_amount"]
    till.check()

    # The manager sees where the cash came from; the methods include bKash.
    seen = till.admin.ok("GET", f"/drawer-sessions/{drawer['id']}")
    assert {f["kind"]: money(f["amount"]) for f in seen["flows"]} == {
        "customer_payment": 500, "expense": -150, "bank_transaction": -300,
    }
    assert {m["name"]: money(m["amount"]) for m in seen["methods"]} == {"Cash": 500, "bKash": 400}


def test_over_empty_and_four_decimals(till: Till) -> None:
    cashier = till.cashier
    first = cashier.open("100")
    over = cashier.close(first, "112.50")
    assert money(over["difference"]) == Decimal("12.50")
    assert till.balance(till.account("6400")) == Decimal("-12.50")

    empty = cashier.open("0")
    done = cashier.close(empty, "0")
    assert money(done["difference"]) == 0
    row = till.session(empty)
    assert row.opening_journal_entry_id is None and row.closing_journal_entry_id is None

    # Weighed goods: the sale is 41.0410, the customer pays 41.04.
    weighed = cashier.open("0")
    sale = cashier.sell("41.0410", amount_tendered="50")
    assert money(sale["change_due"]) == Decimal("8.96")
    done = cashier.close(weighed, "41.04")
    assert money(done["expected_cash"]) == Decimal("41.0410")
    assert money(done["difference"]) == Decimal("-0.0010")
    assert till.balance(till.drawer) == 0
    till.check()


def test_notes_and_coins(till: Till) -> None:
    drawer = till.cashier.open("0")
    url = f"/drawer-sessions/{drawer['id']}/close"
    for notes in ({"1000": "1"}, {"3": "100"}, {"100": "1.5", "50": "1"}, {"100": "-1"}):
        till.cashier.fails(422, "POST", url, {"counted_cash": "200", "denominations": notes})
    notes = {"100": "1", "50": "2", "other": "0.50", "20": "0"}
    done = till.cashier.close(drawer, "200.50", denominations=notes)
    assert done["denominations"] == {"100": "1", "50": "2", "other": "0.50"}


def _numbers(value: Any) -> list[str]:
    return [str(value)] if not isinstance(value, dict | list) else [
        n for v in (value.values() if isinstance(value, dict) else value) for n in _numbers(v)
    ]


def test_the_cashier_counts_before_seeing_the_amount(till: Till) -> None:
    cashier = till.cashier
    drawer = cashier.open("2000")
    cashier.sell("501")
    url = f"/drawer-sessions/{drawer['id']}"
    answers = [
        drawer,
        cashier.ok("GET", url),
        cashier.ok("GET", "/drawer-sessions/current"),
        cashier.ok("GET", "/drawer-sessions"),
        cashier.ok("GET", "/counters"),
        cashier.move(drawer, "from_safe", "7"),
    ]
    for answer in answers:
        assert "2501" not in json.dumps(answer) and "2508" not in json.dumps(answer)
    assert answers[1]["expected_cash"] is None
    assert answers[1]["flows"] is None and answers[1]["methods"] is None
    # Taking out too much is refused without telling how much there is.
    body = {"direction": "to_safe", "amount": "9000"}
    assert cashier.fails(409, "POST", f"{url}/cash-moves", body) == "drawer_short"
    assert "250" not in till.message
    # The manager sees it all the time.
    assert money(till.admin.ok("GET", url)["expected_cash"]) == 2508
    # The first count is final.
    assert money(cashier.close(drawer, "1")["difference"]) == -2507
    assert cashier.fails(409, "POST", f"{url}/close", {"counted_cash": "2508"}) == "drawer_closed"


def test_one_drawer_per_counter_and_person(till: Till) -> None:
    first = till.cashier.open("10")
    other = Person(till, "karim", "cashier")
    body = {"counter_id": till.counter, "opening_float": "0"}
    assert other.fails(409, "POST", "/drawer-sessions", body) == "counter_open"
    assert "Rina" in till.message
    second = till.admin.ok("POST", "/counters", {"code": "C2", "name": "Back"})
    body["counter_id"] = second["id"]
    assert till.cashier.fails(409, "POST", "/drawer-sessions", body) == "drawer_open"
    mine = other.open("5", counter=second["id"])
    # Another cashier's drawer reads like no drawer at all; the manager may close it.
    url = f"/drawer-sessions/{first['id']}"
    other.fails(404, "GET", url)
    other.fails(404, "POST", f"{url}/close", {"counted_cash": "10"})
    other.fails(404, "POST", f"{url}/cash-moves", {"direction": "to_safe", "amount": "1"})
    assert [s["id"] for s in other.ok("GET", "/drawer-sessions")["sessions"]] == [mine["id"]]
    assert len(till.admin.ok("GET", "/drawer-sessions")["sessions"]) == 2
    till.admin.close(first, "10")
    till.check()


def test_replays_answer_the_same_and_need_a_key(till: Till) -> None:
    cashier, admin = till.cashier, till.admin
    body: dict[str, Any] = {"counter_id": till.counter, "opening_float": "100"}
    first = cashier.ok("POST", "/drawer-sessions", body, key="open")
    assert cashier.ok("POST", "/drawer-sessions", body, key="open") == first
    cashier.fails(409, "POST", "/drawer-sessions", {**body, "opening_float": "1"}, key="open")
    url = f"/drawer-sessions/{first['id']}"
    move = {"direction": "to_safe", "amount": "40"}
    assert cashier.ok("POST", f"{url}/cash-moves", move, key="m") == cashier.ok(
        "POST", f"{url}/cash-moves", move, key="m"
    )
    assert till.balance(till.drawer) == 60
    count = {"counted_cash": "60"}
    assert cashier.ok("POST", f"{url}/close", count, key="c") == cashier.ok(
        "POST", f"{url}/close", count, key="c"
    )
    why = {"reason": "Counted wrong"}
    assert admin.ok("POST", f"{url}/reopen", why, key="r") == admin.ok(
        "POST", f"{url}/reopen", why, key="r"
    )
    assert till.session(first).status == "open"
    assert till.balance(till.safe) == 9940
    for path, data in (
        ("/drawer-sessions", body), (f"{url}/cash-moves", move), (f"{url}/close", count),
        (f"{url}/reopen", why),
    ):
        res = admin.http.post(f"/api{path}", json=data)
        assert res.status_code == 422 and "Idempotency-Key" in res.text
    till.check()


def test_reopen_to_correct(till: Till) -> None:
    cashier, admin = till.cashier, till.admin
    drawer = cashier.open("100")
    url = f"/drawer-sessions/{drawer['id']}"
    cashier.fails(403, "POST", f"{url}/reopen", {"reason": "please"})
    admin.fails(409, "POST", f"{url}/reopen", {"reason": "is open"})
    cashier.close(drawer, "90", note="?")
    admin.fails(422, "POST", f"{url}/reopen", {"reason": "x"})
    again = admin.ok("POST", f"{url}/reopen", {"reason": "10 were under the tray"})
    assert again["status"] == "open" and again["counted_cash"] is None
    assert till.balance(till.drawer) == 100 and till.balance(till.account("6400")) == 0
    assert money(cashier.close(drawer, "100")["difference"]) == 0
    assert till.balance(till.safe) == 10000
    log = till.db.scalars(select(AuditLog).where(AuditLog.action == "drawer.reopen")).one()
    assert log.details["counted_cash"] == "90.0000" and "tray" in log.details["reason"]
    # The opener is busy, or the counter is.
    cashier.open("1")
    assert admin.fails(409, "POST", f"{url}/reopen", {"reason": "once more"}) == "counter_open"
    second = admin.ok("POST", "/counters", {"code": "C2", "name": "Back"})
    cashier.close(cashier.ok("GET", "/drawer-sessions/current")["session"], "1")
    cashier.open("1", counter=second["id"])
    assert admin.fails(409, "POST", f"{url}/reopen", {"reason": "once more"}) == "drawer_open"
    till.check()


def test_the_change_money_cannot_be_reversed(till: Till) -> None:
    drawer = till.cashier.open("100")
    listed = till.admin.ok("GET", f"/banking/transactions?bank_account_id={till.drawer}")
    url = f"/banking/transactions/{listed[0]['id']}/reverse"
    assert "Count and close" in till.admin.fails(409, "POST", url, {"reason": "wrong amount"})
    moved = till.cashier.move(drawer, "to_safe", "30")
    listed = till.admin.ok("GET", f"/banking/transactions?bank_account_id={till.drawer}")
    move = next(t for t in listed if t["transaction_number"] == moved["transaction_number"])
    till.admin.ok("POST", f"/banking/transactions/{move['id']}/reverse", {"reason": "not moved"})
    assert till.balance(till.drawer) == 100
    # After closing, both sides of such a move are in the safe.
    moved = till.cashier.move(drawer, "to_safe", "30")
    till.cashier.close(drawer, "70")
    listed = till.admin.ok("GET", f"/banking/transactions?bank_account_id={till.drawer}")
    move = next(t for t in listed if t["transaction_number"] == moved["transaction_number"])
    url = f"/banking/transactions/{move['id']}/reverse"
    assert till.admin.fails(409, "POST", url, {"reason": "too late"}) == "drawer_closed"
    assert "Reopen the drawer" in till.message
    till.check()


# --------------------------------------------------------------------------------- counters


def test_counters_need_a_safe_and_get_their_own_account(shop: Shop) -> None:
    db = shop.db
    till = Till.__new__(Till)
    till.shop, till.db, till.message = shop, db, ""
    admin = Person(till, "boss", "super_admin")
    body = {"code": "a-1", "name": "Front"}
    admin.fails(422, "POST", "/counters", body)
    body["code"] = "a1"
    assert admin.fails(409, "POST", "/counters", body) == "safe_missing"
    listed = admin.ok("GET", "/counters")
    cash = till.account("1000")
    # 1000 is only suggested.
    assert listed["safe"] is None and listed["suggested_safe"]["account_id"] == cash
    assert db.scalar(text("SELECT count(*) FROM branches WHERE safe_account_id IS NOT NULL")) == 0
    for wrong in (till.account("1100"), till.account("6000")):
        admin.fails(422, "PUT", "/counters/safe-account", {"account_id": wrong})
    admin.ok("PUT", "/counters/safe-account", {"account_id": cash})
    made = admin.ok("POST", "/counters", {**body, "default_float": "500"})
    assert made["code"] == "A1" and made["cash_account_code"] == "1000-HO-A1"
    account = db.scalars(select(Account).where(Account.code == "1000-HO-A1")).one()
    assert account.is_system and account.account_subtype == "cash_bank"
    admin.fails(409, "POST", "/counters", body)
    drawer = str(account.id)
    admin.fails(409, "DELETE", f"/accounting/accounts/{drawer}")
    admin.fails(409, "PATCH", f"/accounting/accounts/{drawer}", {"is_active": False})
    admin.fails(422, "PUT", "/counters/safe-account", {"account_id": drawer})
    admin.fails(422, "PATCH", "/settings", {"default_bank_account_id": drawer})
    accounts = {a["code"]: a["counter_id"] for a in admin.ok("GET", "/accounting/accounts")}
    assert accounts["1000-HO-A1"] == made["id"] and accounts["1000"] is None
    admin.ok("PATCH", f"/counters/{made['id']}", {"name": "Main", "is_active": False})
    assert admin.ok("GET", "/counters")["counters"] == []
    kept = admin.ok("GET", "/counters?include_inactive=true")["counters"]
    assert [c["name"] for c in kept] == ["Main"]
    db.expire_all()
    renamed = db.get(Account, account.id)
    assert renamed is not None and renamed.name == "Cash drawer Main (HO)"


def test_rights_and_other_branches(till: Till) -> None:
    admin, cashier = till.admin, till.cashier
    b2 = admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    manager = Person(till, "salma", "branch_manager")
    cashier.fails(403, "POST", "/counters", {"code": "C9", "name": "x"})
    cashier.fails(403, "GET", "/branch-days")
    manager.ok("POST", "/counters", {"code": "C9", "name": "Ninth"})
    # Choosing the safe needs an accounting right as well.
    manager.fails(403, "PUT", "/counters/safe-account", {"account_id": till.bank})
    manager.fails(403, "PATCH", f"/payment-modes/{till.mode('card')}", {"name": "Card"})
    for role in ("accountant", "warehouse_keeper", "viewer"):
        person = Person(till, f"x_{role}", role)
        person.fails(403, "GET", "/counters")
        person.fails(403, "GET", "/drawer-sessions")

    admin.fails(404, "PATCH", f"/counters/{till.counter}", {"name": "No"}, branch=b2)
    admin.fails(
        404, "POST", "/drawer-sessions", {"counter_id": till.counter, "opening_float": "0"},
        branch=b2,
    )
    drawer = cashier.open("10")
    admin.fails(404, "GET", f"/drawer-sessions/{drawer['id']}", branch=b2)
    admin.fails(
        404, "POST", f"/drawer-sessions/{drawer['id']}/close", {"counted_cash": "10"}, branch=b2
    )
    assert admin.ok("GET", "/counters", branch=b2)["counters"] == []
    codes = [a["code"] for a in admin.ok("GET", "/banking/accounts", branch=b2)]
    assert "1000" in codes and "1000-HO-C1" not in codes
    # The manager closes a drawer of the branch.
    assert money(manager.close(drawer, "10")["difference"]) == 0


def test_blocked_while_a_drawer_is_open(till: Till) -> None:
    admin = till.admin
    b2 = admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    admin.ok("PUT", "/counters/safe-account", {"account_id": till.safe}, branch=b2)
    second = admin.ok("POST", "/counters", {"code": "C1", "name": "Front"}, branch=b2)
    drawer = admin.ok(
        "POST", "/drawer-sessions", {"counter_id": second["id"], "opening_float": "0"}, branch=b2
    )
    assert "C1" in admin.fails(409, "PATCH", f"/branches/{b2}", {"is_active": False})
    admin.fails(409, "PATCH", f"/counters/{second['id']}", {"is_active": False}, branch=b2)
    other = till.new_account("1030", "Other safe", "asset", "cash_bank")
    admin.fails(409, "PUT", "/counters/safe-account", {"account_id": other}, branch=b2)
    today = business_today()
    period = till.db.scalar(
        text("SELECT id FROM accounting_periods WHERE :d BETWEEN start_date AND end_date"),
        {"d": today},
    )
    close = f"/accounting/periods/{period}/close"
    assert "is still open" in admin.fails(409, "POST", close, {"reason": "month end"})
    admin.fails(422, "POST", "/banking/reconciliations", {
        "bank_account_id": second["cash_account_id"], "statement_ending_balance": "0",
        "statement_date": today.isoformat(),
    })
    admin.ok(
        "POST", f"/drawer-sessions/{drawer['id']}/close", {"counted_cash": "0"}, branch=b2
    )
    admin.ok("PATCH", f"/branches/{b2}", {"is_active": False})
    admin.ok("POST", close, {"reason": "month end"})
    # The safe and the account of a payment method stay active.
    admin.ok("PUT", "/counters/safe-account", {"account_id": other})
    admin.fails(409, "PATCH", f"/accounting/accounts/{other}", {"is_active": False})
    admin.fails(409, "DELETE", f"/accounting/accounts/{other}")
    wallet = till.wallet()
    admin.fails(409, "PATCH", f"/accounting/accounts/{wallet}", {"is_active": False})
    admin.fails(409, "PUT", "/counters/safe-account", {"account_id": wallet})


def test_a_shop_without_counters_sells_as_before(shop: Shop) -> None:
    item = shop.item("WRAP", item_type="service", selling_price="100")
    line = {"item_id": item, "quantity": "1", "unit_price": "100"}
    sold = shop.ok("/api/sales/quick-sale", {"payment_method": "cash", "lines": [line]})
    assert sold["payment"]["deposit_account_code"] == "1000"
    assert sold["payment"]["payment_mode_id"] is None
    assert sold["payment"]["drawer_session_id"] is None
    assert shop.db.scalar(select(func.count(Counter.id))) == 0
    assert shop.db.scalar(select(func.count(DrawerSession.id))) == 0


def test_seeds_never_take_an_account_of_the_user(shop: Shop) -> None:
    db = shop.db
    db.execute(text(
        "UPDATE system_settings SET default_payment_charge_account_id = NULL, "
        "default_cash_over_short_account_id = NULL"
    ))
    db.execute(text("DELETE FROM accounts WHERE code = '6400'"))
    db.execute(text("DELETE FROM payment_modes WHERE code <> 'cash'"))
    # An account the user made with this code before the update.
    db.execute(text("UPDATE accounts SET is_system = false WHERE code = '6110'"))
    db.commit()
    bootstrap_accounting_defaults(db)
    row = db.execute(text(
        "SELECT default_payment_charge_account_id, default_cash_over_short_account_id "
        "FROM system_settings"
    )).one()
    assert row[0] is None and row[1] is not None
    modes = db.scalars(select(PaymentMode).order_by(PaymentMode.sort_order)).all()
    assert [m.code for m in modes] == ["cash", "card", "bank", "bkash", "nagad", "rocket"]
    assert [m.code for m in modes if m.is_active] == ["cash"]
    assert all(m.settlement_account_id is None for m in modes)


def test_without_the_right_to_open(till: Till) -> None:
    set_role_permissions(till.db, "cashier", remove={"pos:open_drawer", "pos:close_drawer"})
    till.cashier.fails(
        403, "POST", "/drawer-sessions", {"counter_id": till.counter, "opening_float": "0"}
    )
    till.cashier.fails(403, "GET", "/drawer-sessions/current")
