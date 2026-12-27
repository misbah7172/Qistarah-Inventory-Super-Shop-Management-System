"""Expiry, loss and samples: account per reason, direction, and the report by reason."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select

from app.domain.enums import UserRole
from app.models.accounting import Account, JournalEntry, JournalLine
from app.services import stock_adjustment_service
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import make_user, set_role_permissions
from tests.test_document_posting_characterization import INV, Shop, cr, dr, shop
from tests.test_reorder_settings import Branches

__all__ = ["shop"]  # fixture
D = Decimal
SHRINKAGE, SAMPLES = "inventory_adj", "samples"
URL = "/api/inventory/adjustments"


def request(shop: Shop, item: str, reason: str, quantity: str = "4", **extra: Any) -> Any:
    line = {"item_id": item, "direction": "decrease", "quantity": quantity, **extra}
    return shop.ok(
        URL, {"reason_category": reason, "reason_notes": f"Test {reason}", "lines": [line]}
    )


def approve(shop: Shop, adjustment: Any, **body: Any) -> Any:
    return shop.ok(f"{URL}/{adjustment['id']}/approve", body)


@pytest.fixture()
def stocked(shop: Shop) -> tuple[Shop, str]:
    item = shop.item("OIL")
    po = shop.order({"item_id": item, "quantity_ordered": "100", "unit_cost": "120"})
    shop.receive(po, {"quantity_received": "100"})
    return shop, item


def test_account_of_each_reason(stocked: tuple[Shop, str]) -> None:
    shop, item = stocked
    for reason, account, amount in (("expiry", SHRINKAGE, "480"), ("loss", SHRINKAGE, "480"),
                                    ("sample", SAMPLES, "480"), ("damaged", SHRINKAGE, "480")):
        done = approve(shop, request(shop, item, reason))
        assert shop.journal(done["journal_entry_id"]) == [dr(account, amount), cr(INV, amount)]
    used = approve(shop, request(shop, item, "internal_use"))
    assert used["offset_account_code"] == "6000"
    shop.reconcile()

    # A chosen account wins, from the requester or the approver.
    marketing = shop.ok(
        "/api/accounting/accounts",
        {"code": "6310", "name": "Marketing", "account_type": "expense",
         "account_subtype": "operating_expense"},
    )["id"]
    chosen = shop.ok(URL, {
        "reason_category": "sample", "reason_notes": "Trade fair", "offset_account_id": marketing,
        "lines": [{"item_id": item, "direction": "decrease", "quantity": "1"}],
    })
    assert approve(shop, chosen)["offset_account_code"] == "6310"
    by_approver = approve(shop, request(shop, item, "expiry"), offset_account_id=marketing)
    assert by_approver["offset_account_code"] == "6310"

    listed = {r["reason"]: r for r in shop.ok("/api/inventory/adjustment-reasons", method="GET")}
    assert {k: v["account_code"] for k, v in listed.items() if k in
            ("expiry", "loss", "sample", "internal_use", "cycle_count")} == {
        "expiry": "5100", "loss": "5100", "sample": "6300", "internal_use": "6000",
        "cycle_count": "5100",
    }
    assert {k for k, v in listed.items() if v["decrease_only"]} == {"expiry", "loss", "sample"}


@pytest.mark.parametrize("reason", ["expiry", "loss", "sample"])
def test_these_reasons_only_take_stock_out(stocked: tuple[Shop, str], reason: str) -> None:
    shop, item = stocked
    for line in ({"direction": "increase", "quantity": "1"}, {"counted_qty": "101"}):
        res = shop.send("POST", URL, {
            "reason_category": reason, "reason_notes": "Up it goes",
            "lines": [{"item_id": item, **line}],
        })
        assert res.status_code == 422 and "only takes stock out" in res.text
    counted = shop.ok(URL, {
        "reason_category": reason, "reason_notes": "Counted", "lines": [
            {"item_id": item, "counted_qty": "99"}
        ],
    })
    assert counted["lines"][0]["direction"] == "decrease"


def test_code_taken_by_another_account_falls_back(shop: Shop) -> None:
    """A user's own 6300 or 5050 of another kind is not used for these postings."""
    db = shop.db
    from app.services.settings_service import get_system_settings

    settings = get_system_settings(db)
    settings.default_samples_account_id = settings.default_negative_stock_account_id = None
    for code in ("6300", "5050"):
        account = db.scalar(select(Account).where(Account.code == code))
        assert account is not None
        account.account_type, account.account_subtype = "asset", "other_current_asset"
        account.is_system = False
    db.commit()
    bootstrap_accounting_defaults(db)
    db.expire_all()
    assert settings.default_samples_account_id is None
    assert settings.default_negative_stock_account_id is None
    listed = {r["reason"]: r for r in shop.ok("/api/inventory/adjustment-reasons", method="GET")}
    assert listed["sample"]["account_code"] == "5100"


