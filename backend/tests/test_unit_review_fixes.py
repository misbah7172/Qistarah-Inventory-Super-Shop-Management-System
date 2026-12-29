"""Review fixes for pack units (phase 33): clearing after a reversal, returns, price rounding,
whole units, limits and stale edits."""

import random
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text, update

from app.models.inventory import InventoryBalance
from app.models.payables import PurchaseReturnLine
from tests.test_document_posting_characterization import (
    AP,
    AR,
    CLEARING,
    GRNI,
    INV,
    PPV,
    SALES_RET,
    Shop,
    cr,
    dr,
    shop,
)
from tests.test_item_units import (
    _bill_receipt,
    _cost,
    _expense_account,
    _item,
    _no_balances,
    _pack,
    _receive_carton,
    _refused,
    _typed,
)

__all__ = ["shop"]  # fixture
RETURNS = "/api/payables/purchase-returns"


def _reverse_bill(shop: Shop, bill: Any) -> Any:
    return shop.ok(f"/api/payables/bills/{bill['id']}/reverse", {"reason": "Wrong"})


# --------------------------------------------------- reversing a bill made before the receipt


def _two_bills_ahead(shop: Shop, sku: str, first: str, second: str) -> tuple[Any, Any, Any]:
    item = _item(shop, sku)
    po = shop.order({"item_id": item, "entry": _cost("2", first)})
    line = {"po_item_id": po["items"][0]["id"]}
    bills = [shop.bill({**line, "entry": _typed("1", price)}) for price in (first, second)]
    return po, bills[0], bills[1]


def test_reversal_after_the_goods_of_the_other_bill_arrived(shop: Shop) -> None:
    po, _first, second = _two_bills_ahead(shop, "AHEAD", "1000", "1200")
    shop.receive(po, {"quantity_received": "12"})
    assert shop.balance(CLEARING) == 1100
    undone = _reverse_bill(shop, second)
    rows = shop.journal(undone["reversal_journal_entry_id"])
    assert sorted(rows) == sorted([dr(AP, "1200"), cr(CLEARING, "1100"), cr(PPV, "100")])
    _no_balances(shop, CLEARING, GRNI)
    shop.reconcile()

    # Later documents of the order start from an empty clearing account.
    third = shop.bill({"po_item_id": po["items"][0]["id"], "entry": _typed("1", "1200")})
    assert shop.balance(CLEARING) == 1200
    shop.reconcile()
    shop.receive(po, {"quantity_received": "12"})
    _no_balances(shop, CLEARING, GRNI)
    shop.reconcile()
    assert third["status"] == "posted"


def test_reversing_a_free_bill_posts_the_clearing_it_releases(shop: Shop) -> None:
    """The free carton has no journal of its own, but half of the paid one went with it."""
    po, _first, free = _two_bills_ahead(shop, "FREE", "1000", "0")
    assert free["journal_entry_id"] is None and Decimal(free["total"]) == 0
    shop.receive(po, {"quantity_received": "12"})
    assert shop.balance(CLEARING) == 500
    undone = _reverse_bill(shop, free)
    assert undone["status"] == "reversed"
    rows = shop.journal(undone["reversal_journal_entry_id"])
    assert sorted(rows) == sorted([dr(PPV, "500"), cr(CLEARING, "500")])
    _no_balances(shop, CLEARING, GRNI)
    assert shop.balance(AP) == 1000
    shop.reconcile()


def test_reversal_never_takes_more_than_is_in_clearing(shop: Shop) -> None:
    po, _first, second = _two_bills_ahead(shop, "AHEAD-CAP", "100", "10000")
    shop.receive(po, {"quantity_received": "11"})
    _reverse_bill(shop, second)  # 1 piece of the first bill is still to come
    assert shop.balance(CLEARING) == 0
    shop.reconcile()
    shop.receive(po, {"quantity_received": "1"})
    _no_balances(shop, CLEARING, GRNI)
    shop.reconcile()


