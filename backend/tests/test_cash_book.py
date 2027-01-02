"""Cash book and bank book: totals, moves inside a group, what a row says, pages and branches."""

import csv
import io
import uuid
from datetime import date
from typing import Any

import pytest

from tests.cash_till import Person, Till, money, set_clock
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["shop"]  # fixture

DAY = date(2027, 1, 5)
TODAY = f"date_from={DAY}&date_to={DAY}"


@pytest.fixture()
def till(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> Till:
    set_clock(monkeypatch, DAY, "11:00")
    return Till(shop)


def book(who: Person, query: str, **kw: Any) -> Any:
    return who.ok("GET", f"/cash-book/entries?{query}", **kw)


def figures(row: Any) -> list[int]:
    return [int(money(row[k])) for k in ("opening", "money_in", "money_out", "closing")]


def overview(who: Person, query: str = TODAY, **kw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    out = who.ok("GET", f"/cash-book?{query}", **kw)
    return {a["code"]: a for a in out["accounts"]}, {g["group"]: g for g in out["groups"]}


def test_a_day_with_a_drawer_a_wallet_and_an_expense(till: Till) -> None:
    wallet = till.wallet(charge="0")
    drawer = till.cashier.open("2000")
    sale = till.cashier.sell("500")
    till.cashier.sell("300", "bkash", reference_number="TRX77")
    till.cashier.ok("POST", "/expenses", till.cashier.expense(till.drawer, "120"))
    till.cashier.close(drawer, "2375")  # 5 short

    accounts, groups = overview(till.admin)
    assert figures(accounts["1000"]) == [10000, 2375, 2000, 10375]
    assert figures(accounts["1000-HO-C1"])[0::3] == [0, 0]
    assert accounts["1000-HO-C1"]["drawer_branch"] == "HO"
    assert figures(accounts["1020"]) == [0, 300, 0, 300]
    assert [accounts[c]["group"] for c in ("1000", "1000-HO-C1", "1020", "1010")] == [
        "cash", "cash", "wallet", "bank",
    ]
    # All cash: change money and closing only moved it; the 5 that are missing are gone.
    assert figures(groups["cash"]) == [10000, 500, 125, 10375]

    cash = book(till.admin, f"group=cash&{TODAY}")
    assert figures(cash) == figures(groups["cash"])
    assert cash["left_out"] == 1 and cash["total"] == 3
    sold, tea, short = cash["entries"]
    assert sold["source_type"] == "customer_payment"
    assert sold["bills"] == [sale["invoice"]["invoice_number"]]
    assert (sold["party"], sold["made_by"]) == ("Walk-in Customer", sale_maker(till))
    assert tea["party"] == "Tea stall" and money(tea["money_out"]) == 120
    assert short["source_type"] == "drawer_session" and money(short["money_out"]) == 5
    assert [int(money(e["balance"])) for e in cash["entries"]] == [10500, 10380, 10375]
    assert {k["source_type"] for k in cash["kinds"]} == {
        "customer_payment", "expense", "drawer_session",
    }

    paid = book(till.admin, f"account_id={wallet}&{TODAY}")
    assert [e["reference"] for e in paid["entries"]] == ["TRX77"]
    assert paid["group"] == "wallet" and paid["code"] == "1020"
    # One account alone shows its moves: change money out, counted cash in.
    safe = book(till.admin, f"account_id={till.safe}&{TODAY}")
    assert [int(money(e["money_in"]) - money(e["money_out"])) for e in safe["entries"]] == [
        -2000, 2375,
    ]
    till.check()


def sale_maker(till: Till) -> str:
    return str(till.cashier.ok("GET", "/auth/me")["user"]["full_name"])


def test_every_book_ends_at_the_balance_of_the_account(till: Till) -> None:
    till.put_in_safe("250", "2026-12-30")
    move = till.put_in_safe("40", str(DAY))
    till.admin.ok(
        "POST", f"/banking/transactions/{move['id']}/reverse", {"reason": "typed twice"}
    )
    for query in ("", "date_from=2026-12-29", f"date_from=2026-03-01&date_to={DAY}"):
        accounts, _ = overview(till.admin, query, branch="all")
        for code in ("1000", "1010"):
            assert money(accounts[code]["closing"]) == till.balance(accounts[code]["account_id"])
    undone = book(till.admin, f"account_id={till.safe}&{TODAY}")
    assert [e["undoes"] for e in undone["entries"]] == [None, "bank_transaction"]
    # Two days with entries in the range, none for the days between.
    days = book(till.admin, f"account_id={till.safe}&date_from=2026-12-29&date_to={DAY}")["days"]
    assert [d["day"] for d in days] == ["2026-12-30", str(DAY)]
    assert [int(money(d["balance"])) for d in days] == [10250, 10250]


def test_without_dates_it_is_the_shop_day(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    set_clock(monkeypatch, date(2027, 1, 6), "02:00")  # still the evening of the 5th
    out = till.admin.ok("GET", "/cash-book")
    assert {out["today"], out["date_from"], out["date_to"]} == {str(DAY)}


def test_pages_keep_the_running_balance(till: Till) -> None:
    for amount in ("1", "2", "3", "4", "5"):
        till.put_in_safe(amount, str(DAY))
    whole = book(till.admin, f"group=cash&{TODAY}")
    parts = [book(till.admin, f"group=cash&{TODAY}&page_size=2&page={n}") for n in (1, 2, 3, 4)]
    assert [len(p["entries"]) for p in parts] == [2, 2, 1, 0]
    assert [e for p in parts for e in p["entries"]] == whole["entries"]
    assert all(p["total"] == 5 and figures(p) == figures(whole) for p in parts)
    assert int(money(whole["entries"][-1]["balance"])) == 10015


def test_csv_has_every_entry(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.reports.cash_book.PORTION", 2)
    for _ in range(3):
        till.put_in_safe("10", str(DAY))
    res = till.admin.send("GET", f"/cash-book/csv?account_id={till.safe}&{TODAY}")
    assert res.status_code == 200 and "book_1000_" in res.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(res.text.lstrip("\ufeff"))))
    assert [r["what"] for r in rows] == [
        "opening balance", *["bank_transaction"] * 3, "closing balance",
    ]
    assert [r["branch"] for r in rows[1:-1]] == ["HO"] * 3
    assert all(r["note"] for r in rows[1:-1])
    assert money(rows[-1]["money_in"]) == 30 and money(rows[-1]["balance"]) == 10030


def test_refused_requests(till: Till) -> None:
    admin = till.admin
    admin.fails(422, "GET", "/cash-book/entries")
    admin.fails(422, "GET", f"/cash-book/entries?group=cash&account_id={till.safe}")
    admin.fails(422, "GET", "/cash-book?date_from=2027-01-02&date_to=2027-01-01")
    admin.fails(422, "GET", "/cash-book?date_from=2025-01-01&date_to=2027-01-01")
    admin.fails(404, "GET", f"/cash-book/entries?account_id={uuid.uuid4()}")
    # Not a money account.
    admin.fails(404, "GET", f"/cash-book/entries?account_id={till.owner}")
    for url in ("/cash-book", "/cash-book/entries?group=cash", "/cash-book/csv?group=cash"):
        till.cashier.fails(403, "GET", url)
    for role in ("branch_manager", "accountant"):
        Person(till, f"y_{role}", role).ok("GET", "/cash-book")


def test_branches_see_only_their_own_money(till: Till) -> None:
    admin = till.admin
    assert admin.ok("GET", "/cash-book")["whole_company"] is True  # the only branch
    b2 = admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    admin.ok(
        "POST", "/banking/transactions",
        {
            "transaction_type": "deposit", "bank_account_id": till.bank,
            "offset_account_id": till.owner, "amount": "700", "transaction_date": str(DAY),
        },
        branch=b2,
    )
    here, _ = overview(admin)
    there, groups = overview(admin, branch=b2)
    both, _ = overview(admin, branch="all")
    assert figures(here["1010"]) == [0, 0, 0, 0]
    assert figures(there["1010"]) == figures(both["1010"]) == [0, 700, 0, 700]
    # The drawer and the safe of the other branch are not listed.
    assert "1000-HO-C1" not in there and "1000" not in there and "cash" not in groups
    admin.fails(404, "GET", f"/cash-book/entries?account_id={till.drawer}", branch=b2)
    assert admin.ok("GET", "/cash-book", branch="all")["whole_company"] is True
    assert admin.ok("GET", "/cash-book", branch=b2)["whole_company"] is False
    entry = book(admin, f"account_id={till.bank}&{TODAY}", branch="all")["entries"][0]
    assert entry["branch_code"] == "B2"
    assert book(admin, f"account_id={till.bank}&{TODAY}")["entries"] == []
    manager = Person(till, "salma", "branch_manager")
    manager.fails(403, "GET", "/cash-book", branch=b2)
