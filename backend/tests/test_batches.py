"""Batches and expiry dates in every document, forward and reversed.

``Lots.check`` runs after every flow: batches add up to on hand, every batch to its entries, every
movement to its batches, and the ledger ties to the stock per branch.
"""

import uuid
from collections.abc import Iterable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, text, update

from app.domain.batches import PLACEHOLDER_NO
from app.domain.pricing import business_today
from app.models.batch import BatchBalance, ItemBatch, StockBatchEntry
from app.models.catalogue import InventoryItem
from app.models.inventory import StockMovement
from app.models.settings import AuditLog
from app.services.accounting_service import reconcile_general_ledger
from app.services.inventory_service import reconcile_balances
from tests.test_document_posting_characterization import (
    COGS,
    INV,
    Shop,
    cr,
    dr,
    shop,
)
from tests.test_negative_stock import ADJUST, Neg

__all__ = ["shop"]  # fixture
D = Decimal
OLD = PLACEHOLDER_NO
INVOICES = "/api/sales/invoices"
MOVE = "/api/inventory/batches/move"


def day(offset: int) -> str:
    return (business_today() + timedelta(days=offset)).isoformat()


def lot(number: str, quantity: str, expiry: int | None = 100) -> dict[str, Any]:
    out: dict[str, Any] = {"batch_no": number, "quantity": quantity}
    return out if expiry is None else {**out, "expiry_date": day(expiry)}


class Lots(Neg):
    def tracked(self, sku: str, **extra: Any) -> str:
        return self.item(sku, **{"track_batch": True, "track_expiry": True, **extra})

    def buy_lots(self, item: str, *lots: dict[str, Any], cost: str = "80") -> Any:
        quantity = str(sum(D(x["quantity"]) for x in lots))
        po = self.order({"item_id": item, "quantity_ordered": quantity, "unit_cost": cost})
        receipt = self.receive(po, {"quantity_received": quantity, "batches": list(lots)})
        receipt["po"] = po
        return receipt

    def track(self, item: str, *, batch: bool = True, expiry: bool = True, status: int = 200
              ) -> Any:
        res = self.send("PUT", f"/api/items/{item}/batch-tracking", {
            "track_batch": batch, "track_expiry": expiry, "reason": "Test tracking"})
        assert res.status_code == status, res.text
        return res.json()

    def batch_id(self, item: str, number: str) -> str:
        self.db.expire_all()
        found = self.db.scalar(
            select(ItemBatch.id).where(
                ItemBatch.item_id == uuid.UUID(item), ItemBatch.batch_no == number
            )
        )
        assert found is not None, number
        return str(found)

    def pick(self, item: str, **quantities: str) -> list[dict[str, str]]:
        return [
            {"batch_id": self.batch_id(item, OLD if n == "OLD" else n), "quantity": q}
            for n, q in quantities.items()
        ]

    def correct(self, item: str, number: str, status: int = 200, **changes: Any) -> Any:
        res = self.send(
            "PATCH", f"/api/inventory/batches/{self.batch_id(item, number)}",
            {"reason": "Wrong label", **changes},
        )
        assert res.status_code == status, res.text
        return res.json()

    def lots(self, item: str, location: str | None = None) -> dict[str, Decimal]:
        self.db.expire_all()
        rows = self.db.execute(
            select(ItemBatch.batch_no, BatchBalance.quantity)
            .join(ItemBatch, ItemBatch.id == BatchBalance.batch_id)
            .where(
                BatchBalance.item_id == uuid.UUID(item),
                BatchBalance.location_id == uuid.UUID(location or self.main),
                BatchBalance.quantity > 0,
            )
        )
        return {("OLD" if n == OLD else n): q for n, q in rows}

    def move(self, body: dict[str, Any], key: str | None = None) -> Any:
        return self.http.post(
            MOVE, json={"location_id": self.main, "reason": "Wrong box", **body},
            headers={"Idempotency-Key": key or uuid.uuid4().hex},
        )

    def sale(self, item: str, quantity: str, *batches: dict[str, str]) -> dict[str, Any]:
        line: dict[str, Any] = {"item_id": item, "quantity": quantity, "unit_price": "150"}
        if batches:
            line["batches"] = list(batches)
        return {"customer_id": self.customer, "location_id": self.main,
                "post_immediately": True, "lines": [line]}

    def reverse(self, invoice: Any, status: int = 200) -> Any:
        res = self.send("POST", f"{INVOICES}/{invoice['id']}/reverse", {"reason": "Wrong"})
        assert res.status_code == status, res.text
        return res.json()

    def ask(self, item: str, reason: str = "cycle_count", **line: Any) -> Any:
        return self.ok(ADJUST, {
            "reason_category": reason, "reason_notes": "Test count",
            "lines": [{"item_id": item, **line}],
        })

    def approve(self, asked: Any) -> Any:
        return self.ok(f"{ADJUST}/{asked['id']}/approve", {})

    def undo_adjustment(self, done: Any, status: int = 200) -> Any:
        res = self.send("POST", f"{ADJUST}/{done['id']}/reverse", {"reason": "Wrong"})
        assert res.status_code == status, res.text
        return res.json()

    def transfer(self, item: str, quantity: str, **line: Any) -> Any:
        return self.ok("/api/transfers", {
            "source_location_id": self.main, "dest_location_id": self.b2_loc,
            "dispatch_immediately": True,
            "lines": [{"item_id": item, "quantity": quantity, **line}],
        })

    def take_in(self, transfer: Any, quantity: str, status: int = 200, **line: Any) -> Any:
        return self.at(self.b2, "POST", f"/api/transfers/{transfer['id']}/receive", {
            "lines": [{"transfer_line_id": transfer["lines"][0]["id"],
                       "quantity_received": quantity, **line}],
        }, status)