@pytest.mark.parametrize("reverse_second", [False, True])
def test_two_equal_cartons_received_in_parts(shop: Shop, reverse_second: bool) -> None:
    po, _first, second = _two_bills_ahead(shop, "PARTS", "1000", "1000")
    for quantity in ("1", "10", "1"):
        shop.receive(po, {"quantity_received": quantity})
        shop.reconcile()
    if reverse_second:
        _reverse_bill(shop, second)
    else:
        shop.receive(po, {"quantity_received": "12"})
    _no_balances(shop, CLEARING, GRNI)
    assert shop.balance(AP) == (1000 if reverse_second else 2000)
    shop.reconcile()


def test_reversal_of_an_overbilled_receipt_after_more_goods(shop: Shop) -> None:
    """The excess sits on a receipt line here, not on the order line."""
    item = shop.item("OVER")
    po = shop.order({"item_id": item, "quantity_ordered": "20", "unit_cost": "10"})
    first = shop.receive(po, {"quantity_received": "2"})
    over = shop.bill(
        {"po_receipt_line_id": first["lines"][0]["id"], "quantity": "6", "unit_price": "12"}
    )
    shop.bill({"po_item_id": po["items"][0]["id"], "quantity": "2", "unit_price": "10"})
    shop.receive(po, {"quantity_received": "2"})
    assert shop.balance(CLEARING) == Decimal("45.3333")  # 68 x 4 / 6
    _reverse_bill(shop, over)
    _no_balances(shop, CLEARING)
    assert shop.balance(AP) == 20 and shop.balance(GRNI) == 20
    shop.reconcile()


def test_clearing_check_sees_a_stranded_balance(shop: Shop) -> None:
    from app.services.payables_service import reconcile_payables

    _two_bills_ahead(shop, "SEEN", "1000", "1000")
    shop.db.execute(text("UPDATE accounts SET current_balance = current_balance + 5 "
                         "WHERE id = (SELECT default_unbilled_clearing_account_id "
                         "FROM system_settings)"))
    shop.db.commit()
    shop.db.expire_all()
    out = reconcile_payables(shop.db)
    assert not out.is_clearing_reconciled and out.clearing_variance == -5
    assert out.billed_not_received_value == 2000


# ------------------------------------------------------------------- returns against a bill


def _return_body(shop: Shop, bill: Any, item: str, quantity: str, **line: Any) -> Any:
    return {
        "vendor_id": shop.vendor,
        "vendor_bill_id": bill["id"],
        "location_id": shop.main,
        "reason": "Vendor return",
        "lines": [{"item_id": item, "quantity": quantity, **line}],
    }


def _direct_bill(shop: Shop, item: str, *lines: dict[str, Any]) -> Any:
    account = _expense_account(shop)
    return shop.bill(*({"item_id": item, "account_id": account, **line} for line in lines))


def test_return_over_two_bill_lines_is_refused(shop: Shop) -> None:
    item = _item(shop, "SPLIT")
    _receive_carton(shop, item, "2", "1000")
    bill = _direct_bill(
        shop, item, {"quantity": "5", "unit_price": "100"}, {"entry": _typed("1", "1000")}
    )
    message = _refused(shop, 409, RETURNS, _return_body(shop, bill, item, "17"))
    assert message == "Only 12 of 'SPLIT' left on this bill line; split the return"
    assert Decimal(shop.purchase_return(item, bill, quantity="12")["total_amount"]) == 1000
    assert Decimal(shop.purchase_return(item, bill, quantity="5")["total_amount"]) == 500
    shop.reconcile()