def test_maker_checker_also_for_the_new_reasons(stocked: tuple[Shop, str]) -> None:
    shop, item = stocked
    make_user(shop.db, username="second_admin", role=UserRole.ADMIN)
    asked = request(shop, item, "loss")
    assert shop.send("POST", f"{URL}/{asked['id']}/approve", {}).status_code == 403


def _report(shop: Any, start: date, end: date, **headers: str) -> dict[tuple[str, str], Any]:
    res = shop.http.get(
        f"/api/reports/adjustments-by-reason?start_date={start}&end_date={end}", headers=headers
    )
    assert res.status_code == 200, res.text
    return {(r["reason"], r["account_code"]): r for r in res.json()}


def _gl(shop: Shop, code: str, start: date, end: date) -> Decimal:
    total = shop.db.scalar(
        select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0))
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(Account.code == code, JournalEntry.entry_date.between(start, end))
    )
    return D(total or 0)


def test_report_equals_the_ledger_also_with_a_later_reversal(
    stocked: tuple[Shop, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    shop, item = stocked
    year = date.today().year

    def today(month: int) -> tuple[date, date]:
        monkeypatch.setattr(
            stock_adjustment_service, "utcnow", lambda: datetime(year, month, 15, 12, tzinfo=UTC)
        )
        return date(year, month, 1), date(year, month, 28)

    march = today(3)
    expired = approve(shop, request(shop, item, "expiry"))
    approve(shop, request(shop, item, "loss", "2"))
    approve(shop, request(shop, item, "sample", "1"))
    found = shop.ok(URL, {
        "reason_category": "found_stock", "reason_notes": "Behind the shelf",
        "lines": [{"item_id": item, "direction": "increase", "quantity": "1"}],
    })
    approve(shop, found)
    request(shop, item, "expiry", "50")  # pending: not in the report
    april = today(4)
    shop.ok(f"{URL}/{expired['id']}/reverse", {"reason": "Wrong batch"})
    approve(shop, request(shop, item, "loss", "3"))
    shop.db.expire_all()

    in_march, in_april = _report(shop, *march), _report(shop, *april)
    assert {k: D(v["cost_value"]) for k, v in in_march.items()} == {
        ("expiry", "5100"): 480, ("loss", "5100"): 240, ("sample", "6300"): 120,
        ("found_stock", "5100"): -120,
    }
    assert {k: D(v["cost_value"]) for k, v in in_april.items()} == {
        ("expiry", "5100"): -480, ("loss", "5100"): 360,
    }
    back = in_april[("expiry", "5100")]
    assert (back["adjustments"], back["reversed_adjustments"]) == (0, 1)
    for rows, period in ((in_march, march), (in_april, april)):
        for code in ("5100", "6300"):
            shown = sum(D(r["cost_value"]) for r in rows.values() if r["account_code"] == code)
            assert shown == _gl(shop, code, *period)
    shop.reconcile()


def test_report_is_per_branch_and_hides_costs(shop: Shop) -> None:
    two = Branches(shop)
    item = two.item("PAN")
    two.stock_in(two.b2, two.b2_loc, item, "5")
    asked = two.at(two.b2, "POST", URL, {
        "reason_category": "loss", "reason_notes": "Stolen", "location_id": two.b2_loc,
        "lines": [{"item_id": item, "direction": "decrease", "quantity": "1"}],
    }, 201)
    two.at(two.b2, "POST", f"{URL}/{asked['id']}/approve", {})
    year = date(date.today().year, 1, 1), date(date.today().year, 12, 31)
    assert _report(two, *year, **{"X-Branch-Id": two.ho}) == {}
    assert len(_report(two, *year, **{"X-Branch-Id": two.b2})) == 1

    set_role_permissions(two.db, "warehouse_keeper", add={"reports:read"})
    keeper = two.user("warehouse_keeper", two.b2)
    for url in ("/api/reports/adjustments-by-reason", f"{URL}/{asked['id']}"):
        body = two.at(two.b2, "GET", url, by=keeper)
        row = body[0] if isinstance(body, list) else body
        assert row.get("cost_value", row.get("total_cost_impact")) is None
    csv = keeper.get("/api/reports/adjustments-by-reason?export=csv").text.splitlines()
    assert csv[0].endswith("cost_value") and csv[1].endswith(",")
