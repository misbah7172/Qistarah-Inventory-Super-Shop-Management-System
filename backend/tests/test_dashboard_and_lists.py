"""Dashboard figures, sorting and pages of lists, the stock check, and queries per list."""


from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, func, select, text, update

from app.domain.pricing import business_today
from app.models.accounting import Account
from app.models.batch import BatchBalance
from app.models.branch import Branch
from app.models.inventory import InventoryBalance, StockMovement
from tests.cash_till import Person, Till, money, set_clock
from tests.conftest import set_role_permissions
from tests.test_batches import Lots, lot, lots
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["lots", "shop"]  # fixtures


@pytest.fixture()
def till(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> Till:
    set_clock(monkeypatch, business_today(), "12:00")
    return Till(shop)


def summary(who: Person, branch: str | None = None) -> Any:
    return who.ok("GET", "/dashboard/summary", branch=branch)


# ------------------------------------------------------------------------------- dashboard


def test_money_of_all_accounts(till: Till) -> None:
    till.wallet()
    till.cashier.open("2000")
    till.cashier.sell("500")
    till.cashier.sell("400", "bkash", reference_number="9AB")
    found = summary(till.admin, "all")
    got = {k: v if isinstance(v, bool) else money(v) for k, v in found["money"].items()}
    # 10,000 in the safe (2,000 of it in the drawer), 500 cash, 400 less 7.40 charge in bKash.
    assert got == {
        "is_company": True, "cash": 10500, "mobile": Decimal("392.60"), "bank": 0,
        "total": Decimal("10892.60"),
    }
    company = till.db.scalar(
        select(func.sum(Account.current_balance)).where(Account.account_subtype == "cash_bank")
    )
    assert got["total"] == company
    sales = found["sales_today"]
    assert (sales["invoices"], money(sales["total"]), money(sales["returns"])) == (2, 900, 0)
    assert found["debts"] == {"customers_owe": "0.0000", "we_owe": "0.0000"}


def test_cash_on_hand_is_cash_before_a_safe_is_chosen(till: Till) -> None:
    safe = till.db.scalar(select(Branch.safe_account_id).where(Branch.id == till.branch()))
    assert str(safe) == till.account("1000")
    till.db.execute(update(Branch).values(safe_account_id=None))
    till.db.commit()
    found = summary(till.admin, "all")["money"]
    assert (money(found["cash"]), money(found["bank"])) == (10000, 0)


def test_money_of_another_branch_is_not_shown(till: Till) -> None:
    till.admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})
    b2 = str(till.db.scalar(select(Branch.id).where(Branch.code == "B2")))
    found = summary(till.admin, b2)
    assert found["money"]["is_company"] is False and money(found["money"]["total"]) == 0
    assert money(summary(till.admin, till.branch())["money"]["cash"]) == 10000


def test_what_each_role_sees(till: Till) -> None:
    # Sales of the day would tell a cashier the cash before counting.
    mine = summary(till.cashier)
    assert mine["money"] is None and mine["debts"] is None and mine["sales_today"] is None
    assert mine["stock"]["stock_value"] is None and mine["stock"]["products"] == 0
    viewer = summary(Person(till, "view", "viewer"))
    assert viewer["sales_today"] is not None and viewer["money"] is None
    set_role_permissions(till.db, "viewer", add={"banking:read"})
    viewer = summary(Person(till, "view2", "viewer"))
    assert viewer["money"] is not None and viewer["debts"] is None


def test_stock_figures_and_debts(lots: Lots) -> None:
    jam = lots.tracked("JAM")
    lots.buy_lots(jam, lot("A", "5"), lot("B", "7"))
    lots.ok("/api/sales/invoices", lots.sale(jam, "2"))
    found = lots.ok("/api/dashboard/summary", method="GET")
    stock = found["stock"]
    assert (stock["products"], money(stock["units_available"])) == (1, 10)
    assert money(stock["stock_value"]) == 800
    assert money(found["debts"]["customers_owe"]) == 300
    assert found["open_purchase_orders"] == 0


# ------------------------------------------------------------------------- sorting and pages