def test_the_same_goods_are_not_credited_twice(shop: Shop) -> None:
    item = _item(shop, "TWICE")
    _receive_carton(shop, item, "2", "1000")
    # The second line only keeps the bill open, so nothing else stops the return.
    bill = shop.bill(
        {"item_id": item, "account_id": _expense_account(shop), "entry": _typed("1", "1000")},
        {"account_id": _expense_account(shop), "description": "Freight", "quantity": "1",
         "unit_price": "5000"},
    )
    first = shop.purchase_return(item, bill, quantity="12")
    assert Decimal(first["total_amount"]) == 1000
    assert "returned already" in _refused(
        shop, 409, RETURNS, _return_body(shop, bill, item, "12")
    )

    # A return from before phase 33 does not name its bill line, and still counts.
    shop.db.execute(update(PurchaseReturnLine).values(vendor_bill_line_id=None))
    shop.db.commit()
    assert _refused(shop, 409, RETURNS, _return_body(shop, bill, item, "1"))

    shop.ok(f"{RETURNS}/{first['id']}/reverse", {"reason": "Wrong"})
    shop.purchase_return(item, bill, quantity="7")
    shop.db.execute(update(PurchaseReturnLine).values(vendor_bill_line_id=None))
    shop.db.commit()
    message = _refused(shop, 409, RETURNS, _return_body(shop, bill, item, "6"))
    assert message == "Only 5 of 'TWICE' left on this bill line"
    last = shop.purchase_return(item, bill, quantity="5")
    assert Decimal(last["total_amount"]) == Decimal("416.6667")
    shop.reconcile()


def test_old_return_without_a_line_counts_against_the_total(shop: Shop) -> None:
    item = _item(shop, "OLD")
    _receive_carton(shop, item, "2", "1000")
    bill = _direct_bill(
        shop, item, {"quantity": "5", "unit_price": "100"}, {"entry": _typed("1", "1000")}
    )
    shop.purchase_return(item, bill, quantity="12")
    shop.db.execute(update(PurchaseReturnLine).values(vendor_bill_line_id=None))
    shop.db.commit()
    message = _refused(shop, 409, RETURNS, _return_body(shop, bill, item, "12"))
    assert message == "Only 5 of 'OLD' left on this bill line"


@pytest.mark.parametrize("seed", range(4))
def test_random_returns_and_reversals_add_up(shop: Shop, seed: int) -> None:
    """Whatever was returned and reversed before, the credits of a fully returned line are
    exactly its total, and never more on the way."""
    rng = random.Random(seed)
    item = _item(shop, "RANDOM", "7")
    _receive_carton(shop, item, "4", "100")
    price = rng.choice(["100", "33.3333", "0.0001", "999.9999"])
    is_sale = seed % 2 == 0
    if is_sale:
        document = shop.invoice({"item_id": item, "entry": _typed("3", price)})
    else:
        document = _direct_bill(shop, item, {"entry": _typed("3", price)})
        shop.ok("/api/payables/bills", {  # keeps other credit limits out of the way
            "vendor_id": shop.vendor,
            "lines": [{"account_id": _expense_account(shop), "quantity": "1", "unit_price": "1"}],
        })
    total = Decimal(document["lines"][0]["line_total"])
    url = "/api/sales/returns" if is_sale else RETURNS
    account = AR if is_sale else AP
    posted: dict[str, tuple[int, Decimal]] = {}

    def give_back(quantity: int) -> None:
        if is_sale:
            made = shop.sales_return(document, quantity=str(quantity))
        else:
            made = shop.purchase_return(item, document, quantity=str(quantity))
        posted[made["id"]] = (quantity, Decimal(made["total_amount"]))

    for _step in range(25):
        left = 21 - sum(q for q, _credit in posted.values())
        # A paid bill takes no more returns, so the last piece of a bill waits.
        most = left if is_sale else left - 1
        if posted and (most < 1 or rng.random() < 0.45):
            chosen = rng.choice(sorted(posted))
            shop.ok(f"{url}/{chosen}/reverse", {"reason": "Wrong"})
            del posted[chosen]
        else:
            give_back(rng.randint(1, most))
        given = sum((credit for _q, credit in posted.values()), Decimal("0"))
        assert given <= total
        assert shop.balance(account) == total - given
    left = 21 - sum(q for q, _credit in posted.values())
    if left:
        give_back(left)
    assert sum(credit for _q, credit in posted.values()) == total
    assert shop.balance(account) == 0
    shop.reconcile(inventory_variance=str(_inventory_drift(shop)))


