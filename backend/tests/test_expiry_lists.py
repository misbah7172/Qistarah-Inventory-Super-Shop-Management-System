"""Expired goods in the lists: they are on hand, but not available, in every screen alike."""

from decimal import Decimal
from typing import Any

import pytest

from tests.conftest import set_role_permissions
from tests.test_batches import Lots, day, lot, lots
from tests.test_document_posting_characterization import shop

__all__ = ["lots", "shop"]  # fixtures
D = Decimal
BATCHES = "/api/inventory/batches"


@pytest.fixture()
def shelf(lots: Lots) -> tuple[Lots, str]:
    """HO: E 3 (expired), S 4 (today is its last day), O 5; B2: E 2. A mug without batches."""
    item = lots.tracked("MILK", min_stock_threshold="9")
    lots.buy_lots(item, lot("E", "5", 3), lot("S", "4", 0), lot("O", "5", 31))
    lots.take_in(lots.transfer(item, "2", batches=lots.pick(item, E="2")), "2")
    lots.correct(item, "E", expiry_date=day(-1))
    lots.buy(lots.item("MUG", min_stock_threshold="1"), "7", "10")
    lots.check()
    return lots, item


def _items(lots: Lots, branch: str, query: str = "") -> dict[str, dict[str, Any]]:
    page = lots.at(branch, "GET", f"/api/items{query}")
    assert page["total"] == len(page["items"])
    return {i["sku"]: i for i in page["items"]}


def test_available_is_without_expired(shelf: tuple[Lots, str]) -> None:
    lots, item = shelf
    for branch, on_hand, expired in ((lots.ho, 12, 3), (lots.b2, 2, 2), ("all", 14, 5)):
        for row in (_items(lots, branch)["MILK"], lots.at(branch, "GET", f"/api/items/{item}")):
            shown = [D(row[f"total_{n}"]) for n in ("on_hand", "expired", "available")]
            assert shown == [on_hand, expired, on_hand - expired], branch
    mug = _items(lots, lots.ho)["MUG"]
    assert D(mug["total_available"]) == 7 and D(mug["total_expired"]) == 0
    balance = lots.at(lots.ho, "GET", f"/api/inventory/balances?item_id={item}")[0]
    assert (D(balance["quantity_expired"]), D(balance["quantity_available"])) == (3, 9)
    assert D(balance["quantity_on_hand"]) == 12
    stock = {r["sku"]: r for r in lots.at(lots.ho, "GET", "/api/reports/loose-stock")}
    assert D(stock["MILK"]["available_loose"]) == 9

    # The filters use the same number, with and without a location.
    assert _items(lots, lots.b2, "?stock_status=out_of_stock").keys() == {"MILK", "MUG"}
    assert "MILK" not in _items(lots, lots.b2, "?stock_status=in_stock")
    assert _items(lots, lots.ho, "?stock_status=in_stock").keys() == {"MUG"}
    here = f"?location_id={lots.main}&stock_status="
    assert _items(lots, lots.ho, here + "in_stock").keys() == {"MUG"}
    assert not _items(lots, lots.ho, here + "out_of_stock")
    # 9 left against a level of 9: low. The list, the report and the filter agree.
    assert ("MILK", "HO", "low_stock") in lots.low(lots.ho)
    lots.correct(item, "E", expiry_date=day(1))
    assert not lots.low(lots.ho)
    assert _items(lots, lots.ho, "?stock_status=in_stock").keys() == {"MILK", "MUG"}


def test_batch_list_and_summary(shelf: tuple[Lots, str]) -> None:
    lots, item = shelf

    def listed(query: str = "", branch: str = "all") -> list[tuple[str, str, str, int]]:
        page = lots.at(branch, "GET", f"{BATCHES}{query}")
        assert page["total"] == len(page["items"])
        return [
            (r["batch_no"], r["branch_code"], r["status"], r["days_left"]) for r in page["items"]
        ]

    everything = [
        ("E", "B2", "expired", -1), ("E", "HO", "expired", -1), ("S", "HO", "soon", 0),
        ("O", "HO", "ok", 31),
    ]
    assert listed() == everything
    assert listed(branch=lots.b2) == everything[:1]
    assert listed("?status=expired&status=soon") == everything[:3]
    assert listed(f"?location_id={lots.main}&status=expired") == everything[1:2]
    assert listed("?search=milk&status=ok") == listed("?search=o&status=ok") == everything[3:]
    assert listed("?search=%25") == [] and listed("?search=%00") == everything
    assert listed("?status=no_date") == []
    lots.refused("GET", f"{BATCHES}?status=bad", None, 422)
    lots.refused("GET", f"{BATCHES}?page_size=0", None, 422)
    # The batch at two locations counts once.
    summary = {"expired": 1, "soon": 1, "near_expiry_days": 30}
    assert lots.at("all", "GET", f"{BATCHES}/summary") == summary
    assert lots.at(lots.b2, "GET", f"{BATCHES}/summary") == {**summary, "soon": 0}

    lots.ok("/api/settings", {"near_expiry_days": 31}, method="PATCH")
    assert lots.ok("/api/settings", method="GET")["near_expiry_days"] == 31
    assert lots.at("all", "GET", f"{BATCHES}/summary") == {
        "expired": 1, "soon": 2, "near_expiry_days": 31}
    assert listed("?status=ok") == []
    for bad in (-1, 366, "x"):
        lots.refused("PATCH", "/api/settings", {"near_expiry_days": bad}, 422)

    # Written off: gone from every list.
    lots.approve(lots.ask(item, "expiry", direction="decrease", quantity="3"))
    assert ("E", "HO", "expired", -1) not in listed()
    lots.check()


def test_report_and_hidden_costs(shelf: tuple[Lots, str]) -> None:
    lots, _item = shelf
    report = lots.at("all", "GET", "/api/reports/batch-expiry")
    assert [(r["batch_no"], r["branch"]) for r in report] == [
        ("E", "B2"), ("E", "HO"), ("S", "HO"), ("O", "HO")]
    assert D(report[1]["stock_value"]) == 240 and report[1]["days_left"] == -1
    csv = lots.http.get(
        "/api/reports/batch-expiry?export=csv&status=expired", headers={"X-Branch-Id": lots.b2})
    lines = csv.text.strip().splitlines()
    assert csv.status_code == 200 and len(lines) == 2 and "160" in lines[1]

    set_role_permissions(
        lots.db, "warehouse_keeper", add={"reports:read"}, remove={"costs:read"})
    keeper = lots.user("warehouse_keeper", lots.ho)
    for url in (BATCHES, "/api/reports/batch-expiry"):
        body = keeper.get(url).json()
        rows = body["items"] if url == BATCHES else body
        assert rows and all(r["stock_value"] is None for r in rows)
        assert {r.get("branch_code", r.get("branch")) for r in rows} == {"HO"}
    text = keeper.get("/api/reports/batch-expiry?export=csv").text
    assert "MILK" in text and "240" not in text and "320" not in text
