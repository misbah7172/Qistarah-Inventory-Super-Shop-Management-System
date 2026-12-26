"""Pack units (phase 33): item units, documents typed in packs, exact line money and returns."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.accounting import Account, JournalLine
from app.models.settings import AuditLog
from tests.conftest import make_user
from tests.test_document_posting_characterization import (
    AP,
    AR,
    CLEARING,
    COGS,
    GRNI,
    INV,
    PPV,
    SALES,
    SALES_RET,
    Shop,
    cr,
    dr,
    shop,
)
from tests.test_erp_phase3_sales_ar_quotations import _make_role_client

__all__ = ["shop"]  # fixture


def _pack(shop: Shop, item: str, code: str, factor: str, **extra: Any) -> dict[str, Any]:
    body = {"unit_code": code, "factor_to_base": factor, **extra}
    return dict(shop.ok(f"/api/items/{item}/units", body))


def _item(shop: Shop, sku: str, factor: str = "12", **extra: Any) -> str:
    item = shop.item(sku, **extra)
    _pack(shop, item, "carton", factor)
    return item


def _typed(quantity: str, price: str | None = None, unit: str = "carton", **extra: Any) -> Any:
    out = {"unit_code": unit, "quantity": quantity, **extra}
    return {**out, "unit_price": price} if price is not None else out


def _cost(quantity: str, cost: str | None = None, unit: str = "carton", **extra: Any) -> Any:
    out = {"unit_code": unit, "quantity": quantity, **extra}
    return {**out, "unit_cost": cost} if cost is not None else out


def _receive_carton(shop: Shop, item: str, quantity: str = "1", cost: str = "1000") -> Any:
    po = shop.order({"item_id": item, "entry": _cost(quantity, cost)})
    return po, shop.receive(po, {"entry": _cost(quantity)})


def _bill_receipt(shop: Shop, receipt: Any, entry: Any, **extra: Any) -> Any:
    return shop.bill({"po_receipt_line_id": receipt["lines"][0]["id"], "entry": entry}, **extra)


def _expense_account(shop: Shop) -> str:
    return str(shop.db.scalar(select(Account.id).where(Account.code == "6000")))


def _refused(shop: Shop, status: int, url: str, body: Any, method: str = "POST") -> str:
    res = shop.send(method, url, body)
    assert res.status_code == status, f"{res.status_code} {res.text}"
    return str(res.json()["detail"])


def _no_balances(shop: Shop, *keys: str) -> None:
    assert {k: shop.balance(k) for k in keys} == {k: Decimal("0") for k in keys}


# ------------------------------------------------------------------------ worked examples


def test_example_a_carton_receipt_and_bill(shop: Shop) -> None:
    item = _item(shop, "PACK-A")
    _po, receipt = _receive_carton(shop, item)
    assert shop.journal(receipt["journal_entry_id"]) == [
        dr(INV, "999.9996"),
        cr(GRNI, "999.9996"),
    ]
    bill = _bill_receipt(shop, receipt, _typed("1", "1000"))
    assert shop.journal(bill["journal_entry_id"]) == [
        dr(GRNI, "999.9996"),
        dr(PPV, "0.0004"),
        cr(AP, "1000"),
    ]
    assert Decimal(bill["total"]) == 1000
    assert shop.stock(item) == ("12.0000", "83.3333")
    _no_balances(shop, GRNI)
    shop.reconcile()

    undone = shop.ok(f"/api/payables/bills/{bill['id']}/reverse", {"reason": "Wrong"})
    assert shop.journal(undone["reversal_journal_entry_id"]) == [
        cr(GRNI, "999.9996"),
        cr(PPV, "0.0004"),
        dr(AP, "1000"),
    ]
    assert shop.stock(item) == ("12.0000", "83.3333")
    _no_balances(shop, AP, PPV)
    shop.reconcile()


def test_example_b_billed_before_receipt(shop: Shop) -> None:
    item = _item(shop, "PACK-B")
    po = shop.order({"item_id": item, "entry": _cost("1", "1000")})
    bill = shop.bill({"po_item_id": po["items"][0]["id"], "entry": _typed("1", "1000")})
    assert shop.journal(bill["journal_entry_id"]) == [dr(CLEARING, "1000"), cr(AP, "1000")]
    assert Decimal(bill["lines"][0]["unreceived_excess_value"]) == 1000
    receipt = shop.receive(po, {"entry": _cost("1")})
    assert shop.journal(receipt["journal_entry_id"]) == [
        dr(INV, "999.9996"),
        cr(CLEARING, "1000"),
        dr(PPV, "0.0004"),
    ]
    _no_balances(shop, CLEARING, GRNI)
    shop.reconcile()


def test_billed_before_receipt_received_in_three_parts(shop: Shop) -> None:
    item = _item(shop, "PACK-B3")
    po = shop.order({"item_id": item, "entry": _cost("1", "1000")})
    shop.bill({"po_item_id": po["items"][0]["id"], "entry": _typed("1", "1000")})
    for quantity in ("5", "4", "3"):
        shop.receive(po, {"quantity_received": quantity})
        shop.reconcile()
    _no_balances(shop, CLEARING, GRNI)
    assert shop.balance(INV) == Decimal("999.9996") and shop.balance(PPV) == Decimal("0.0004")


def test_example_c_real_price_change(shop: Shop) -> None:
    item = _item(shop, "PACK-C")
    _po, receipt = _receive_carton(shop, item)
    bill = _bill_receipt(shop, receipt, _typed("1", "1020"))
    assert shop.journal(bill["journal_entry_id"]) == [
        dr(GRNI, "999.9996"),
        dr(INV, "20.0004"),
        cr(AP, "1020"),
    ]
    assert shop.stock(item) == ("12.0000", "85.0000")
    shop.reconcile()


def _sell_carton(shop: Shop, sku: str, price: str = "1150") -> tuple[str, Any]:
    item = _item(shop, sku)
    _receive_carton(shop, item)
    return item, shop.invoice({"item_id": item, "entry": _typed("1", price)})


def test_example_d_sale_and_its_reversal(shop: Shop) -> None:
    item, invoice = _sell_carton(shop, "PACK-D")
    assert shop.journal(invoice["journal_entry_id"]) == [
        dr(AR, "1150"),
        dr(COGS, "999.9996"),
        cr(INV, "999.9996"),
        cr(SALES, "1150"),
    ]
    line = invoice["lines"][0]
    assert (line["quantity"], line["unit_price"]) == ("12.0000", "95.8333")
    shop.reconcile()
    shop.ok(f"/api/sales/invoices/{invoice['id']}/reverse", {"reason": "Wrong"})
    _no_balances(shop, AR, COGS, SALES)
    assert shop.stock(item) == ("12.0000", "83.3333")
    shop.reconcile()


def test_example_e_returns_add_up_to_the_sale(shop: Shop) -> None:
    _item_id, invoice = _sell_carton(shop, "PACK-E")
    first = shop.sales_return(invoice, quantity="5")
    assert shop.journal(first["journal_entry_id"]) == [
        dr(INV, "416.6665"),
        cr(COGS, "416.6665"),
        dr(SALES_RET, "479.1667"),
        cr(AR, "479.1667"),
    ]
    shop.reconcile()
    second = shop.sales_return(invoice, quantity="7")
    assert shop.journal(second["journal_entry_id"]) == [
        dr(INV, "583.3331"),
        cr(COGS, "583.3331"),
        dr(SALES_RET, "670.8333"),
        cr(AR, "670.8333"),
    ]
    _no_balances(shop, AR, COGS)
    assert shop.balance(SALES_RET) == -1150  # shown as negative revenue
    shop.reconcile()


def test_example_e_returning_a_billed_carton(shop: Shop) -> None:
    item = _item(shop, "PACK-E2")
    _po, receipt = _receive_carton(shop, item)
    bill = _bill_receipt(shop, receipt, _typed("1", "1000"))
    back = shop.purchase_return(item, bill, entry=_typed("1"))
    assert shop.journal(back["journal_entry_id"]) == [
        dr(AP, "1000"),
        cr(INV, "999.9996"),
        cr(PPV, "0.0004"),
    ]
    assert back["lines"][0]["vendor_bill_line_id"] == bill["lines"][0]["id"]
    _no_balances(shop, AP, INV, PPV, GRNI)
    shop.reconcile()
    shop.ok(f"/api/payables/purchase-returns/{back['id']}/reverse", {"reason": "Undo"})
    assert shop.balance(AP) == 1000 and shop.balance(INV) == Decimal("999.9996")
    shop.reconcile()


def test_returning_an_unbilled_carton_clears_grni(shop: Shop) -> None:
    item = _item(shop, "UNBILLED")
    po, _receipt = _receive_carton(shop, item)
    back = shop.purchase_return(item, po=po, entry=_typed("1"))
    assert shop.journal(back["journal_entry_id"]) == [dr(GRNI, "999.9996"), cr(INV, "999.9996")]
    _no_balances(shop, GRNI, INV, AP)
    shop.reconcile()


def test_hundred_cartons_of_144(shop: Shop) -> None:
    item = _item(shop, "PACK-144", "144")
    _po, receipt = _receive_carton(shop, item, "100")
    assert shop.journal(receipt["journal_entry_id"]) == [
        dr(INV, "99999.36"),
        cr(GRNI, "99999.36"),
    ]
    bill = _bill_receipt(shop, receipt, _typed("100", "1000"))
    assert shop.journal(bill["journal_entry_id"]) == [
        dr(GRNI, "99999.36"),
        dr(PPV, "0.64"),
        cr(AP, "100000"),
    ]
    assert shop.stock(item) == ("14400.0000", "6.9444")
    shop.reconcile()


# ------------------------------------------------------------------------ mixed units


def test_order_cartons_receive_pieces_bill_dozens(shop: Shop) -> None:
    item = _item(shop, "MIX-1", "24")
    _pack(shop, item, "dozen", "12")
    po = shop.order({"item_id": item, "entry": _cost("1", "2000")})
    first = shop.receive(po, {"quantity_received": "10"})
    second = shop.receive(po, {"quantity_received": "14"})
    # Pieces of a 2,000.00 carton: 83.3333 each.
    assert shop.balance(INV) == Decimal("1999.9992")
    bill = shop.bill(
        {"po_receipt_line_id": first["lines"][0]["id"], "quantity": "10", "unit_price": "83.3333"},
        {"po_receipt_line_id": second["lines"][0]["id"], "entry": _typed("1", "1000", "dozen")},
    )
    assert shop.journal(bill["journal_entry_id"])[-1] == cr(AP, "1833.333")
    shop.reconcile()
    shop.bill({"po_receipt_line_id": second["lines"][0]["id"], "quantity": "2",
               "unit_price": "83.3333"})
    _no_balances(shop, GRNI, CLEARING)
    shop.reconcile()
    detail = shop.ok(f"/api/purchase-orders/{po['id']}", method="GET")
    assert detail["items"][0]["quantity_billed"] == "24.0000"


def test_over_receive_and_over_bill_in_another_unit(shop: Shop) -> None:
    item = _item(shop, "MIX-2")
    _pack(shop, item, "box", "6")
    po = shop.order({"item_id": item, "entry": _cost("1", "1000")})
    url = f"/api/purchase-orders/{po['id']}/receive"
    line = {"po_item_id": po["items"][0]["id"], "entry": _cost("3", unit="box")}
    assert shop.send("POST", url, {"lines": [line]}).status_code in (409, 422)
    receipt = shop.receive(
        po,
        {"entry": _cost("3", unit="box")},
        allow_over_receive=True,
        over_receive_reason="Free box kept",
    )
    # A box takes its price from the carton: 500.00.
    assert receipt["lines"][0]["entry"]["unit_cost"] == "500.0000"
    assert receipt["lines"][0]["quantity_received"] == "18.0000"
    bill = _bill_receipt(shop, receipt, _typed("2", "1000"))  # 24 pieces, 18 received
    line = bill["lines"][0]
    assert (line["matched_receipt_qty"], line["unreceived_excess_qty"]) == ("18.0000", "6.0000")
    assert line["unreceived_excess_value"] == "500.0000"
    assert shop.journal(bill["journal_entry_id"]) == [
        dr(GRNI, "1499.9994"),
        dr(CLEARING, "500"),
        dr(PPV, "0.0006"),
        cr(AP, "2000"),
    ]
    shop.reconcile()
    undone = shop.ok(f"/api/payables/bills/{bill['id']}/reverse", {"reason": "Wrong"})
    assert undone["status"] == "reversed"
    _no_balances(shop, AP, CLEARING, PPV)
    shop.reconcile()


def test_a_middle_return_reversed_still_adds_up(shop: Shop) -> None:
    _item_id, invoice = _sell_carton(shop, "MID-RET", "1000")
    shop.sales_return(invoice, quantity="1")
    middle = shop.sales_return(invoice, quantity="1")
    shop.sales_return(invoice, quantity="1")
    shop.ok(f"/api/sales/returns/{middle['id']}/reverse", {"reason": "Undo"})
    shop.sales_return(invoice, quantity="10")
    _no_balances(shop, AR)
    shop.reconcile()


def test_typed_return_price_is_per_pack(shop: Shop) -> None:
    _item_id, invoice = _sell_carton(shop, "RET-PRICE")
    back = shop.sales_return(invoice, entry=_typed("0.5", "1000"))
    assert shop.journal(back["journal_entry_id"])[2:] == [dr(SALES_RET, "500"), cr(AR, "500")]
    assert back["lines"][0]["quantity"] == "6.0000"


def test_mixed_cost_drift_is_the_wac_rounding_and_not_hidden(shop: Shop) -> None:
    """Existing limit (not caused by packs): the average cost has 4 decimals, so stock value and
    ledger can differ by up to 0.00005 x quantity for each change of the average."""
    item = _item(shop, "DRIFT")
    po = shop.order({"item_id": item, "quantity_ordered": "100", "unit_cost": "10"})
    shop.receive(po, {"quantity_received": "100"})
    _receive_carton(shop, item)
    assert shop.stock(item) == ("112.0000", "17.8571")
    assert Decimal("0.0044") <= Decimal("0.00005") * 112
    shop.reconcile(inventory_variance="-0.0044")


def test_advance_cap_is_the_typed_total(shop: Shop) -> None:
    item = _item(shop, "ADV")
    po = shop.order({"item_id": item, "entry": _cost("1", "1000")})
    assert Decimal(po["total_cost"]) == 1000 and po["items"][0]["line_total"] == "1000.0000"
    summary = shop.ok("/api/purchase-orders", method="GET")[0]
    assert Decimal(summary["total_cost"]) == 1000
    # Pieces x price of a piece would allow only 999.9996.
    url = f"/api/purchase-orders/{po['id']}/advances"
    _refused(shop, 409, url, {"amount": "1000.01"})
    shop.ok(url, {"amount": "1000"})
    shop.reconcile()


# ------------------------------------------------------------------------ units on lines


def test_factor_edit_affects_new_lines_only(shop: Shop) -> None:
    item = shop.item("FACTOR")
    unit = _pack(shop, item, "carton", "12")
    po = shop.order({"item_id": item, "entry": _cost("2", "1000", unit_factor="12")})
    shop.ok(f"/api/items/{item}/units/{unit['id']}", {"factor_to_base": "10"}, method="PATCH")
    body = {
        "vendor_id": shop.vendor,
        "items": [{"item_id": item, "entry": _cost("1", "1000", unit_factor="12")}],
    }
    detail = _refused(shop, 409, "/api/purchase-orders", body)
    assert detail == "Carton is now 10 pcs for 'FACTOR', check the line"
    receipt = shop.receive(po, {"entry": _cost("1", unit_factor="12")})
    assert receipt["lines"][0]["quantity_received"] == "12.0000"
    # Switched off: the open order can still be finished, new documents cannot use it.
    shop.ok(f"/api/items/{item}/units/{unit['id']}", {"is_active": False}, method="PATCH")
    shop.receive(po, {"entry": _cost("1")})
    del body["items"][0]["entry"]["unit_factor"]
    assert "switched off" in _refused(shop, 422, "/api/purchase-orders", body)
    assert shop.stock(item)[0] == "24.0000"
    shop.reconcile()


def test_one_form_per_line(shop: Shop) -> None:
    item = _item(shop, "FORM")
    po = {"vendor_id": shop.vendor, "destination_location_id": shop.main}
    sale = {"customer_id": shop.customer, "location_id": shop.main}
    move = {"source_location_id": shop.main, "dest_location_id": shop.main}
    for url, head, key, lines in (
        ("/api/purchase-orders", po, "items", {"quantity_ordered": "12", "entry": _cost("1")}),
        ("/api/purchase-orders", po, "items", {"unit_cost": "5", "entry": _cost("1", "60")}),
        ("/api/sales/invoices", sale, "lines", {"quantity": "12", "entry": _typed("1", "1")}),
        ("/api/sales/invoices", sale, "lines", {"unit_price": "5", "entry": _typed("1", "60")}),
        ("/api/sales/invoices", sale, "lines", {}),
        ("/api/sales/quotations", sale, "lines", {"quantity": "12", "entry": _typed("1", "1")}),
        ("/api/transfers", move, "lines", {"quantity": "12", "entry": _typed("1")}),
        # A price in the transfer entry, or an unknown key, is not silently ignored.
        ("/api/transfers", move, "lines", {"entry": _typed("1", "5")}),
    ):
        res = shop.send("POST", url, {**head, key: [{"item_id": item, **lines}]})
        assert res.status_code == 422, (url, lines, res.text)


def test_database_refuses_a_mixed_line(shop: Shop) -> None:
    item = _item(shop, "CHECK")
    shop.order({"item_id": item, "entry": _cost("1", "1000")})
    for change in (
        "quantity_ordered = 13",
        "entered_quantity = 2",
        "unit_factor = NULL",
        "entered_unit_cost = NULL",
    ):
        with pytest.raises(IntegrityError):
            shop.db.execute(text(f"UPDATE purchase_order_items SET {change}"))
        shop.db.rollback()


def test_fractions(shop: Shop) -> None:
    pieces = _item(shop, "FRAC-PCS")
    po = shop.order({"item_id": pieces, "entry": _cost("0.5", "1000")})
    assert po["items"][0]["quantity_ordered"] == "6.0000"
    assert po["items"][0]["line_total"] == "500.0000"

    def refused(item: str, quantity: str) -> str:
        body = {
            "vendor_id": shop.vendor,
            "items": [{"item_id": item, "entry": _cost(quantity, "1")}],
        }
        return _refused(shop, 422, "/api/purchase-orders", body)

    assert "whole number" in refused(pieces, "0.3")
    weight = shop.item("FRAC-KG", unit_of_measure="kg")
    assert shop.ok(f"/api/items/{weight}", method="GET")["whole_units_only"] is False
    _pack(shop, weight, "sack", "0.333333")
    assert "4 decimals" in _refused(
        shop,
        422,
        "/api/purchase-orders",
        {
            "vendor_id": shop.vendor,
            "items": [{"item_id": weight, "entry": _cost("1", "1", "sack")}],
        },
    )


def test_serials_count_pieces(shop: Shop) -> None:
    item = _item(shop, "SER", "2", is_serialized=True)
    po = shop.order({"item_id": item, "entry": _cost("1", "100")})
    url = f"/api/purchase-orders/{po['id']}/receive"
    line = {"po_item_id": po["items"][0]["id"], "entry": _cost("1")}
    res = shop.send("POST", url, {"lines": [{**line, "serial_numbers": ["S1"]}]})
    assert res.status_code == 422, res.text
    shop.receive(po, {"entry": _cost("1"), "serial_numbers": ["S1", "S2"]})
    invoice = shop.invoice(
        {"item_id": item, "entry": _typed("1", "150"), "serial_numbers": ["S1", "S2"]}
    )
    assert sorted(invoice["lines"][0]["serial_numbers"]) == ["S1", "S2"]
    shop.reconcile()


def test_transfer_in_cartons(shop: Shop) -> None:
    item = _item(shop, "MOVE")
    _receive_carton(shop, item, "2")
    store = shop.ok("/api/locations", {"code": "STORE", "name": "Store"})["id"]
    moved = shop.ok(
        "/api/transfers",
        {
            "source_location_id": shop.main,
            "dest_location_id": store,
            "dispatch_immediately": True,
            "lines": [{"item_id": item, "entry": _typed("2")}],
        },
    )
    line = moved["lines"][0]
    assert line["quantity_dispatched"] == "24.0000"
    assert line["entry"] == {"unit_code": "carton", "unit_factor": "12.000000",
                             "quantity": "2.0000"}
    shop.reconcile()
    url = f"/api/transfers/{moved['id']}/receive"
    shop.ok(url, {"lines": [{"transfer_line_id": line["id"], "entry": _typed("1")}]})
    done = shop.ok(url, {"lines": [{"transfer_line_id": line["id"], "quantity_received": "12"}]})
    assert done["status"] == "received"
    assert done["receipts"][0]["lines"][0]["quantity_received"] == "12.0000"
    shop.reconcile()


def test_quick_sale_in_cartons(shop: Shop) -> None:
    item = _item(shop, "QUICK")
    _receive_carton(shop, item)
    sale = shop.ok(
        "/api/sales/quick-sale",
        {
            "location_id": shop.main,
            "amount_tendered": "2000",
            "lines": [{"item_id": item, "entry": _typed("1", "1150")}],
        },
    )
    assert Decimal(sale["change_due"]) == 850
    assert sale["invoice"]["lines"][0]["entry"]["quantity"] == "1.0000"
    _no_balances(shop, AR)
    shop.reconcile()


def test_recurring_uses_the_factor_of_the_day(shop: Shop) -> None:
    item = shop.item("REPEAT", item_type="service", unit_of_measure="month")
    unit = _pack(shop, item, "year", "12")
    start = shop.db.scalar(text("SELECT start_date FROM fiscal_years ORDER BY 1 LIMIT 1"))
    template = shop.ok(
        "/api/recurring/templates",
        {
            "name": "Yearly",
            "template_type": "sales_invoice",
            "frequency": "monthly",
            "start_date": start.isoformat(),
            "payload": {
                "customer_id": shop.customer,
                "lines": [{"item_id": item, "entry": _typed("1", "1200", "year")}],
            },
        },
    )
    assert _refused(shop, 409, f"/api/items/{item}/units/{unit['id']}", None, "DELETE")
    shop.ok(f"/api/items/{item}/units/{unit['id']}", {"factor_to_base": "13"}, method="PATCH")
    run = shop.ok(
        "/api/recurring/run-due",
        {"as_of": start.isoformat(), "template_id": template["id"]},
    )
    assert run["errors"] == []
    draft = shop.ok(f"/api/sales/invoices/{run['generated'][0]['document_id']}", method="GET")
    assert draft["status"] == "draft"
    assert draft["lines"][0]["quantity"] == "13.0000" and Decimal(draft["total"]) == 1200


# ------------------------------------------------------------------------ round trips


def _saved(shop: Shop, url: str) -> tuple[str, list[dict[str, Any]]]:
    """Total and lines (without their ids) as the database has them."""
    shop.db.expire_all()
    doc = shop.ok(url, method="GET")
    return doc["total"], [{k: v for k, v in x.items() if k != "id"} for x in doc["lines"]]


@pytest.mark.parametrize("kind", ["quotations", "invoices"])
def test_edit_and_save_unchanged(shop: Shop, kind: str) -> None:
    item = shop.item("TRIP")
    unit = _pack(shop, item, "carton", "12")
    created = shop.ok(
        f"/api/sales/{kind}",
        {
            "customer_id": shop.customer,
            "location_id": shop.main,
            "lines": [
                {"item_id": item, "entry": _typed("2", "1000"), "discount_percent": "3"},
                {"item_id": item, "quantity": "5", "unit_price": "95.5"},
            ],
        },
    )
    url = f"/api/sales/{kind}/{created['id']}"
    before = _saved(shop, url)
    assert before[1][0]["entry"] == {
        "unit_code": "carton",
        "unit_factor": "12.000000",
        "quantity": "2.0000",
        "unit_price": "1000.0000",
    }
    assert created["lines"][1]["entry"] is None
    lines = [
        {
            "item_id": line["item_id"],
            "description": line["description"],
            "discount_percent": line["discount_percent"],
            **(
                {"entry": line["entry"]}
                if line["entry"]
                else {"quantity": line["quantity"], "unit_price": line["unit_price"]}
            ),
        }
        for line in created["lines"]
    ]
    shop.ok(url, {"lines": lines}, method="PATCH")
    assert _saved(shop, url) == before

    # The draft keeps its factor when the item's carton changes; other factors are refused.
    shop.ok(f"/api/items/{item}/units/{unit['id']}", {"factor_to_base": "10"}, method="PATCH")
    shop.ok(url, {"lines": lines}, method="PATCH")
    assert _saved(shop, url) == before
    lines[0]["entry"] = {**lines[0]["entry"], "unit_factor": "11"}
    _refused(shop, 409, url, {"lines": lines}, "PATCH")
    del lines[0]["entry"]["unit_factor"]
    saved = shop.ok(url, {"lines": lines}, method="PATCH")
    assert saved["lines"][0]["quantity"] == "20.0000"


def test_quotation_converts_with_its_units(shop: Shop) -> None:
    item = _item(shop, "CONVERT")
    _receive_carton(shop, item)
    quote = shop.ok(
        "/api/sales/quotations",
        {
            "customer_id": shop.customer,
            "location_id": shop.main,
            "lines": [{"item_id": item, "entry": _typed("1", "1150")}],
        },
    )
    invoice = shop.ok(
        f"/api/sales/quotations/{quote['id']}/convert-to-invoice", {"post_immediately": True}
    )
    assert invoice["lines"][0]["entry"] == quote["lines"][0]["entry"]
    assert shop.journal(invoice["journal_entry_id"])[0] == dr(AR, "1150")
    shop.reconcile()


def test_draft_bill_keeps_its_units_when_posted(shop: Shop) -> None:
    item = _item(shop, "DRAFT-BILL")
    _po, receipt = _receive_carton(shop, item)
    draft = _bill_receipt(shop, receipt, _typed("1", "1000"), post_immediately=False)
    assert draft["status"] == "draft" and draft["lines"][0]["entry"]["quantity"] == "1.0000"
    posted = shop.ok(f"/api/payables/bills/{draft['id']}/post", {})
    assert posted["lines"][0]["entry"] == draft["lines"][0]["entry"]
    assert shop.journal(posted["journal_entry_id"])[-1] == cr(AP, "1000")
    shop.reconcile()


def test_edit_a_draft_bill_unchanged(shop: Shop) -> None:
    item = _item(shop, "BILL-TRIP", "24")
    dozen = _pack(shop, item, "dozen", "12")
    _po, receipt = _receive_carton(shop, item)
    source = {"po_receipt_line_id": receipt["lines"][0]["id"]}
    draft = shop.bill(
        {**source, "entry": _typed("2", "500", "dozen")},
        {"account_id": _expense_account(shop), "quantity": "3", "unit_price": "1.5"},
        post_immediately=False,
    )
    url = f"/api/payables/bills/{draft['id']}"
    before = _saved(shop, url)
    assert before[1][0]["entry"]["unit_code"] == "dozen"
    # The dozen is not the unit of the receipt and is changed on the item meanwhile.
    shop.ok(f"/api/items/{item}/units/{dozen['id']}", {"factor_to_base": "6"}, method="PATCH")
    first, second = before[1]
    lines = [
        {**source, "description": first["description"], "entry": first["entry"]},
        {k: second[k] for k in ("account_id", "description", "quantity", "unit_price")},
    ]
    shop.ok(url, {"lines": lines}, method="PATCH")
    assert _saved(shop, url) == before


def test_idempotency_covers_the_entry(shop: Shop) -> None:
    item = _item(shop, "IDEM")
    _receive_carton(shop, item, "3")

    def sell(quantity: str, key: str = "same-key") -> Any:
        return shop.http.post(
            "/api/sales/invoices",
            headers={"Idempotency-Key": key},
            json={
                "customer_id": shop.customer,
                "location_id": shop.main,
                "post_immediately": True,
                "lines": [{"item_id": item, "entry": _typed(quantity, "1150")}],
            },
        )

    first, again = sell("1"), sell("1")
    assert first.status_code == 201 and again.json()["id"] == first.json()["id"]
    assert sell("2").status_code == 409
    assert shop.stock(item)[0] == "24.0000"


# ------------------------------------------------------------------------ item units


def test_unit_management(shop: Shop) -> None:
    item = shop.item("CRUD")
    url = f"/api/items/{item}/units"
    carton = _pack(shop, item, " Carton ", "12", is_purchase_default=True)
    assert carton["unit_code"] == "carton"
    pallet = _pack(shop, item, "pallet", "480", is_purchase_default=True, is_sale_default=True)
    units = {u["unit_code"]: u for u in shop.ok(f"/api/items/{item}", method="GET")["units"]}
    assert not units["carton"]["is_purchase_default"] and units["pallet"]["is_purchase_default"]
    for body, status in (
        ({"unit_code": "PCS", "factor_to_base": "5"}, 422),
        ({"unit_code": "one", "factor_to_base": "1"}, 422),
        ({"unit_code": "zero", "factor_to_base": "0"}, 422),
        ({"unit_code": "carton", "factor_to_base": "24"}, 409),
    ):
        _refused(shop, status, url, body)
    off = shop.ok(f"{url}/{pallet['id']}", {"is_active": False}, method="PATCH")
    assert not off["is_purchase_default"] and not off["is_sale_default"]
    _refused(shop, 422, f"{url}/{pallet['id']}", {"is_sale_default": True}, "PATCH")
    other = shop.item("CRUD-2")
    _refused(shop, 404, f"/api/items/{other}/units/{pallet['id']}", None, "DELETE")
    assert shop.send("DELETE", f"{url}/{pallet['id']}").status_code == 204
    shop.order({"item_id": item, "entry": _cost("1", "1")})
    _refused(shop, 409, f"{url}/{carton['id']}", None, "DELETE")
    actions = list(
        shop.db.scalars(select(AuditLog.action).where(AuditLog.action.like("item_unit.%")))
    )
    assert sorted(actions) == [
        "item_unit.create",
        "item_unit.create",
        "item_unit.delete",
        "item_unit.update",
    ]


def test_unit_permissions(shop: Shop) -> None:
    item = _item(shop, "PERM")
    make_user(shop.db, username="unit_viewer", role="viewer")
    viewer = _make_role_client("unit_viewer")
    url = f"/api/items/{item}/units"
    assert viewer.get(url).status_code == 200
    body = {"unit_code": "box", "factor_to_base": "6"}
    assert viewer.post(url, json=body).status_code == 403
    unit = viewer.get(url).json()[0]["id"]
    assert viewer.patch(f"{url}/{unit}", json={"factor_to_base": "6"}).status_code == 403
    assert viewer.delete(f"{url}/{unit}").status_code == 403


def test_base_unit_is_fixed_once_used(shop: Shop) -> None:
    free = shop.item("BASE-FREE")
    shop.ok(f"/api/items/{free}", {"unit_of_measure": "kg"}, method="PATCH")
    packed = _item(shop, "BASE-PACK")
    ordered = shop.item("BASE-PO")
    shop.order({"item_id": ordered, "quantity_ordered": "1", "unit_cost": "1"})
    for item in (packed, ordered):
        url = f"/api/items/{item}"
        assert "cannot change" in _refused(shop, 409, url, {"unit_of_measure": "kg"}, "PATCH")
        shop.ok(url, {"unit_of_measure": "pcs", "name": "Same unit"}, method="PATCH")


def test_whole_units_only_needs_whole_stock(shop: Shop) -> None:
    item = shop.item("WHOLE", unit_of_measure="kg")
    po = shop.order({"item_id": item, "quantity_ordered": "2.5", "unit_cost": "4"})
    shop.receive(po, {"quantity_received": "2.5"})
    url = f"/api/items/{item}"
    _refused(shop, 409, url, {"whole_units_only": True}, "PATCH")
    shop.invoice({"item_id": item, "quantity": "0.5", "unit_price": "9"})
    assert shop.ok(url, {"whole_units_only": True}, method="PATCH")["whole_units_only"] is True


def test_variants_copy_the_pack_units(shop: Shop) -> None:
    source = _item(shop, "PAN", item_type="goods", unit_of_measure="set", whole_units_only=True)
    old = _pack(shop, source, "crate", "5")
    shop.ok(f"/api/items/{source}/units/{old['id']}", {"is_active": False}, method="PATCH")
    axes = [{"key": "size", "values": ["20", "24"]}]
    preview = shop.ok(f"/api/items/{source}/variants/preview", {"axes": axes})
    rows = [{k: r[k] for k in ("attributes", "sku", "name")} for r in preview["rows"]]
    made = shop.ok(f"/api/items/{source}/variants/generate", {"axes": axes, "variants": rows})
    assert len(made["created"]) == 2
    for variant in made["created"]:
        item = shop.ok(f"/api/items/{variant['id']}", method="GET")
        assert item["whole_units_only"] is True
        assert [(u["unit_code"], u["factor_to_base"]) for u in item["units"]] == [
            ("carton", "12.000000")
        ]


def test_settings_unit_in_use_stays(shop: Shop) -> None:
    shop.ok("/api/settings/units", {"unit": "carton"})
    _item(shop, "SETTING")
    assert shop.send("DELETE", "/api/settings/units/carton").status_code == 409


# ------------------------------------------------------------------------ costs:read


def test_typed_cost_is_hidden_and_refused_without_costs_read(shop: Shop) -> None:
    item = _item(shop, "HIDE")
    po, _receipt = _receive_carton(shop, item)
    make_user(shop.db, username="unit_keeper", role="warehouse_keeper")
    keeper = _make_role_client("unit_keeper")
    seen = keeper.get(f"/api/purchase-orders/{po['id']}")
    assert seen.status_code == 200, seen.text
    body = seen.json()
    for entry in (body["items"][0]["entry"], body["receipts"][0]["lines"][0]["entry"]):
        assert entry["quantity"] == "1.0000" and entry["unit_cost"] is None
    order = shop.order({"item_id": item, "entry": _cost("1", "1000")})
    url = f"/api/purchase-orders/{order['id']}/receive"
    line = {"po_item_id": order["items"][0]["id"]}
    res = keeper.post(url, json={"lines": [{**line, "entry": _cost("1", "5")}]})
    assert res.status_code == 403 and "entry.unit_cost" in res.json()["detail"]
    ok = keeper.post(url, json={"lines": [{**line, "entry": _cost("1")}]})
    assert ok.status_code in (200, 201), ok.text
    assert ok.json()["receipts"][0]["lines"][0]["entry"]["unit_cost"] is None


def test_no_unbalanced_journal(shop: Shop, client: TestClient, db_session: Session) -> None:
    """Awkward factors and prices on every document of one item."""
    _ = client
    item = _item(shop, "ODD", "7")
    _po, receipt = _receive_carton(shop, item, "3", "99.99")
    bill = _bill_receipt(shop, receipt, _typed("3", "99.99"))
    shop.purchase_return(item, bill, quantity="4")
    invoice = shop.invoice(
        {"item_id": item, "entry": _typed("2", "123.45"), "discount_percent": "7.5"}
    )
    for quantity in ("3", "5", "6"):
        shop.sales_return(invoice, quantity=quantity)
    _no_balances(shop, AR, GRNI)
    totals: dict[uuid.UUID, Decimal] = {}
    for row in db_session.scalars(select(JournalLine)):
        entry = row.journal_entry_id
        totals[entry] = totals.get(entry, Decimal("0")) + row.debit - row.credit
    assert set(totals.values()) == {Decimal("0")}
    shop.reconcile()