def _inventory_drift(shop: Shop) -> Decimal:
    """The known WAC rounding drift of mixed costs (docs/HANDOVER.md); not part of this test."""
    from app.services.accounting_service import reconcile_general_ledger

    shop.db.expire_all()
    return reconcile_general_ledger(shop.db).inventory_gl_variance


def test_return_credit_property() -> None:
    from app.services.unit_service import ReturnedPart, return_credit

    rng = random.Random(33)
    for _case in range(300):
        quantity = rng.randint(1, 30)
        total = Decimal(rng.choice([1, 7, 99, 9999, 1234567])) / 10_000
        parts: list[ReturnedPart] = []
        for _step in range(rng.randint(5, 60)):
            left = quantity - int(sum(p.quantity for p in parts))
            if parts and (left == 0 or rng.random() < 0.5):
                parts.pop(rng.randrange(len(parts)))
                continue
            count = Decimal(rng.randint(1, left))
            credit = return_credit(
                total=total,
                quantity=Decimal(quantity),
                returned_before=Decimal(quantity - left),
                returning=count,
                earlier=parts,
            )
            parts.append(ReturnedPart(count, credit, False))
            given = sum(p.credit for p in parts)
            assert credit >= 0 and given <= total
            if count == left:
                assert given == total


def test_a_lower_typed_price_is_not_given_back_later(shop: Shop) -> None:
    item = _item(shop, "TYPED")
    _receive_carton(shop, item)
    invoice = shop.invoice({"item_id": item, "entry": _typed("1", "1200")})
    shop.sales_return(invoice, quantity="2", return_unit_price="50")
    rest = shop.sales_return(invoice, quantity="10")
    assert Decimal(rest["total_amount"]) == 1000
    assert shop.balance(SALES_RET) == -1100 and shop.balance(AR) == 100
    shop.reconcile()


# ----------------------------------------------------------------- low prices in big packs


def test_a_cost_lost_in_rounding_is_refused(shop: Shop) -> None:
    item = _item(shop, "SCREW", "1000")
    order = {
        "vendor_id": shop.vendor,
        "destination_location_id": shop.main,
        "items": [{"item_id": item, "entry": _cost("1", "0.04")}],
    }
    message = _refused(shop, 422, "/api/purchase-orders", order)
    assert "larger base unit" in message and "would be 0." in message

    po = shop.order({"item_id": item, "entry": _cost("1", "40")})
    receive = {"lines": [{"po_item_id": po["items"][0]["id"], "entry": _cost("1", "0.04")}]}
    assert _refused(shop, 422, f"/api/purchase-orders/{po['id']}/receive", receive)
    receipt = shop.receive(po, {"entry": _cost("1")})
    bill = {
        "vendor_id": shop.vendor,
        "lines": [
            {"po_receipt_line_id": receipt["lines"][0]["id"], "entry": _typed("1", "0.04")}
        ],
    }
    assert _refused(shop, 422, "/api/payables/bills", bill)
    # Sales prices never become a cost.
    sold = shop.invoice({"item_id": item, "entry": _typed("1", "0.04")})
    assert Decimal(sold["total"]) == Decimal("0.04")


@pytest.mark.parametrize(
    ("price", "allowed"),
    # 12 pcs. 0.04 / 12 = 0.00333.. -> 0.0033 x 12 = 0.0396: exactly 1% off.
    [("0.04", True), ("0.0401", False), ("0.0399", True), ("0.0012", True), ("0.0005", False),
     ("0", True), ("1000", True)],
)
def test_one_percent_is_the_limit(shop: Shop, price: str, allowed: bool) -> None:
    item = _item(shop, "EDGE")
    body = {
        "vendor_id": shop.vendor,
        "destination_location_id": shop.main,
        "items": [{"item_id": item, "entry": _cost("1", price)}],
    }
    assert shop.send("POST", "/api/purchase-orders", body).status_code == (
        201 if allowed else 422
    )