def test_items_are_sorted_over_all_pages(shop: Shop) -> None:
    for sku, cost in (("B", "3"), ("A", "1"), ("C", "2")):
        item = shop.item(sku)
        po = shop.order({"item_id": item, "quantity_ordered": cost, "unit_cost": cost})
        shop.receive(po, {"quantity_received": cost})
    shop.item("SRV", item_type="service")

    def skus(sort: str, page: int = 1, size: int = 25) -> list[str]:
        url = f"/api/items?sort={sort}&page={page}&page_size={size}"
        return [i["sku"] for i in shop.ok(url, method="GET")["items"]]

    assert skus("sku") == ["A", "B", "C", "SRV"]
    assert skus("-unit_cost")[:3] == ["B", "C", "A"]
    assert [skus("-available", page, 1)[0] for page in (1, 2, 3)] == ["B", "C", "A"]
    # A service has no stock: last in both directions.
    assert skus("available")[-1] == skus("-available")[-1] == "SRV"
    assert shop.send("GET", "/api/items?sort=password_hash").status_code == 422
    assert shop.send("GET", "/api/movements?sort=-nothing").status_code == 422


def test_the_order_does_not_tell_hidden_costs(till: Till) -> None:
    for url in ("/items?sort=unit_cost", "/items?sort=-stock_value", "/movements?sort=unit_cost",
                "/inventory/batches?sort=stock_value", "/sales/invoices/page?sort=total_cogs"):
        till.cashier.fails(403, "GET", url)
        till.admin.ok("GET", url)


def test_movements_and_batches_are_sorted(lots: Lots) -> None:
    jam, tea = lots.tracked("JAM"), lots.tracked("TEA")
    lots.buy_lots(tea, lot("T1", "9"))
    lots.buy_lots(jam, lot("J1", "5"), lot("J2", "7"))

    def listed(url: str, key: str) -> list[str]:
        return [r[key] for r in lots.ok(url, method="GET")["items"]]

    assert listed("/api/movements?sort=item", "item_sku") == ["JAM", "TEA"]
    assert listed("/api/movements?sort=quantity", "item_sku") == ["TEA", "JAM"]
    assert listed("/api/inventory/batches?sort=-quantity", "batch_no") == ["T1", "J2", "J1"]
    assert listed("/api/inventory/batches?sort=batch", "batch_no") == ["J1", "J2", "T1"]


def test_pages_of_invoices_and_payments(till: Till) -> None:
    till.cashier.open("0")
    for amount in ("300", "100", "200"):
        till.cashier.sell(amount)

    def page(kind: str, query: str) -> tuple[list[Decimal], int]:
        got = till.admin.ok("GET", f"/sales/{kind}/page?{query}")
        key = "total" if kind == "invoices" else "total_amount"
        return [money(r[key]) for r in got["items"]], got["total"]

    for kind, key in (("invoices", "total"), ("payments", "total_amount")):
        assert page(kind, "page_size=2") == ([200, 100], 3)  # newest first
        assert page(kind, "page_size=2&page=2") == ([300], 3)
        assert page(kind, f"sort=-{key}") == ([300, 200, 100], 3)
        assert page(kind, "search=walk") == ([200, 100, 300], 3)
        assert page(kind, "search=%25") == ([], 0)
    assert page("invoices", "status_filter=draft") == ([], 0)
    till.admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})
    b2 = str(till.db.scalar(select(Branch.id).where(Branch.code == "B2")))
    for kind in ("invoices", "payments"):
        assert till.admin.ok("GET", f"/sales/{kind}/page", branch=b2)["total"] == 0


def test_open_invoices_of_a_customer(shop: Shop) -> None:
    item = shop.item("SRV", item_type="service", selling_price="10")
    first = shop.invoice({"item_id": item, "quantity": "1", "unit_price": "10"})
    second = shop.invoice({"item_id": item, "quantity": "1", "unit_price": "30"})
    shop.invoice({"item_id": item, "quantity": "1", "unit_price": "5"}, post_immediately=False)
    url = f"/api/sales/invoices?customer_id={shop.customer}&only_open=true"
    assert [i["id"] for i in shop.ok(url, method="GET")] == [first["id"], second["id"]]
    (customer,) = [
        c for c in shop.ok("/api/sales/customers", method="GET")
        if c["recipient"]["id"] == shop.customer
    ]
    assert customer["open_invoice_count"] == 2
    assert money(customer["open_ar_balance"]) == money(customer["total_invoiced"]) == 40


# ------------------------------------------------------------------------------ stock check


