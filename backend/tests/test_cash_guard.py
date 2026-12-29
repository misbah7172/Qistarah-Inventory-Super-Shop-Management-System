"""What an open drawer, a closed drawer and a closed day allow, for every screen that moves cash."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.domain.pricing import business_today
from tests.cash_till import Person, Till, money, set_clock
from tests.conftest import set_role_permissions
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["shop"]  # fixture
TODAY = business_today().isoformat()


@pytest.fixture()
def till(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> Till:
    # At noon the shop day is the date, also when the tests run after midnight.
    set_clock(monkeypatch, business_today(), "12:00")
    return Till(shop)


def _invoice(till: Till, amount: str = "100") -> Any:
    return till.shop.invoice({"item_id": till.item, "quantity": "1", "unit_price": amount})


def _bill(till: Till, amount: str = "100") -> Any:
    return till.shop.bill(
        {"account_id": till.account("6000"), "description": "Rent", "quantity": "1",
         "unit_price": amount}
    )


def _payment(till: Till, invoice: Any, **extra: Any) -> dict[str, Any]:
    return {
        "customer_id": till.shop.customer,
        "allocations": [{"invoice_id": invoice["id"], "amount_applied": invoice["total"]}],
        **extra,
    }


def _documents(till: Till, account: str) -> dict[str, tuple[str, dict[str, Any]]]:
    """Every request that puts money into or takes it out of ``account``."""
    bill, po = _bill(till), _order(till)
    return {
        "customer payment": (
            "/sales/payments",
            _payment(till, _invoice(till), deposit_account_id=account),
        ),
        "expense": ("/expenses", till.admin.expense(account, "10")),
        "vendor payment": (
            "/payables/payments",
            {
                "vendor_id": till.shop.vendor, "payment_account_id": account,
                "allocations": [{"bill_id": bill["id"], "amount_applied": "10"}],
            },
        ),
        "vendor advance": (
            f"/purchase-orders/{po['id']}/advances",
            {"amount": "10", "payment_account_id": account},
        ),
        "deposit": (
            "/banking/transactions",
            {
                "transaction_type": "deposit", "bank_account_id": account,
                "offset_account_id": till.owner, "amount": "10",
            },
        ),
        "withdrawal": (
            "/banking/transactions",
            {
                "transaction_type": "withdrawal", "bank_account_id": account,
                "offset_account_id": till.owner, "amount": "10",
            },
        ),
        "transfer": (
            "/banking/transactions",
            {
                "transaction_type": "transfer", "bank_account_id": account,
                "to_bank_account_id": till.bank, "amount": "10",
            },
        ),
    }


def _order(till: Till) -> Any:
    item = till.shop.item(f"PO{till.db.info.setdefault('n', 0)}")
    till.db.info["n"] += 1
    return till.shop.order({"item_id": item, "quantity_ordered": "10", "unit_cost": "10"})


def test_documents_while_the_drawer_is_open_and_closed(till: Till) -> None:
    admin = till.admin
    documents = _documents(till, till.drawer)
    for name, (url, body) in documents.items():
        assert admin.fails(409, "POST", url, body) == "drawer_closed", name
    drawer = admin.open("500")
    for name, (url, body) in documents.items():
        out = admin.ok("POST", url, body)
        journal = out["journal_entry_id"]
        assert till.lines(journal)["1000-HO-C1"] != 0, name
        assert till.journal_date(journal).isoformat() == TODAY, name
    # 500 + 100 paid by the customer + 10 in, 5 x 10 out.
    assert till.balance(till.drawer) == 560
    till.check()

    # The next day of the calendar is not the day of the drawer.
    later = (business_today() + timedelta(days=1)).isoformat()
    late = {**till.admin.expense(till.drawer, "10"), "expense_date": later}
    assert admin.fails(422, "POST", "/expenses", late) == "drawer_date"
    assert TODAY in till.message
    # Never below zero, and the message does not tell the amount.
    big = admin.expense(till.drawer, "560.01")
    assert admin.fails(409, "POST", "/expenses", big) == "drawer_short"
    assert "560" not in till.message
    admin.ok("POST", "/expenses", admin.expense(till.drawer, "560"))
    admin.close(drawer, "0")
    till.check()


def test_a_refused_advance_refund_and_its_way_through_the_drawer(till: Till) -> None:
    admin = till.admin
    advance = admin.ok(
        "POST", f"/purchase-orders/{_order(till)['id']}/advances",
        {"amount": "30", "payment_account_id": till.bank},
    )
    url = f"/vendor-advances/{advance['id']}/refund"
    body = {"refund_account_id": till.drawer}
    assert admin.fails(409, "POST", url, body) == "drawer_closed"
    drawer = admin.open("0")
    admin.ok("POST", url, body)
    assert money(admin.close(drawer, "30")["difference"]) == 0
    till.check()


def test_journals_never_touch_a_drawer(till: Till) -> None:
    admin = till.admin
    drawer = admin.open("100")

    def journal(**extra: Any) -> dict[str, Any]:
        return {
            "entry_date": TODAY, "memo": "By hand",
            "lines": [
                {"account_id": till.drawer, "debit": "10", "credit": "0"},
                {"account_id": till.owner, "debit": "0", "credit": "10"},
            ],
            **extra,
        }

    for extra in ({}, {"post_immediately": False}, {"is_opening": True}):
        message = admin.fails(422, "POST", "/accounting/journal-entries", journal(**extra))
        assert "cash drawer of counter C1" in message
    asset = {
        "name": "Fridge", "acquisition_date": TODAY, "acquisition_cost": "50",
        "useful_life_months": 12, "record_mode": "payment", "payment_account_id": till.drawer,
    }
    assert admin.send("POST", "/fixed-assets", asset).status_code == 422
    assert till.balance(till.drawer) == 100
    admin.close(drawer, "100")


def test_only_the_opener_or_a_manager(till: Till) -> None:
    till.cashier.open("100")
    other = Person(till, "karim", "cashier")
    body = other.expense(till.drawer, "10")
    message = other.fails(403, "POST", "/expenses", body)
    assert "another person" in message
    set_role_permissions(till.db, "accountant", add=set())
    accountant = Person(till, "asha", "accountant")
    accountant.fails(403, "POST", "/expenses", body)
    till.admin.ok("POST", "/expenses", body)
    till.cashier.ok("POST", "/expenses", body)


def test_another_branch_cannot_use_the_drawer(till: Till) -> None:
    admin = till.admin
    b2 = admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    admin.open("100")
    message = admin.fails(422, "POST", "/expenses", admin.expense(till.drawer, "1"), branch=b2)
    assert "another branch" in message


@pytest.mark.parametrize("state", ["open", "closed", "day closed"])
def test_reversals(till: Till, state: str) -> None:
    """From the drawer while it is open, else from the safe; never on a closed day."""
    admin = till.admin
    drawer = admin.open("500")
    invoice = _invoice(till)
    paid = admin.ok(
        "POST", "/sales/payments", _payment(till, invoice, deposit_account_id=till.drawer)
    )
    assert paid["drawer_session_id"] == drawer["id"]
    spent = admin.ok("POST", "/expenses", admin.expense(till.drawer, "40"))
    vendor_paid = admin.ok(
        "POST", "/payables/payments",
        {
            "vendor_id": till.shop.vendor, "payment_account_id": till.drawer,
            "allocations": [{"bill_id": _bill(till)["id"], "amount_applied": "10"}],
        },
    )
    advance = admin.ok(
        "POST", f"/purchase-orders/{_order(till)['id']}/advances",
        {"amount": "5", "payment_account_id": till.drawer},
    )
    withdrawn = admin.ok(
        "POST", "/banking/transactions",
        {
            "transaction_type": "withdrawal", "bank_account_id": till.drawer,
            "offset_account_id": till.owner, "amount": "3",
        },
    )
    assert till.balance(till.drawer) == 542
    if state != "open":
        admin.close(drawer, "542")
    safe = till.balance(till.safe)
    if state == "day closed":
        admin.ok("POST", f"/branch-days/{TODAY}/close", {"safe_counted": str(safe)})

    reversals = [
        (f"/sales/payments/{paid['id']}/reverse", -100),
        (f"/expenses/{spent['id']}/reverse", 40),
        (f"/payables/payments/{vendor_paid['id']}/reverse", 10),
        (f"/vendor-advances/{advance['id']}/reverse", 5),
        (f"/banking/transactions/{withdrawn['id']}/reverse", 3),
    ]
    tomorrow = (business_today() + timedelta(days=1)).isoformat()
    for url, back in reversals:
        body = {"reason": "Typing mistake"}
        if state == "day closed":
            assert admin.fails(409, "POST", url, body) == "day_closed", url
            body["reversal_date"] = tomorrow
        out = admin.ok("POST", url, body)
        lines = till.lines(out["reversal_journal_entry_id"])
        assert lines["1000-HO-C1" if state == "open" else "1000"] == back, url
        assert len(lines) == 2 and sum(lines.values()) == 0
    if state == "open":
        assert till.balance(till.drawer) == 500
        assert money(admin.close(drawer, "500")["difference"]) == 0
    else:
        assert till.balance(till.drawer) == 0
        assert till.balance(till.safe) == safe - 42
    till.check()


def test_editing_an_expense_of_a_drawer(till: Till) -> None:
    admin = till.admin
    drawer = admin.open("100")
    spent = admin.ok("POST", "/expenses", admin.expense(till.drawer, "90"))
    url = f"/expenses/{spent['id']}"
    # 10 are left: the 90 come back before the 95 go out.
    spent = admin.ok("PUT", url, admin.expense(till.drawer, "95"))
    assert till.balance(till.drawer) == 5
    url = f"/expenses/{spent['id']}"
    admin.close(drawer, "5")
    # The drawer is closed: another account has to pay, and nothing is saved until then.
    body = admin.expense(till.drawer, "94")
    assert admin.fails(409, "PUT", url, body) == "drawer_closed"
    assert admin.ok("GET", url)["status"] == "posted"
    admin.ok("PUT", url, {**admin.expense(till.drawer, "95"), "notes": "Tea"})
    safe = till.balance(till.safe)
    fixed = admin.ok("PUT", url, admin.expense(till.safe, "94"))
    assert till.balance(till.safe) == safe + 1
    admin.ok(
        "POST", f"/branch-days/{TODAY}/close", {"safe_counted": str(till.balance(till.safe))}
    )
    url = f"/expenses/{fixed['id']}"
    assert admin.fails(409, "PUT", url, admin.expense(till.safe, "93")) == "day_closed"
    admin.ok("PUT", url, {**admin.expense(till.safe, "94"), "notes": "Milk"})
    till.check()


def test_a_closed_day_freezes_the_safe_only(till: Till) -> None:
    admin = till.admin
    draft = admin.ok(
        "POST", "/accounting/journal-entries",
        {
            "entry_date": TODAY, "memo": "Draft on the safe", "post_immediately": False,
            "lines": [
                {"account_id": till.safe, "debit": "1", "credit": "0"},
                {"account_id": till.owner, "debit": "0", "credit": "1"},
            ],
        },
    )
    safe_documents, bank_documents = _documents(till, till.safe), _documents(till, till.bank)
    admin.ok("POST", f"/branch-days/{TODAY}/close", {"safe_counted": "10000"})
    for name, (url, body) in safe_documents.items():
        assert admin.fails(409, "POST", url, body) == "day_closed", name
    post = f"/accounting/journal-entries/{draft['id']}/post"
    assert admin.fails(409, "POST", post) == "day_closed"
    for name, (url, body) in bank_documents.items():
        if name != "transfer":
            admin.ok("POST", url, body)
    # The next day is free, and so is another branch that shares the account.
    url, body = safe_documents["expense"]
    tomorrow = (business_today() + timedelta(days=1)).isoformat()
    admin.ok("POST", url, {**body, "expense_date": tomorrow})
    b2 = admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    admin.ok("PUT", "/counters/safe-account", {"account_id": till.safe}, branch=b2)
    admin.ok("POST", url, body, branch=b2)
    till.check()


def test_cash_payment_method_outside_quick_sale(till: Till) -> None:
    """A payment on the Customers page goes to the own open drawer, else to the safe."""
    admin, mode = till.admin, {"payment_mode_id": till.mode("cash")}
    paid = admin.ok("POST", "/sales/payments", _payment(till, _invoice(till), **mode))
    assert paid["deposit_account_id"] == till.safe and paid["drawer_session_id"] is None
    drawer = admin.open("0")
    paid = admin.ok("POST", "/sales/payments", _payment(till, _invoice(till), **mode))
    assert paid["deposit_account_id"] == till.drawer
    assert paid["drawer_session_id"] == drawer["id"] and paid["payment_method"] == "cash"
    assert till.balance(till.drawer) == Decimal("100")