def test_an_older_order_with_a_lost_price_can_be_finished(shop: Shop) -> None:
    item = _item(shop, "OLD-SCREW", "1000")
    po = shop.order({"item_id": item, "entry": _cost("2", "40")})
    shop.db.execute(
        text(
            "UPDATE purchase_order_items SET unit_cost = 0, entered_unit_cost = 0.04, "
            "line_total = 0.08"
        )
    )
    shop.db.commit()
    shop.db.expire_all()
    first = shop.receive(po, {"entry": _cost("1")})
    second = shop.receive(po, {"entry": _cost("1", "0.04")})
    for receipt in (first, second):
        bill = _bill_receipt(shop, receipt, _typed("1", "0.04"))
        assert Decimal(bill["total"]) == Decimal("0.04")
    assert shop.balance(AP) == Decimal("0.08") and shop.balance(INV) == 0
    _no_balances(shop, GRNI, CLEARING)
    shop.reconcile()


# -------------------------------------------------------------- whole units and base unit


def test_serialized_items_take_whole_units_only(shop: Shop) -> None:
    body = {"sku": "SER-1", "name": "Pump", "is_serialized": True}
    assert _refused(shop, 422, "/api/items", {**body, "whole_units_only": False})
    item = shop.item("SER-2", is_serialized=True, unit_of_measure="set")
    url = f"/api/items/{item}"
    assert shop.ok(url, method="GET")["whole_units_only"] is True
    assert _refused(shop, 422, url, {"whole_units_only": False}, "PATCH")
    assert shop.ok(url, {"notes": "x"}, method="PATCH")["whole_units_only"] is True

    loose = shop.item("SER-3", unit_of_measure="kg")
    changed = shop.ok(f"/api/items/{loose}", {"is_serialized": True}, method="PATCH")
    assert changed["whole_units_only"] is True


@pytest.mark.parametrize("in_cartons", [False, True])
def test_part_of_a_serialized_unit_is_not_received(shop: Shop, in_cartons: bool) -> None:
    item = _item(shop, "SER-MOVE", "3", is_serialized=True)
    # An item from before the rule.
    shop.db.execute(text("UPDATE inventory_items SET whole_units_only = false"))
    shop.db.commit()
    shop.db.expire_all()
    po = shop.order({"item_id": item, "quantity_ordered": "3", "unit_cost": "5"})
    shop.receive(po, {"quantity_received": "3"})
    store = shop.ok("/api/locations", {"code": "STORE", "name": "Store"})["id"]
    moved = shop.ok(
        "/api/transfers",
        {
            "source_location_id": shop.main,
            "dest_location_id": store,
            "dispatch_immediately": True,
            "lines": [{"item_id": item, "quantity": "3"}],
        },
    )
    line: dict[str, Any] = {"transfer_line_id": moved["lines"][0]["id"]}
    line |= {"entry": _typed("0.5")} if in_cartons else {"quantity_received": "1.5"}
    assert "whole" in _refused(
        shop, 422, f"/api/transfers/{moved['id']}/receive", {"lines": [line]}
    )
    shop.reconcile()


def test_whole_units_wait_for_open_documents(shop: Shop) -> None:
    item = shop.item("CLOTH", unit_of_measure="m")
    line = {"item_id": item, "quantity": "1.5", "unit_price": "10"}
    po = shop.order({"item_id": item, "quantity_ordered": "2.5", "unit_cost": "10"})
    draft = shop.invoice(line, post_immediately=False)
    quotation = shop.ok(
        "/api/sales/quotations", {"customer_id": shop.customer, "lines": [line]}
    )
    bill = shop.bill(
        {**line, "account_id": _expense_account(shop)}, post_immediately=False
    )
    message = _refused(shop, 409, f"/api/items/{item}", {"whole_units_only": True}, "PATCH")
    for number in (
        po["po_number"],
        draft["invoice_number"],
        quotation["quotation_number"],
        bill["bill_number"],
    ):
        assert number in message
    shop.ok(f"/api/purchase-orders/{po['id']}/cancel", {"reason": "Not needed"})
    shop.ok(f"/api/sales/quotations/{quotation['id']}", {"status": "cancelled"}, method="PATCH")
    for url in (f"/api/sales/invoices/{draft['id']}", f"/api/payables/bills/{bill['id']}"):
        assert shop.send("DELETE", url).status_code in (200, 204)
    changed = shop.ok(f"/api/items/{item}", {"whole_units_only": True}, method="PATCH")
    assert changed["whole_units_only"] is True


