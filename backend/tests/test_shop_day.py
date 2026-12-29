"""Sales after midnight, the time the shop day ends, and the day close of a branch."""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy import select

from app.models.cash import BranchDayClosing
from app.models.settings import AuditLog, SystemSetting
from app.services.cash_guard import shop_day
from tests.cash_till import Person, Till, money, set_clock
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["shop"]  # fixture
DAY, NEXT, THIRD = date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 12)


@pytest.fixture()
def till(shop: Shop) -> Till:
    return Till(shop)


def _close_day(till: Till, day: date, counted: str, **extra: Any) -> Any:
    body = {"safe_counted": counted, **extra}
    return till.admin.ok("POST", f"/branch-days/{day}/close", body)


# ------------------------------------------------------------------------- after midnight


@pytest.mark.parametrize(
    ("utc_hour", "utc_minute", "expected"),
    # A server in UTC: 18:30 UTC is 00:30 in Dhaka.
    [(17, 59, DAY), (18, 30, DAY), (23, 59, DAY)],
)
def test_the_day_does_not_follow_the_server(
    till: Till, utc_hour: int, utc_minute: int, expected: date
) -> None:
    now = datetime(DAY.year, DAY.month, DAY.day, utc_hour, utc_minute, tzinfo=UTC)
    assert shop_day(till.db, now) == expected
    # 06:00 in Dhaka is 00:00 UTC of the next day.
    assert shop_day(till.db, datetime(2026, 12, 11, 0, 0, tzinfo=UTC)) == NEXT


