"""Payment methods: settings, charges, transaction ids and the mirror of a reversal."""

from decimal import Decimal
from typing import Any

import pytest

from app.domain.pricing import business_today
from app.services.payment_mode_service import charge_of, clean_txn_ref
from tests.cash_till import Till, money, set_clock
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["shop"]  # fixture


@pytest.fixture()
def till(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> Till:
    # At noon the shop day is the date, also when the tests run after midnight.
    set_clock(monkeypatch, business_today(), "12:00")
    return Till(shop)


@pytest.mark.parametrize(
    ("amount", "pct", "charge"),
    [
        ("400", "1.85", "7.40"),
        ("100", "1.855", "1.86"),  # 1.855 is rounded half up
        ("41.0410", "1.85", "0.76"),
        ("0.10", "1.85", "0.00"),
        ("0.0040", "99", "0"),
        ("0.0060", "99", "0.0060"),  # never more than the payment
    ],
)
def test_charge_rounding(amount: str, pct: str, charge: str) -> None:
    assert charge_of(Decimal(amount), Decimal(pct)) == Decimal(charge)


def test_transaction_ids_are_compared_without_spaces_and_case() -> None:
    assert clean_txn_ref(" 9ab c\t1 ") == "9ABC1"
    assert clean_txn_ref("   ") is None and clean_txn_ref(None) is None


def test_settings(till: Till) -> None:
    admin = till.admin
    bkash, cash = f"/payment-modes/{till.mode('bkash')}", f"/payment-modes/{till.mode('cash')}"
    listed = till.cashier.ok("GET", "/payment-modes")
    assert [m["code"] for m in listed] == ["cash"]
    assert len(till.cashier.ok("GET", "/payment-modes?include_inactive=true")) == 6

    assert "Choose the account" in admin.fails(422, "PATCH", bkash, {"is_active": True})
    for wrong in (till.account("1100"), till.drawer, till.safe):
        admin.fails(422, "PATCH", bkash, {"settlement_account_id": wrong})
    for pct in ("100", "-1", "1.00001"):
        admin.fails(422, "PATCH", bkash, {"charge_pct": pct})
    for body in (
        {"settlement_account_id": till.bank}, {"charge_pct": "1"}, {"is_active": False},
        {"is_active": None}, {"code": "x"},
    ):
        admin.fails(422, "PATCH", cash, body)
    admin.ok("PATCH", cash, {"name": "Taka"})
    out = admin.ok(
        "PATCH", bkash, {"settlement_account_id": till.bank, "is_active": True, "charge_pct": "2"}
    )
    assert out["settlement_account_name"] == "1010 - Operating Bank Account"
    admin.fails(422, "PATCH", bkash, {"settlement_account_id": None})
    log = admin.ok("GET", "/settings/audit-logs?limit=1")[0]
    assert log["action"] == "payment_mode.update"
    assert log["details"]["changes"]["is_active"] == {"from": "False", "to": "True"}


def test_quick_sale_needs_the_new_fields_and_an_open_drawer(till: Till) -> None:
    cashier = till.cashier
    url = "/sales/quick-sale"
    till.wallet()
    for mode in ("cash", "bkash"):
        body = cashier.sale("100", mode, reference_number="A1")
        assert cashier.fails(409, "POST", url, body) == "drawer_closed", mode
        assert "Open your cash drawer first" in till.message
    cashier.open("0")
    line = cashier.sale("100")["lines"]
    old: list[dict[str, Any]] = [
        {}, {"payment_method": "cash"}, {"deposit_account_id": till.safe},
    ]
    for fields in old:
        assert "payment method" in cashier.fails(422, "POST", url, {"lines": line, **fields})
        both = {**cashier.sale("100"), **fields}
        if fields:
            cashier.fails(422, "POST", url, both)
    assert cashier.fails(
        422, "POST", url, cashier.sale("100", sale_date="2026-01-05")
    ) == "drawer_date"
    assert "transaction id" in cashier.fails(422, "POST", url, cashier.sale("100", "bkash"))
    assert "switched off" in cashier.fails(409, "POST", url, cashier.sale("100", "nagad"))
    assert till.shop.ok("/api/sales/invoices", method="GET") == []


def test_a_transaction_id_pays_once(till: Till) -> None:
    cashier, admin = till.cashier, till.admin
    till.wallet()
    till.wallet("nagad", number="1021")
    drawer = cashier.open("0")
    url = "/sales/quick-sale"
    first = cashier.sell("100", "bkash", reference_number="9ab c1")["payment"]
    again = cashier.sale("100", "bkash", reference_number=" 9AB C1 ")
    assert cashier.fails(409, "POST", url, again) == "txn_ref_used"
    assert first["payment_number"] in till.message
    # Another provider has its own numbers.
    cashier.sell("100", "nagad", reference_number="9ABC1")
    # Another branch learns that it is used, but not where.
    b2 = admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    main = admin.ok("POST", "/locations", {"code": "B2WH", "name": "B2"}, branch=b2)["id"]
    message = admin.fails(409, "POST", url, {**again, "location_id": main}, branch=b2)
    assert message == "txn_ref_used" and first["payment_number"] not in till.message
    admin.ok("POST", f"/sales/payments/{first['id']}/reverse", {"reason": "Wrong customer"})
    cashier.ok("POST", url, again)
    assert money(cashier.close(drawer, "0")["difference"]) == 0
    till.check()


def test_a_reversal_mirrors_the_charge(till: Till) -> None:
    wallet = till.wallet()
    till.cashier.open("0")
    paid = till.cashier.sell("400", "bkash", reference_number="T1")["payment"]
    # The settings of today do not matter.
    till.admin.ok(
        "PATCH", f"/payment-modes/{till.mode('bkash')}",
        {"settlement_account_id": till.bank, "charge_pct": "50"},
    )
    out = till.admin.ok("POST", f"/sales/payments/{paid['id']}/reverse", {"reason": "Refunded"})
    assert till.lines(out["reversal_journal_entry_id"]) == {
        "1020": Decimal("-392.60"), "6110": Decimal("-7.40"), "1100": 400,
    }
    assert till.balance(wallet) == 0 and till.balance(till.account("6110")) == 0
    till.check()


def test_no_charge_no_line_and_small_payments(till: Till) -> None:
    till.wallet(charge="0")
    till.wallet("rocket", charge="99", number="1021")
    till.cashier.open("0")
    paid = till.cashier.sell("400", "bkash", reference_number="T1")["payment"]
    assert till.lines(paid["journal_entry_id"]) == {"1020": 400, "1100": -400}
    # The whole payment is charge.
    paid = till.cashier.sell("0.02", "rocket", reference_number="T2")["payment"]
    whole = {"6110": Decimal("0.02"), "1100": Decimal("-0.02")}
    assert till.lines(paid["journal_entry_id"]) == whole
    till.check()


def test_the_charge_account_must_be_set(till: Till) -> None:
    till.wallet()
    till.admin.fails(422, "PATCH", "/settings", {"default_payment_charge_account_id": till.bank})
    till.admin.ok("PATCH", "/settings", {"default_payment_charge_account_id": till.account("6000")})
    till.cashier.open("0")
    paid = till.cashier.sell("400", "bkash", reference_number="T1")["payment"]
    assert till.lines(paid["journal_entry_id"])["6000"] == Decimal("7.40")