@pytest.mark.parametrize("column", ["quantity_quarantined", "quantity_in_transit"])
def test_base_unit_stays_while_there_is_any_stock(shop: Shop, column: str) -> None:
    item = shop.item("HELD")
    shop.db.add(InventoryBalance(item_id=uuid.UUID(item), location_id=uuid.UUID(shop.main),
                                 **{column: Decimal("1")}))
    shop.db.commit()
    message = _refused(shop, 409, f"/api/items/{item}", {"unit_of_measure": "box"}, "PATCH")
    assert "the item has stock" in message


# ------------------------------------------------------------------ limits and stale edits


def test_huge_numbers_are_refused(shop: Shop) -> None:
    item = _item(shop, "HUGE")
    account = _expense_account(shop)
    huge = "1" + "0" * 40
    order = {"vendor_id": shop.vendor, "destination_location_id": shop.main}
    lines: list[dict[str, Any]] = [
        {"entry": _cost("1", huge)},
        {"entry": _cost("9999999999", "1")},
        {"entry": _cost("2", "9999999999")},
        {"quantity_ordered": "1", "unit_cost": huge},
        {"quantity_ordered": huge, "unit_cost": "1"},
        {"quantity_ordered": "100000", "unit_cost": "1000000"},
    ]
    for line in lines:
        _refused_422(shop, "/api/purchase-orders", {**order, "items": [{"item_id": item, **line}]})
    for line in (
        {"quantity": huge, "unit_price": "1"},
        {"quantity": "1", "unit_price": huge},
        {"quantity": "100000", "unit_price": "1000000"},
        {"entry": _typed("1", huge)},
    ):
        body = {"item_id": item, "account_id": account, **line}
        _refused_422(
            shop, "/api/payables/bills", {"vendor_id": shop.vendor, "lines": [body]}
        )
        _refused_422(
            shop,
            "/api/sales/quotations",
            {"customer_id": shop.customer, "lines": [{"item_id": item, **line}]},
        )
    # Each line fits, their sum does not.
    fits = {"item_id": item, "quantity": "1", "unit_price": "9000000000"}
    _refused_422(
        shop,
        "/api/sales/quotations",
        {"customer_id": shop.customer, "lines": [fits, fits]},
    )
    # 24 letters, 25 characters in lower case.
    _refused_422(
        shop, f"/api/items/{item}/units", {"unit_code": "İ" + "a" * 23, "factor_to_base": "3"}
    )


def _refused_422(shop: Shop, url: str, body: Any) -> None:
    res = shop.send("POST", url, body)
    assert res.status_code == 422, f"{body}: {res.status_code} {res.text}"
    shop.db.rollback()


def test_stale_pack_unit_edit_is_refused(shop: Shop) -> None:
    item = shop.item("STALE")
    unit = _pack(shop, item, "carton", "12")
    url = f"/api/items/{item}/units/{unit['id']}"
    shop.ok(url, {"factor_to_base": "10", "expected_factor": "12"}, method="PATCH")
    message = _refused(
        shop, 409, url, {"is_sale_default": True, "expected_factor": "12"}, "PATCH"
    )
    assert "changed to 10 pcs" in message
    saved = shop.ok(url, {"is_sale_default": True, "expected_factor": "10"}, method="PATCH")
    assert Decimal(saved["factor_to_base"]) == 10 and saved["is_sale_default"] is True


def test_units_of_many_items_at_once(shop: Shop) -> None:
    packed, plain = _item(shop, "MANY-1"), shop.item("MANY-2")
    out = shop.ok(f"/api/items/units?item_id={packed}&item_id={plain}", method="GET")
    assert [u["unit_code"] for u in out[packed]] == ["carton"] and out[plain] == []
    assert shop.send("GET", "/api/items/units").status_code == 422