def test_sales_after_midnight_count_for_the_day_before(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    cashier = till.cashier
    set_clock(monkeypatch, DAY, "20:00")
    drawer = cashier.open("100")
    for day, clock in ((DAY, "23:59"), (NEXT, "00:30"), (NEXT, "05:59")):
        set_clock(monkeypatch, day, clock)
        sold = cashier.sell("50")
        assert sold["invoice"]["invoice_date"] == sold["payment"]["payment_date"] == str(DAY)
        assert till.journal_date(sold["payment"]["journal_entry_id"]) == DAY
    spent = cashier.ok("POST", "/expenses", cashier.expense(till.drawer, "5"))
    assert spent["expense_date"] == str(DAY)

    set_clock(monkeypatch, NEXT, "06:00")
    assert cashier.ok("GET", "/drawer-sessions/current")["session"]["is_day_over"] is True
    over = "drawer_day_over"
    assert cashier.fails(409, "POST", "/sales/quick-sale", cashier.sale("50")) == over
    assert cashier.fails(
        409, "POST", "/expenses", cashier.expense(till.drawer, "5", expense_date=str(DAY))
    ) == over
    move = f"/drawer-sessions/{drawer['id']}/cash-moves"
    body = {"direction": "from_safe", "amount": "5"}
    assert cashier.fails(409, "POST", move, body) == over
    # Emptying, correcting and closing stay possible.
    cashier.move(drawer, "to_safe", "50")
    till.admin.ok("POST", f"/sales/payments/{sold['payment']['id']}/reverse", {"reason": "Typo"})
    closed = cashier.close(drawer, "145")
    assert closed["business_date"] == str(DAY) and money(closed["difference"]) == 0
    assert cashier.open("0")["business_date"] == str(NEXT)
    till.check()


def test_opening_after_midnight(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    """The day before, unless its cash was already counted: then the new date."""
    set_clock(monkeypatch, NEXT, "01:00")
    drawer = till.cashier.open("0")
    assert drawer["business_date"] == str(DAY)
    till.cashier.close(drawer, "0")
    _close_day(till, DAY, "10000")
    drawer = till.cashier.open("0")
    assert drawer["business_date"] == str(NEXT)
    till.cashier.sell("10")
    # Nothing is over at six: this drawer belongs to the day that starts then.
    set_clock(monkeypatch, NEXT, "06:00")
    till.cashier.sell("10")
    till.cashier.close(drawer, "20")
    _close_day(till, NEXT, "10020")
    refused = till.cashier.fails(
        409, "POST", "/drawer-sessions", {"counter_id": till.counter, "opening_float": "0"}
    )
    assert refused == "day_closed"
    till.check()


@pytest.mark.parametrize(
    ("ends_at", "last", "over"), [("00:00", "23:59", "00:00"), ("03:00", "02:59", "03:00")]
)
def test_the_time_is_a_setting(
    till: Till, monkeypatch: pytest.MonkeyPatch, ends_at: str, last: str, over: str
) -> None:
    set_clock(monkeypatch, DAY, "20:00")
    till.cashier.open("0")
    # Counts at once, also for a drawer that is open.
    till.admin.ok("PUT", "/settings/shop-day", {"shop_day_ends_at": ends_at})
    set_clock(monkeypatch, DAY if last == "23:59" else NEXT, last)
    till.cashier.sell("10")
    set_clock(monkeypatch, NEXT, over)
    assert (
        till.cashier.fails(409, "POST", "/sales/quick-sale", till.cashier.sale("10"))
        == "drawer_day_over"
    )
    till.admin.ok("PUT", "/settings/shop-day", {"shop_day_ends_at": "06:00"})
    till.cashier.sell("10")


def test_only_the_super_admin_changes_the_time(till: Till) -> None:
    url, body = "/settings/shop-day", {"shop_day_ends_at": "05:00"}
    for name, role in (("own", "owner_admin"), ("man", "branch_manager"), ("acc", "accountant")):
        Person(till, name, role).fails(403, "PUT", url, body)
    till.cashier.fails(403, "PUT", url, body)
    for wrong in ("12:01", "23:00", "05:00:30", "24:00", "", None, "05:00+06:00"):
        till.admin.fails(422, "PUT", url, {"shop_day_ends_at": wrong})
    # The general settings request does not know the field.
    till.admin.send("PATCH", "/settings", {"shop_day_ends_at": "09:00"})
    assert till.db.scalar(select(SystemSetting.shop_day_ends_at)).hour == 6
    assert till.admin.ok("PUT", url, body)["shop_day_ends_at"] == "05:00:00"
    till.admin.ok("PUT", url, body)
    logs = till.db.scalars(select(AuditLog).where(AuditLog.action == "settings.shop_day")).all()
    assert [log.details for log in logs] == [{"from": "06:00", "to": "05:00"}]


# ------------------------------------------------------------------------------ day close


def test_day_close(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, DAY, "20:00")
    admin, url = till.admin, f"/branch-days/{DAY}"
    till.wallet()
    drawer = till.cashier.open("1000")
    till.cashier.sell("500")
    till.cashier.sell("400", "bkash", reference_number="T1")
    seen = admin.ok("GET", url)
    assert "Close the cash drawer of counter C1" in seen["blockers"][0]
    assert money(seen["safe_expected"]) == 9000
    admin.fails(409, "POST", f"{url}/close", {"safe_counted": "9000"})
    till.cashier.close(drawer, "1498")

    seen = admin.ok("GET", url)
    assert seen["blockers"] == [] and money(seen["safe_expected"]) == 10498
    assert {m["name"]: money(m["amount"]) for m in seen["methods"]} == {"Cash": 500, "bKash": 400}
    # The drawer was 2 short, so the manager has to say something about it.
    body = {"safe_counted": "10498"}
    assert admin.fails(422, "POST", f"{url}/close", body) == "note_required"
    key = "day-key"
    body["note"] = "Wrong change"
    done = admin.ok("POST", f"{url}/close", body, key=key)
    assert admin.ok("POST", f"{url}/close", body, key=key) == done
    assert till.db.query(BranchDayClosing).count() == 1
    assert done["is_latest"] and money(done["difference"]) == 0
    assert done["totals"]["drawers"][0]["difference"] == "-2.0000"
    admin.fails(409, "POST", f"{url}/close", {"safe_counted": "1"})
    # A difference of the safe is written down, not posted.
    before = till.balance(till.safe)
    set_clock(monkeypatch, NEXT, "20:00")
    later = _close_day(till, NEXT, "10400", note="Counted twice")
    assert money(later["difference"]) == -98 and till.balance(till.safe) == before
    till.check()


def test_days_are_closed_in_order(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    admin = till.admin
    for day in (DAY, NEXT):
        set_clock(monkeypatch, day, "20:00")
        till.cashier.close(till.cashier.open("0"), "0")
    body = {"safe_counted": "10000"}
    assert "not started" in admin.fails(409, "POST", f"/branch-days/{THIRD}/close", body)
    assert f"{DAY} first" in admin.fails(409, "POST", f"/branch-days/{NEXT}/close", body)
    _close_day(till, DAY, "10000")
    _close_day(till, NEXT, "10000")
    assert "later day" in admin.fails(409, "POST", "/branch-days/2026-12-09/close", body)

    reason = {"reason": "Forgot an expense"}
    assert "latest" in admin.fails(409, "POST", f"/branch-days/{DAY}/reopen", reason)
    admin.fails(404, "POST", f"/branch-days/{THIRD}/reopen", reason)
    admin.fails(422, "POST", f"/branch-days/{NEXT}/reopen", {"reason": " "})
    drawer = admin.ok("GET", f"/branch-days/{NEXT}")["sessions"][0]
    again = f"/drawer-sessions/{drawer['id']}/reopen"
    assert admin.fails(409, "POST", again, reason) == "day_closed"
    admin.ok("POST", f"/branch-days/{NEXT}/reopen", reason)
    admin.fails(409, "POST", f"/branch-days/{NEXT}/reopen", reason)
    admin.ok("POST", again, reason)
    admin.fails(409, "POST", f"/branch-days/{NEXT}/close", body)
    admin.close(drawer, "0")
    # A reopened day blocks the days after it.
    set_clock(monkeypatch, THIRD, "20:00")
    assert f"{NEXT} first" in admin.fails(409, "POST", f"/branch-days/{THIRD}/close", body)
    _close_day(till, NEXT, "10000")
    days = admin.ok("GET", "/branch-days")
    assert [(d["business_date"], d["is_latest"]) for d in days] == [
        (str(NEXT), True), (str(DAY), False),
    ]
    till.check()


def test_who_may_close_and_reopen_a_day(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, DAY, "20:00")
    url, body = f"/branch-days/{DAY}", {"safe_counted": "10000"}
    manager = Person(till, "boss2", "branch_manager")
    till.cashier.fails(403, "GET", url)
    till.cashier.fails(403, "GET", "/branch-days")
    till.cashier.fails(403, "POST", f"{url}/close", body)
    manager.ok("POST", f"{url}/close", body)
    manager.fails(403, "POST", f"{url}/reopen", {"reason": "My mistake"})
    b2 = till.admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    assert manager.send("GET", url, branch=b2).status_code in (403, 404)
    assert till.admin.ok("GET", "/branch-days", branch=b2) == []
    assert till.admin.ok("GET", url, branch=b2)["closing"] is None
    res = till.admin.http.post(f"/api{url}/reopen", json={"reason": "No key"})
    assert res.status_code == 422
    till.admin.ok("POST", f"{url}/reopen", {"reason": "Mistake"})