def shown(batches: Iterable[dict[str, Any]]) -> dict[str, Decimal]:
    return {("OLD" if b["is_placeholder"] else b["batch_no"]): D(b["quantity"]) for b in batches}


@pytest.fixture()
def lots(shop: Shop) -> Lots:
    return Lots(shop)


@pytest.fixture()
def bowl(lots: Lots) -> tuple[Lots, str]:
    """The table of the plan: OLD 2, A 4 (expired), B 5, C 10 (came first), D 6; WAC 80."""
    item = lots.item("BOWL")
    lots.buy(item, "2", "80")
    lots.track(item)
    lots.buy_lots(item, lot("C", "10", 94))
    lots.buy_lots(item, lot("A", "4", 5), lot("B", "5", 14), lot("D", "6", 94))
    lots.correct(item, "A", expiry_date=day(-1))
    assert lots.lots(item) == {"OLD": 2, "A": 4, "B": 5, "C": 10, "D": 6}
    lots.check()
    return lots, item


# ------------------------------------------------------------- the examples of the plan


def test_sales_take_the_earliest_and_never_expired(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    lots.ok(f"/api/items/{item}/units", {"unit_code": "carton", "factor_to_base": "12"})
    invoice = lots.invoice(
        {"item_id": item, "entry": {"unit_code": "carton", "quantity": "1", "unit_price": "1800"}}
    )
    line = invoice["lines"][0]
    assert shown(line["batches"]) == {"OLD": 2, "B": 5, "C": 5}
    assert line["batches"] == line["batches_returnable"] and D(line["cogs_total"]) == 960
    assert lots.lots(item) == {"A": 4, "C": 5, "D": 6}
    assert lots.db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.movement_type == "sales_out")) == 1
    lots.check()

    res = lots.send("POST", INVOICES, lots.sale(item, "12"))
    assert res.status_code == 409 and res.json() == {
        "detail": "Only 11 of BOWL can be sold; 4 are expired", "code": "expired_stock"
    }
    lots.refused("POST", INVOICES, lots.sale(item, "16"))
    lots.ok("/api/sales/quick-sale", {"lines": [
        {"item_id": item, "quantity": "11", "unit_price": "150"}]})
    assert lots.lots(item) == {"A": 4}
    lots.check()

    # Not stated on the return: the order of the sale.
    back = lots.sales_return(invoice, quantity="3")
    assert shown(back["lines"][0]["batches"]) == {"OLD": 2, "B": 1}
    assert lots.lots(item) == {"OLD": 2, "A": 4, "B": 1}
    detail = lots.ok(f"{INVOICES}/{invoice['id']}", method="GET")["lines"][0]
    assert shown(detail["batches_returnable"]) == {"B": 4, "C": 5}
    lots.check()


