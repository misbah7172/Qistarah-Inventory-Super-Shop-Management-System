"""Phase 2 from an empty shop to the first stock take, with the files a user would load."""

from decimal import Decimal
from typing import Any

from app.services.accounting_service import reconcile_general_ledger
from app.services.inventory_service import reconcile_balances
from tests.opening_setup import SETUP, Opening
from tests.test_document_posting_characterization import shop

__all__ = ["shop"]  # fixture
D = Decimal


def test_opening_a_shop(shop: Any) -> None:
    setup = Opening(shop)

    def template(kind: str) -> list[str]:
        res = setup.http.get(f"{SETUP}/templates/{kind}")
        assert res.status_code == 200, res.text
        return str(res.text).splitlines()

    made = setup.load("products", *template("products"))
    assert made["row_count"] == 3
    codes = setup.load("barcodes", *template("barcodes"))
    assert codes["summary"] == {"packs": 1, "barcodes": 3, "unchanged": 0}
    prices = "sku,unit,tier,price\nPAN-FRY-24,,retail,990.00\n"
    res = setup.http.post("/api/prices/import", json={"csv_content": prices})
    assert res.status_code in (200, 201), res.text
    levels = "sku,reorder_level\nPAN-FRY-24,10\n"
    done = setup.send_file(
        "/api/inventory/reorder-settings/import", levels, branch=setup.ho)
    assert done.json()["changed"] == 1
    stock = setup.load("opening-stock", *template("opening_stock"))
    # 29 pans at 650, 2 cookers at 1,800 and 36 bottles at 160.
    assert D(stock["total_value"]) == 29 * 650 + 2 * 1800 + 36 * 160

    items = {i["sku"]: i for i in setup.ok("/api/items", method="GET")["items"]}
    assert D(items["PAN-FRY-24"]["selling_price"]) == 990
    pan, oil = items["PAN-FRY-24"]["id"], items["OIL-1L"]["id"]
    assert setup.lots(oil) == {"LOT-7A": 24, "LOT-8C": 12}

    # Products with serial numbers are not part of a stock take.
    setup.start()
    setup.enter(pan, "29")
    setup.enter(oil, *({"quantity": q, "batch": {"batch_id": setup.batch_id(oil, n)}}
                       for n, q in (("LOT-7A", "24"), ("LOT-8C", "12"))))
    setup.post()
    assert all(D(r["difference"]) == 0 for r in setup.review().values())
    assert setup.count["stock_adjustment_id"] is None

    setup.db.expire_all()
    assert reconcile_balances(setup.db).is_reconciled
    ledger = reconcile_general_ledger(setup.db)
    assert ledger.is_balanced and ledger.accounts_reconciled
    assert ledger.inventory_gl_variance == 0
    assert ledger.inventory_gl_balance == D(stock["total_value"])
    setup.check()