def test_the_stock_check_names_what_is_wrong(lots: Lots) -> None:
    jam = lots.tracked("JAM")
    lots.buy_lots(jam, lot("A", "5"))
    good = lots.ok("/api/inventory/reconcile", method="GET")
    assert good["is_reconciled"] and good["checked_pairs"] == 1
    assert money(good["value"]["stock_value"]) == money(good["value"]["ledger_value"]) == 400
    assert money(good["value"]["difference"]) == 0

    lots.db.execute(update(InventoryBalance).values(quantity_on_hand=6))
    lots.db.execute(update(BatchBalance).values(quantity=6))
    lots.db.commit()
    bad = lots.ok("/api/inventory/reconcile", method="GET")
    assert not bad["is_reconciled"] and money(bad["value"]["difference"]) == 80
    (wrong,) = bad["discrepancies"]
    assert (wrong["item_sku"], wrong["item_name"], wrong["location_code"]) == ("JAM", "JAM", "MAIN")
    assert [money(wrong[k]) for k in ("balance_on_hand", "ledger_sum", "difference")] == [6, 5, 1]
    (batch,) = bad["batch_discrepancies"]
    assert (batch["check"], batch["batch_no"]) == ("entries", "A")
    # Another branch has nothing to do with it.
    other = lots.at(lots.b2, "GET", "/api/inventory/reconcile")
    other = other if isinstance(other, dict) else other.json()
    assert other["is_reconciled"] and other["checked_pairs"] == 0


def test_movements_without_a_balance_are_found(shop: Shop) -> None:
    item = shop.item("LOST")
    po = shop.order({"item_id": item, "quantity_ordered": "4", "unit_cost": "1"})
    shop.receive(po, {"quantity_received": "4"})
    shop.db.execute(text("DELETE FROM inventory_balances"))
    shop.db.commit()
    (wrong,) = shop.ok("/api/inventory/reconcile", method="GET")["discrepancies"]
    assert money(wrong["balance_on_hand"]) == 0 and money(wrong["difference"]) == -4


def test_values_of_the_stock_check_need_both_rights(till: Till) -> None:
    assert till.cashier.ok("GET", "/inventory/reconcile")["value"] is None
    assert till.admin.ok("GET", "/inventory/reconcile")["value"] is not None


# ------------------------------------------------------------------------ queries per list


@contextmanager
def counted(db: Any) -> Generator[list[str], None, None]:
    seen: list[str] = []

    def note(_c: Any, _cur: Any, sql: str, *_: Any) -> None:
        seen.append(sql)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


def test_a_longer_list_needs_no_more_queries(lots: Lots) -> None:
    """One more row may not mean one more query."""
    urls = [
        "/api/items", "/api/movements", "/api/inventory/batches", "/api/barcodes",
        "/api/transfers", "/api/sales/invoices/page", "/api/sales/payments/page",
        "/api/sales/customers", "/api/payables/vendors", "/api/payables/bills",
        "/api/purchase-orders", "/api/banking/accounts", "/api/inventory/reconcile",
        "/api/dashboard/summary",
    ]

    def more(number: int) -> None:
        item = lots.tracked(f"P{number}", brand=f"Brand {number}")
        lots.ok(f"/api/barcodes/items/{item}/generate", {})
        receipt = lots.buy_lots(item, lot(f"L{number}", "10"))
        lots.bill({"po_receipt_line_id": receipt["lines"][0]["id"], "quantity": "10",
                   "unit_price": "80"})
        lots.ok("/api/sales/invoices", lots.sale(item, "1"))
        lots.transfer(item, "2")
        for kind in ("customer", "vendor"):
            lots.ok("/api/recipients", {"recipient_type": kind, "name": f"{kind} {number}"})
        lots.ok("/api/accounting/accounts", {
            "code": f"10{70 + number}", "name": f"Bank {number}", "account_type": "asset",
            "account_subtype": "cash_bank"})

    def queries() -> dict[str, int]:
        out = {}
        for url in urls:
            lots.db.expunge_all()
            with counted(lots.db) as seen:
                lots.ok(url, method="GET")
            out[url] = len(seen)
        return out

    more(1)
    before = queries()
    assert all(before.values())
    for number in (2, 3, 4):
        more(number)
    after = queries()
    grown = {url: (before[url], after[url]) for url in urls if after[url] > before[url]}
    assert grown == {}, grown
    assert lots.db.scalar(select(func.count()).select_from(StockMovement)) == 12