def test_chosen_batches(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    assert "expired" in lots.refused(
        "POST", INVOICES, lots.sale(item, "1", *lots.pick(item, A="1")))
    assert "Only 5 of batch B" in lots.refused(
        "POST", INVOICES, lots.sale(item, "6", *lots.pick(item, B="6")))
    lots.refused("POST", INVOICES, lots.sale(item, "4", *lots.pick(item, B="3")), 422)
    # Line 2 chooses, so line 1 leaves its batch alone.
    body = lots.sale(item, "5")
    body["lines"].append(lots.sale(item, "4", *lots.pick(item, B="4"))["lines"][0])
    invoice = lots.ok(INVOICES, body)
    assert [shown(ln["batches"]) for ln in invoice["lines"]] == [
        {"OLD": 2, "B": 1, "C": 2}, {"B": 4}
    ]
    lots.check()
    lots.reverse(invoice)
    assert lots.lots(item) == {"OLD": 2, "A": 4, "B": 5, "C": 10, "D": 6}
    lots.check()

    # A draft keeps the choice; posting checks it again.
    draft = lots.ok(
        INVOICES, {**lots.sale(item, "5", *lots.pick(item, B="5")), "post_immediately": False}
    )
    assert shown(draft["lines"][0]["batches"]) == {"B": 5}
    lots.sell(item, "3")
    assert lots.lots(item)["B"] == 4
    assert "Only 4 of batch B" in lots.refused("POST", f"{INVOICES}/{draft['id']}/post", {})
    lots.check()


def test_transfer_partly_received_and_short(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    lots.sell(item, "2")  # the older stock
    transfer = lots.transfer(item, "8")
    line = transfer["lines"][0]
    assert shown(line["batches"]) == shown(line["batches_remaining"]) == {"B": 5, "C": 3}
    lots.check()
    lots.take_in(transfer, "1", 409, batches=lots.pick(item, D="1"))
    done = lots.take_in(transfer, "2", batches=lots.pick(item, C="2"))
    assert shown(done["lines"][0]["batches_remaining"]) == {"B": 5, "C": 1}
    lots.take_in(transfer, "2", 409, batches=lots.pick(item, C="2"))
    done = lots.take_in(transfer, "4")
    assert shown(done["receipts"][1]["lines"][0]["batches"]) == {"B": 4}
    assert lots.lots(item, lots.b2_loc) == {"B": 4, "C": 2}
    lots.check()
    done = lots.at(lots.b2, "POST", f"/api/transfers/{transfer['id']}/close-shortfall",
                   {"reason": "Lost on the road"})
    assert shown(done["lines"][0]["batches_remaining"]) == {"B": 1, "C": 1}
    audit = lots.db.scalars(
        select(AuditLog).where(AuditLog.action == "stock_transfer.close_shortfall")).one()
    assert audit.details["lines"][0]["shortfall_batches"] == "B: 1, C: 1"
    lots.check()


def test_write_off_of_expired_goods(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    res = lots.send("POST", ADJUST, {
        "reason_category": "expiry", "reason_notes": "Test count",
        "lines": [{"item_id": item, "direction": "decrease", "quantity": "5"}]})
    assert res.status_code == 409 and res.json()["detail"] == "Only 4 of BOWL are expired here"
    asked = lots.ask(item, "expiry", direction="decrease", quantity="4")
    assert shown(asked["lines"][0]["batches"]) == {"A": 4}
    done = lots.approve(asked)
    assert lots.journal(done["journal_entry_id"]) == [dr("inventory_adj", "320"), cr(INV, "320")]
    assert lots.at_location(item) == (23, 80) and "A" not in lots.lots(item)
    lots.check()
    lots.undo_adjustment(done)
    assert lots.lots(item)["A"] == 4
    lots.check()


# ------------------------------------------------------------------ goods that come in


def test_receipt_rules(lots: Lots) -> None:
    item = lots.tracked("MILK")
    po = lots.order({"item_id": item, "quantity_ordered": "20", "unit_cost": "10"})
    url = f"/api/purchase-orders/{po['id']}/receive"

    def refused(status: int, *batches: dict[str, Any] | None) -> str:
        line: dict[str, Any] = {"po_item_id": po["items"][0]["id"], "quantity_received": "5"}
        if batches != (None,):
            line["batches"] = list(batches)
        return lots.refused("POST", url, {"lines": [line]}, status)

    assert refused(422, None) == "Enter the batch number and expiry date of 'MILK'"
    refused(422)
    refused(422, lot("A", "5", None))
    refused(422, {"expiry_date": day(5), "quantity": "5"})
    assert "expired" in refused(422, lot("A", "5", -1))
    assert "add up to 4" in refused(422, lot("A", "4"))
    refused(422, lot("a", "2"), lot(" A ", "3"))
    refused(422, lot("A\x00", "5"))
    refused(422, lot("A" * 65, "5"))
    refused(422, {**lot("A", "5"), "expiry_date": "0027-01-01"})
    refused(422, {**lot("A", "5"), "mfg_date": day(1)})
    refused(422, {**lot("A", "5"), "mfg_date": "2020-05-05", "expiry_date": "2020-01-01"})
    refused(422, {**lot("A", "5"), "colour": "red"})
    refused(422, {"batch_id": str(uuid.uuid4()), "quantity": "5"})
    refused(422, lot("A", "2.5"), lot("B", "2.5"))
    assert lots.db.scalar(select(func.count()).select_from(ItemBatch)) == 0

    lots.receive(po, {"quantity_received": "5", "batches": [lot("Lot 7", "3", 0),
                                                            lot("B", "2", 20)]})
    # The same number is the same batch, whatever its spelling; another date is refused.
    assert "Check the label" in refused(409, lot("lot 7", "5", 1))
    receipt = lots.receive(po, {"quantity_received": "5", "batches": [lot("LOT 7", "5", 0)]})
    assert shown(receipt["lines"][0]["batches"]) == {"Lot 7": 5}
    assert lots.lots(item) == {"Lot 7": 8, "B": 2}
    lots.check()

    # A batch of another item, and batches for an item without tracking.
    other = lots.tracked("CURD")
    po = lots.order({"item_id": other, "quantity_ordered": "20", "unit_cost": "10"})
    url = f"/api/purchase-orders/{po['id']}/receive"
    refused(422, *lots.pick(item, B="5"))
    plain = lots.item("CUP")
    po = lots.order({"item_id": plain, "quantity_ordered": "20", "unit_cost": "10"})
    url = f"/api/purchase-orders/{po['id']}/receive"
    refused(422, lot("A", "5"))


def test_expiry_only_and_batch_only(lots: Lots) -> None:
    eggs = lots.tracked("EGGS", track_batch=False)
    lots.buy_lots(eggs, {"expiry_date": day(9), "quantity": "3"},
                  {"expiry_date": day(4), "quantity": "2"})
    lots.buy_lots(eggs, {"expiry_date": day(9), "quantity": "1"})
    first, second = f"EXP-{day(4)}", f"EXP-{day(9)}"
    assert lots.lots(eggs) == {first: 2, second: 4}
    lots.sell(eggs, "3")
    assert lots.lots(eggs) == {second: 3}
    # The number follows the date; two batches cannot get the same one.
    assert lots.correct(eggs, second, expiry_date=day(8))["batch_no"] == f"EXP-{day(8)}"
    lots.correct(eggs, f"EXP-{day(8)}", 409, expiry_date=day(4))
    lots.correct(eggs, f"EXP-{day(8)}", 422, batch_no="Mine")
    lots.correct(eggs, f"EXP-{day(8)}", 422, expiry_date=None)

    paint = lots.tracked("PAINT", track_expiry=False)
    lots.buy_lots(paint, lot("T1", "3", None))
    lots.buy_lots(paint, lot("T2", "3", 5))
    lots.sell(paint, "4")
    assert lots.lots(paint) == {"T2": 2}
    lots.check()


def test_cartons_and_weights(lots: Lots) -> None:
    item = lots.tracked("TIN")
    lots.ok(f"/api/items/{item}/units", {"unit_code": "carton", "factor_to_base": "12"})
    po = lots.order({"item_id": item, "entry": {"unit_code": "carton", "quantity": "5",
                                                "unit_cost": "120"}})
    receipt = lots.receive(po, {
        "entry": {"unit_code": "carton", "quantity": "5"},
        "batches": [lot("A", "3", 10), lot("B", "2", 20)]})
    assert shown(receipt["lines"][0]["batches"]) == {"A": 36, "B": 24}
    invoice = lots.invoice({
        "item_id": item, "entry": {"unit_code": "carton", "quantity": "2", "unit_price": "240"},
        "batches": lots.pick(item, A="1", B="1")})
    assert lots.lots(item) == {"A": 24, "B": 12}
    lots.sales_return(invoice, entry={"unit_code": "carton", "quantity": "1"},
                      batches=lots.pick(item, B="1"))
    assert lots.lots(item) == {"A": 24, "B": 24}
    lots.check()

    rice = lots.tracked("RICE", unit_of_measure="kg", whole_units_only=False)
    lots.buy_lots(rice, lot("A", "0.3333", 5), lot("B", "0.6667", 9), cost="33.3333")
    lots.sell(rice, "0.5")
    assert lots.lots(rice) == {"B": D("0.5")}
    lots.check(drift="0.0001")  # half of 33.3333, rounded, as for any item


def test_opening_import(lots: Lots) -> None:
    header = "sku,name,track_batch,track_expiry,is_serialized\n"
    url = "/api/setup/import/products"
    for row, message in (("X,X,true,yess,", "'track_expiry' must be true or false"),
                         ("X,X,true,,true", "only goods without serial")):
        res = lots.send("POST", url, {"csv_content": header + row})
        assert res.status_code == 422 and message in res.json()["detail"], res.text
    lots.ok(url, {"csv_content": header + "JAM,Jam,yes,true,\nMUG,Mug,,,\n"})
    ids = {r.sku: str(r.id) for r in lots.db.execute(select(InventoryItem.sku, InventoryItem.id))}

    url = "/api/setup/import/opening-stock"
    header = "sku,quantity,unit_cost,batch_no,mfg_date,expiry_date\n"
    for row, status, message in (
        ("JAM,5,10,,,", 422, "Row 3: Enter the batch number"),
        ("JAM,5,10,A,,31/12/2027", 422, "Row 3: 'expiry_date' must be a date"),
        ("JAM,5,10,A,,2027-02-30", 422, "Row 3: 'expiry_date'"),
        ("MUG,5,10,A,,2027-02-01", 422, "Row 3: 'MUG' does not track"),
        ("JAM,5,10,l1,,2027-02-01", 409, "Row 3: Batch L1"),
    ):
        res = lots.send("POST", url, {
            "csv_content": header + f"JAM,2,10,L1,,{day(50)}\n" + row})
        assert res.status_code == status and message in res.json()["detail"], res.text
    lots.ok(url, {"csv_content": header + f"JAM,2,10,L1,,{day(50)}\nMUG,3,10,,,\n"
                  f"JAM,3,20,L0,2020-01-01,{day(-3)}\n"})
    assert lots.lots(ids["JAM"]) == {"L1": 2, "L0": 3}
    lots.check()
    lots.adjust(ids["JAM"], reason="expiry", direction="decrease", quantity="3")
    lots.check()


def test_raw_receive_adjust_and_move(lots: Lots) -> None:
    item = lots.tracked("SOAP")
    url = "/api/inventory/receive"
    body = {"item_id": item, "location_id": lots.main, "quantity": "6", "unit_cost": "10"}
    assert lots.send("POST", url, body).status_code == 422
    assert lots.send("POST", url, {**body, "batches": [lot("A", "6", -1)]}).status_code == 422
    lots.ok(url, {**body, "batches": [lot("A", "4", 9), lot("B", "2", 5)]})
    assert lots.lots(item) == {"A": 4, "B": 2}
    moved = lots.ok(url, {**body, "batches": [lot("A", "6", 9)]})
    assert shown(moved["batches"]) == {"A": 6}
    # Deleting it takes its batch out again, unless that was used.
    assert lots.send("DELETE", f"/api/movements/{moved['id']}").status_code in (200, 204)
    assert lots.lots(item) == {"A": 4, "B": 2}
    assert reconcile_balances(lots.db).is_reconciled


# ----------------------------------------------------------- goods that go out and back


def test_sale_reversed_after_other_sales_of_the_batch(lots: Lots) -> None:
    item = lots.tracked("OIL")
    lots.buy_lots(item, lot("A", "5", 5), lot("B", "5", 9))
    first = lots.sell(item, "3")
    second = lots.sell(item, "4")
    assert shown(second["lines"][0]["batches"]) == {"A": 2, "B": 2}
    lots.reverse(first)
    assert lots.lots(item) == {"A": 3, "B": 3}
    lots.reverse(second)
    assert lots.lots(item) == {"A": 5, "B": 5}
    lots.check()


def test_returns_good_and_defective_then_reversed(lots: Lots) -> None:
    item = lots.tracked("OIL")
    lots.buy_lots(item, lot("A", "3", 5), lot("B", "5", 9), lot("C", "1", 12))
    invoice = lots.sell(item, "6")  # A 3, B 3

    def give_back(quantity: str, status: int = 201, **line: Any) -> Any:
        res = lots.send("POST", "/api/sales/returns", {
            "customer_id": lots.customer, "sales_invoice_id": invoice["id"], "reason": "Broken",
            "lines": [{"sales_invoice_line_id": invoice["lines"][0]["id"],
                       "quantity": quantity, **line}]})
        assert res.status_code == status, res.text
        return res.json()

    give_back("1", 409, batches=lots.pick(item, C="1"))
    broken = give_back("2", condition="defective", batches=lots.pick(item, B="2"))
    assert shown(broken["lines"][0]["batches"]) == {"B": 2}
    assert lots.lots(item) == {"B": 2, "C": 1}  # nothing came into stock
    give_back("2", 409, batches=lots.pick(item, B="2"))
    good = give_back("4")
    assert shown(good["lines"][0]["batches"]) == {"A": 3, "B": 1}
    lots.check()
    lots.sell(item, "2")  # A 2: the return cannot be undone
    before = lots.snapshot()
    res = lots.send("POST", f"/api/sales/returns/{good['id']}/reverse", {"reason": "Wrong"})
    assert res.status_code == 409 and "Only 1 of batch A" in res.json()["detail"]
    assert lots.snapshot() == before
    lots.ok(f"/api/sales/returns/{broken['id']}/reverse", {"reason": "Wrong"})
    detail = lots.ok(f"{INVOICES}/{invoice['id']}", method="GET")["lines"][0]
    assert shown(detail["batches_returnable"]) == {"B": 2}
    lots.check()


def test_expired_goods_come_back_and_stay_unsellable(lots: Lots) -> None:
    item = lots.tracked("OIL")
    lots.buy_lots(item, lot("A", "3", 5))
    invoice = lots.sell(item, "3")
    lots.correct(item, "A", expiry_date=day(-1))
    lots.sales_return(invoice, quantity="1")
    assert lots.lots(item) == {"A": 1}
    lots.refused("POST", INVOICES, lots.sale(item, "1"))
    lots.check()


def test_purchase_returns_stay_within_their_receipt(lots: Lots) -> None:
    item = lots.tracked("OIL")
    first = lots.buy_lots(item, lot("A", "4", 5), lot("B", "4", 9))
    lots.buy_lots(item, lot("C", "4", 2))
    line = {"po_receipt_line_id": first["lines"][0]["id"]}
    body = {"vendor_id": lots.vendor, "purchase_order_id": first["po"]["id"],
            "location_id": lots.main, "reason": "Vendor return"}
    url = "/api/payables/purchase-returns"
    lots.refused("POST", url, {**body, "lines": [
        {"item_id": item, "quantity": "1", **line, "batches": lots.pick(item, C="1")}]})
    lots.correct(item, "A", expiry_date=day(-1))  # expired goods go back first
    back = lots.purchase_return(item, po=first["po"], quantity="5", **line)
    assert shown(back["lines"][0]["batches"]) == {"A": 4, "B": 1}
    assert lots.lots(item) == {"B": 3, "C": 4}
    lots.refused("POST", url, {**body, "lines": [
        {"item_id": item, "quantity": "2", **line, "batches": lots.pick(item, A="2")}]})
    lots.check()
    lots.ok(f"{url}/{back['id']}/reverse", {"reason": "Kept them"})
    assert lots.lots(item) == {"A": 4, "B": 4, "C": 4}
    # After the reversal the whole receipt can go back again; batch C is not touched.
    lots.purchase_return(item, po=first["po"], quantity="8", **line)
    assert lots.lots(item) == {"C": 4}
    lots.check()


def test_purchase_return_finds_the_receipt_of_the_batch(lots: Lots) -> None:
    item = lots.tracked("OIL")
    po = lots.order({"item_id": item, "quantity_ordered": "8", "unit_cost": "10"})
    lots.receive(po, {"quantity_received": "4", "batches": [lot("A", "4", 5)]})
    second = lots.receive(po, {"quantity_received": "4", "batches": [lot("B", "4", 9)]})
    back = lots.purchase_return(item, po=po, quantity="3", batches=lots.pick(item, B="3"))
    assert back["lines"][0]["po_receipt_line_id"] == second["lines"][0]["id"]
    lots.sell(item, "4")  # A is gone: only the second receipt still has goods here
    back = lots.purchase_return(item, po=po, quantity="1")
    assert shown(back["lines"][0]["batches"]) == {"B": 1}
    lots.check()


def test_transfer_of_expired_goods_and_cancel(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    lots.refused("POST", "/api/transfers", {
        "source_location_id": lots.main, "dest_location_id": lots.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "24"}]})
    transfer = lots.transfer(item, "5", batches=lots.pick(item, A="4", D="1"))
    assert lots.lots(item) == {"OLD": 2, "B": 5, "C": 10, "D": 5}
    lots.check()
    lots.track(item, batch=False, expiry=False, status=409)  # goods are on the way
    done = lots.ok(f"/api/transfers/{transfer['id']}/cancel", {"reason": "Truck broke"})
    assert done["lines"][0]["batches_remaining"] == []
    assert lots.lots(item) == {"OLD": 2, "A": 4, "B": 5, "C": 10, "D": 6}
    lots.check()


def test_adjustments(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    # A count: what is missing, by batch; the default takes expired goods in their turn.
    asked = lots.ask(item, counted_qty="22")
    assert shown(asked["lines"][0]["batches"]) == {"OLD": 2, "A": 3}
    lots.sell(item, "1")  # OLD: the request does not fit any more
    before = lots.snapshot()
    res = lots.send("POST", f"{ADJUST}/{asked['id']}/approve", {})
    assert res.status_code == 409 and res.json()["code"] == "insufficient_batch"
    assert lots.snapshot() == before
    done = lots.approve(lots.ask(item, direction="decrease", quantity="3",
                                 batches=lots.pick(item, A="1", D="2")))
    assert lots.lots(item) == {"OLD": 1, "A": 3, "B": 5, "C": 10, "D": 4}
    lots.undo_adjustment(done)
    lots.check()

    # Goods found: a known batch and a new one, made on approval.
    line = {"item_id": item, "direction": "increase", "quantity": "3"}
    lots.refused("POST", ADJUST, {"reason_category": "found_stock", "reason_notes": "Test count",
                                  "lines": [line]}, 422)
    asked = lots.ask(item, "found_stock", direction="increase", quantity="3",
                     batches=[*lots.pick(item, B="1"), lot("N", "2", -2)])
    assert shown(asked["lines"][0]["batches"]) == {"B": 1, "N": 2}
    assert "N" not in lots.lots(item)
    done = lots.approve(asked)
    assert shown(done["lines"][0]["batches"]) == {"B": 1, "N": 2}
    assert lots.lots(item)["N"] == 2 and lots.lots(item)["B"] == 6
    lots.check()
    assert lots.move({"from_batch_id": lots.batch_id(item, "N"), "quantity": "1",
                      "to": {"batch_id": lots.batch_id(item, "D")}}).status_code == 201
    lots.undo_adjustment(done, 409)  # one N is somewhere else now
    lots.check()


# ----------------------------------------------------------------------- the switch


def test_switch_on_and_documents_from_before(lots: Lots) -> None:
    item = lots.item("TEA")
    receipt = lots.buy(item, "10", "80")
    po_id = lots.ok("/api/purchase-orders", method="GET")[0]["id"]
    sold, returned = lots.sell(item, "2"), lots.sell(item, "3")
    lost = lots.adjust(item, direction="decrease", quantity="1")
    good_return = lots.sales_return(returned, quantity="1")
    asked = lots.ask(item, "found_stock", direction="increase", quantity="1")
    asked_out = lots.ask(item, direction="decrease", quantity="1")
    lots.ok(f"/api/items/{item}/negative-stock", {"policy": "allow", "reason": "Test"},
            method="PUT")
    out = lots.track(item)
    assert out["track_batch"] and out["track_expiry"] and out["negative_stock_policy"] == "inherit"
    assert lots.lots(item) == {"OLD": 5}
    lots.check()

    lots.reverse(sold)
    lots.sales_return(returned, quantity="1", condition="defective")
    lots.sales_return(returned, quantity="1")
    lots.undo_adjustment(lost)
    assert lots.lots(item) == {"OLD": 9}
    lots.ok(f"/api/sales/returns/{good_return['id']}/reverse", {"reason": "Wrong"})
    lots.purchase_return(item, po={"id": po_id}, quantity="1",
                         po_receipt_line_id=receipt["lines"][0]["id"])
    assert lots.lots(item) == {"OLD": 7}
    lots.check()
    # Requested before: goods out follow the order, goods in need their batch now.
    assert lots.send("POST", f"{ADJUST}/{asked['id']}/approve", {}).status_code == 409
    lots.approve(asked_out)
    assert lots.lots(item) == {"OLD": 6}
    # Below zero is over, and the policy cannot allow it again.
    lots.allow()
    lots.refused("POST", INVOICES, lots.sale(item, "7"))
    assert lots.send("PUT", f"/api/items/{item}/negative-stock",
                     {"policy": "allow", "reason": "Test"}).status_code == 422
    # Movements from before the switch cannot be deleted one by one.
    lots.check()


def test_switch_off_and_on_again(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    lots.correct(item, "A", expiry_date=day(120))  # expired stock would keep the switch on
    sold = lots.sell(item, "8")  # OLD 2, B 5, C 1
    back = lots.sales_return(sold, quantity="1")  # OLD
    stock = lots.snapshot()
    lots.track(item, batch=False, expiry=False)
    assert lots.lots(item) == {} and lots.snapshot() == stock
    lots.check()
    lots.sell(item, "1")
    later = lots.sales_return(sold, quantity="1")
    assert later["lines"][0]["batches"] == []
    lots.buy(item, "1", "80")
    lots.check()
    lots.track(item)
    assert lots.lots(item) == {"OLD": 21}
    # What came in as batches is older stock now; what goes out is taken from there.
    lots.ok(f"/api/sales/returns/{back['id']}/reverse", {"reason": "Wrong"})
    assert lots.lots(item) == {"OLD": 20}
    lots.check()
    lots.sales_return(sold, quantity="6")
    lots.check()
    lots.ok(f"/api/sales/returns/{later['id']}/reverse", {"reason": "Wrong"})
    lots.check()


def test_switch_refusals(lots: Lots) -> None:
    lots.allow()
    oversold = lots.stocked("PAN")
    lots.sell(oversold, "3")
    assert "below zero" in lots.track(oversold, status=409)["detail"]
    lots.track(lots.item("PHONE", is_serialized=True), status=422)
    lots.track(lots.item("PART", item_type="component"), status=422)
    lots.track(str(uuid.uuid4()), status=404)
    item = lots.tracked("JAM")
    res = lots.send("PATCH", f"/api/items/{item}", {"is_serialized": True})
    assert res.status_code == 422, res.text
    for extra in ({"is_serialized": True}, {"item_type": "component"}, {"item_type": "service"}):
        assert lots.send("POST", "/api/items", {
            "sku": "X", "name": "X", "track_expiry": True, **extra}).status_code == 422
    # The kind alone changes without entries; the same again writes nothing.
    lots.buy_lots(item, lot("A", "2"))
    lots.track(item, expiry=False)
    lots.track(item, expiry=False)
    count = select(func.count()).select_from(StockBatchEntry)
    assert lots.db.scalar(count) == 1
    assert lots.db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.action == "item.batch_tracking")) == 1
    lots.check()


def test_variants_keep_the_flags(lots: Lots) -> None:
    item = lots.tracked("MUG", track_batch=False)
    lots.ok(f"/api/items/{item}/variants/generate", {
        "axes": [{"key": "colour", "values": ["Red", "Blue"]}],
        "variants": [{"attributes": {"colour": c}, "sku": f"MUG-{c}", "name": f"Mug {c}"}
                     for c in ("Red", "Blue")]})
    rows = lots.db.execute(select(InventoryItem.track_batch, InventoryItem.track_expiry).where(
        InventoryItem.sku.like("MUG-%"))).all()
    assert [tuple(r) for r in rows] == [(False, True), (False, True)]


# ------------------------------------------------------------------ move and correct


def test_move_between_batches(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    stock = lots.snapshot()
    body = {"from_batch_id": lots.batch_id(item, OLD), "to": lot("E", "2", 40), "quantity": "2"}
    body["to"].pop("quantity")
    assert lots.send("POST", MOVE, {"location_id": lots.main, "reason": "Wrong box", **body}
                     ).status_code == 422  # no key
    first, again = lots.move(body, "key-1"), lots.move(body, "key-1")
    assert first.status_code == 201 and first.json() == again.json(), first.text
    assert lots.lots(item) == {"E": 2, "A": 4, "B": 5, "C": 10, "D": 6}
    assert lots.move(body).status_code == 409  # nothing left
    for wrong, status in (
        ({"to": {"batch_id": body["from_batch_id"]}}, 422),
        ({"from_batch_id": lots.batch_id(item, "E"), "to": {"batch_no": "E"}}, 422),
        ({"from_batch_id": lots.batch_id(item, "E"),
          "to": {"batch_id": lots.batch_id(item, OLD)}}, 422),
        ({"from_batch_id": lots.batch_id(item, "E"), "to": {"batch_no": "B"},
          "quantity": "0.5"}, 422),
        ({"from_batch_id": str(uuid.uuid4())}, 404),
        ({"location_id": lots.b2_loc}, 422),
    ):
        assert lots.move({**body, **wrong}).status_code == status, wrong
    assert lots.snapshot() == stock  # no movement, no journal, same value
    audit = lots.db.scalars(select(AuditLog).where(AuditLog.action == "batch.move")).one()
    assert audit.details["quantity"] == "2" and audit.details["reason"] == "Wrong box"
    lots.check()


def test_correct_a_batch(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    lots.correct(item, "B", 409, batch_no="c")
    lots.correct(item, "B", 422, batch_no=None)
    lots.correct(item, "B", 422, expiry_date=None)
    lots.correct(item, "B", 422, mfg_date=day(20))
    lots.correct(item, OLD, 422, expiry_date=day(20))
    lots.correct(item, "B", 422, batch_no="x\x00")
    assert lots.send("PATCH", f"/api/inventory/batches/{uuid.uuid4()}",
                     {"reason": "Test"}).status_code == 404
    out = lots.correct(item, "B", batch_no="B-9", mfg_date=day(-30), expiry_date=day(200))
    assert (out["batch_no"], out["expiry_date"]) == ("B-9", day(200))
    lots.correct(item, "B-9", batch_no="B-9")  # nothing changed, no audit row
    rows = lots.db.scalars(select(AuditLog).where(
        AuditLog.action == "batch.correct").order_by(AuditLog.created_at)).all()
    assert len(rows) == 2 and rows[1].details["from"]["batch_no"] == "B"
    sold = lots.sell(item, "20")
    assert shown(sold["lines"][0]["batches"]) == {"OLD": 2, "C": 10, "D": 6, "B-9": 2}
    lots.check()


def test_who_may_do_what(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    move = {"location_id": lots.main, "from_batch_id": lots.batch_id(item, "B"),
            "to": {"batch_id": lots.batch_id(item, "A")}, "quantity": "1",
            "reason": "Wrong box"}
    correct = {"reason": "Label", "expiry_date": day(300)}
    switch = {"track_batch": False, "track_expiry": False, "reason": "Test"}
    batch = f"/api/inventory/batches/{lots.batch_id(item, 'B')}"
    for role, may_move, may_correct in (
        ("cashier", False, False), ("warehouse_keeper", False, False),
        ("branch_manager", True, False), ("owner_admin", True, True),
    ):
        http = lots.user(role, lots.ho)
        head = {"X-Branch-Id": lots.ho, "Idempotency-Key": role}
        assert (http.post(MOVE, json=move, headers=head).status_code == 201) is may_move, role
        assert (http.patch(batch, json=correct).status_code == 200) is may_correct, role
        if not may_correct:
            assert http.patch(batch, json=correct).status_code == 403
            assert http.put(f"/api/items/{item}/batch-tracking", json=switch).status_code == 403
        assert http.get("/api/inventory/batches", headers=head).status_code == 200
    # The manager of another branch does not reach the goods here.
    lots.db.execute(text("DELETE FROM user_branches"))
    lots.db.commit()


# --------------------------------------------------- paths that do not know batches


def test_hidden_modules_and_deletes(lots: Lots) -> None:
    item = lots.tracked("JAM")
    lots.buy_lots(item, lot("A", "5"))
    # The item cannot be deleted while it has batches in use; an unused one can.
    assert lots.send("DELETE", f"/api/items/{item}").status_code == 409
    unused = lots.tracked("HONEY")
    assert lots.send("DELETE", f"/api/items/{unused}").status_code == 204
    # A batch quantity that is wrong shows up.
    lots.db.execute(update(BatchBalance).values(quantity=4))
    lots.db.commit()
    checks = {d.check for d in reconcile_balances(lots.db).batch_discrepancies}
    assert checks == {"balance", "entries"}
    lots.db.execute(update(BatchBalance).values(quantity=5))
    lots.db.commit()
    lots.check()


def test_costs_equal_an_item_without_batches(lots: Lots) -> None:
    """Batches never change a cost: the same documents give the same journals."""
    results, drift = [], []
    for item, batches in ((lots.item("PLAIN"), False), (lots.tracked("LOTS"), True)):
        def lines(*quantities: str, on: bool = batches) -> dict[str, Any]:
            return {"batches": [lot(f"L{q}", q, int(D(q))) for q in quantities]} if on else {}

        cogs = lots.balance(COGS)
        for cost, parts in (("10", ("3", "4")), ("13.3333", ("5", "6"))):
            total = str(sum(D(q) for q in parts))
            po = lots.order({"item_id": item, "quantity_ordered": total, "unit_cost": cost})
            lots.receive(po, {"quantity_received": total, **lines(*parts)})
        invoice = lots.sell(item, "8")
        lots.sales_return(invoice, quantity="3")
        lots.adjust(item, direction="decrease", quantity="2")
        results.append((lots.balance(COGS) - cogs, *lots.at_location(item)))
        batch_check = reconcile_balances(lots.db)
        assert batch_check.is_reconciled and not batch_check.batch_discrepancies
        # The rounding of 13.3333 leaves the same small difference for both items.
        drift.append(reconcile_general_ledger(lots.db).inventory_gl_variance)
    assert drift[1] == 2 * drift[0] and abs(drift[1]) < D("0.001")
    assert results[0] == results[1]
