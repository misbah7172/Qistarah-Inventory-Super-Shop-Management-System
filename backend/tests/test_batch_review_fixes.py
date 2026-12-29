"""Fixes after the reviews of batches and expiry dates: who may give goods a later date, goods
that were moved to another batch, and the paths the first tests left out."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, text

from app.domain.branch_scope import BranchScope
from app.models.accounting import JournalEntry
from app.models.auth import User
from app.models.batch import ItemBatch
from app.models.catalogue import Location
from app.models.inventory import StockMovement
from app.models.purchasing import PurchaseOrderItem, PurchaseOrderReceiptLine
from app.models.settings import AuditLog
from app.schemas.inventory import AdjustStockRequest, TransferStockRequest
from app.services.inventory_service import reconcile_balances, transfer_stock
from tests.conftest import set_role_permissions
from tests.test_batches import INVOICES, MOVE, OLD, Lots, bowl, day, lot, lots, shown
from tests.test_document_posting_characterization import COGS, GRNI, INV, SALES, cr, dr, shop
from tests.test_negative_stock import ADJUST

__all__ = ["bowl", "lots", "shop"]  # fixtures
D = Decimal
RECEIVE = "/api/inventory/receive"
RETURNS = "/api/payables/purchase-returns"


def _new(number: str, expiry: int | None = None) -> dict[str, Any]:
    typed = lot(number, "1", expiry)
    typed.pop("quantity")
    return typed


def _audit(lots: Lots, action: str) -> list[Any]:
    lots.db.expire_all()
    return list(lots.db.scalars(
        select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.created_at)))


# ------------------------------------------------------------------- who may do what


def test_only_the_owner_moves_goods_to_a_later_date(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    paint = lots.tracked("PAINT", track_expiry=False)
    lots.buy_lots(paint, lot("P", "5", 5), lot("U", "5", None))
    lots.correct(paint, "P", expiry_date=day(-1))
    manager, owner = lots.user("branch_manager", lots.ho), lots.user("owner_admin", lots.ho)

    def move(http: Any, of: str, number: str, to: dict[str, Any]) -> Any:
        return http.post(
            MOVE, json={"location_id": lots.main, "from_batch_id": lots.batch_id(of, number),
                        "to": to, "quantity": "1", "reason": "Wrong box"},
            headers={"X-Branch-Id": lots.ho, "Idempotency-Key": uuid.uuid4().hex})

    def known(of: str, number: str) -> dict[str, str]:
        return {"batch_id": lots.batch_id(of, number)}

    before = lots.lots(item), lots.lots(paint)
    for of, number, to in (
        (item, "A", _new("E", 40)),  # expired -> new batch
        (item, "A", known(item, "B")),  # expired -> existing batch
        (item, "B", known(item, "C")),  # not expired yet -> later
        (item, "B", _new("E", 15)),
        (paint, "P", known(paint, "U")),  # no date at all: never expires
        (paint, "P", _new("V")),
    ):
        res = move(manager, of, number, to)
        assert res.status_code == 403, (number, to, res.text)
        assert "later expiry date" in res.json()["detail"]
    assert (lots.lots(item), lots.lots(paint)) == before
    assert not lots.db.scalar(select(func.count()).select_from(ItemBatch).where(
        ItemBatch.batch_no.in_(["E", "V"])))
    for of, number, to in (
        (item, "C", known(item, "D")),  # the same date
        (item, "C", known(item, "A")),  # earlier
        (item, "OLD", _new("E", 40)),  # older stock gets its real batch
        (paint, "U", known(paint, "P")),
        (paint, "U", _new("W")),
    ):
        res = move(manager, of, OLD if number == "OLD" else number, to)
        assert res.status_code == 201, (number, to, res.text)
    assert not any(a.details.get("later_expiry") for a in _audit(lots, "batch.move"))

    assert move(owner, item, "A", known(item, "C")).status_code == 201
    row = _audit(lots, "batch.move")[-1].details
    assert row["later_expiry"] is True and row["to"]["expiry_date"] == day(94)
    lots.check()


def test_correcting_needs_its_own_permission(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    holders = {r[0] for r in lots.db.execute(text(
        "SELECT r.code FROM roles r JOIN role_permissions p ON p.role_id = r.id "
        "WHERE p.permission = 'stock:batch_correct'"))}
    assert holders == {"owner_admin", "super_admin"}
    # Even a branch manager who works in all branches does not correct or switch.
    set_role_permissions(lots.db, "branch_manager", add={"branches:all"})
    manager = lots.user("branch_manager", lots.ho)
    correct = f"/api/inventory/batches/{lots.batch_id(item, 'B')}", {
        "reason": "Label", "expiry_date": day(300)}
    switch = f"/api/items/{item}/batch-tracking", {
        "track_batch": True, "track_expiry": False, "reason": "Test"}

    def status(http: Any) -> tuple[int, int]:
        return (http.patch(correct[0], json=correct[1]).status_code,
                http.put(switch[0], json=switch[1]).status_code)

    assert status(manager) == (403, 403)
    # The permission alone is not enough either: a batch is the same in every branch.
    set_role_permissions(
        lots.db, "branch_manager", add={"stock:batch_correct"}, remove={"branches:all"})
    assert status(manager) == (403, 403)
    assert status(lots.user("owner_admin", lots.ho)) == (200, 200)


def test_switch_off_waits_for_expired_stock(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    lots.take_in(lots.transfer(item, "4", batches=lots.pick(item, A="4")), "4")
    # Without the expiry date in the switch the batches keep theirs: still not for sale.
    lots.track(item, expiry=False)
    assert "expired" in lots.refused(
        "POST", INVOICES, lots.sale(item, "1", *lots.pick(item, A="1")))
    before = lots.lots(item)
    detail = lots.track(item, batch=False, expiry=False, status=409)["detail"]
    assert "expired" in detail and "Write off or return" in detail
    assert lots.lots(item) == before and lots.lots(item, lots.b2_loc) == {"A": 4}

    asked = lots.at(lots.b2, "POST", ADJUST, {
        "reason_category": "expiry", "reason_notes": "Test count",
        "lines": [{"item_id": item, "direction": "decrease", "quantity": "4"}]}, 201)
    lots.at(lots.b2, "POST", f"{ADJUST}/{asked['id']}/approve", {})
    lots.track(item, batch=False, expiry=False)
    assert lots.lots(item) == {}
    lots.check()


def test_receiving_batches_without_an_order(lots: Lots) -> None:
    item, plain = lots.tracked("MILK"), lots.item("CUP")
    order = lots.order({"item_id": item, "quantity_ordered": "4", "unit_cost": "10"})
    for role, allowed in (
        ("cashier", False), ("warehouse_keeper", False), ("branch_manager", True)
    ):
        http = lots.user(role, lots.ho)
        body = {"item_id": item, "quantity": "2", "batches": [lot("A", "2", 9)]}
        res = http.post(RECEIVE, json=body)
        assert res.status_code == (201 if allowed else 403), (role, res.text)
        if not allowed:
            assert "purchase order" in res.json()["detail"]
            assert http.post(f"/api/purchase-orders/{order['id']}/receive", json={"lines": [
                {"po_item_id": order["items"][0]["id"], "quantity_received": "2",
                 "batches": [lot(role, "2", 9)]}]}).status_code in (200, 201), role
        assert http.post(RECEIVE, json={"item_id": plain, "quantity": "2"}).status_code == 201
    assert lots.lots(item) == {"A": 2, "cashier": 2, "warehouse_keeper": 2}


def test_a_filled_in_manufacturing_date_is_audited(lots: Lots) -> None:
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "2", 9))
    for _ in range(2):  # the second time nothing changes
        lots.buy_lots(item, {**lot("A", "2", 9), "mfg_date": day(-9)})
    (row,) = _audit(lots, "batch.fill_mfg_date")
    assert row.entity_id == lots.batch_id(item, "A") and row.actor_id is not None
    assert row.details == {"sku": "MILK", "batch_no": "A", "from": {"mfg_date": None},
                           "to": {"mfg_date": day(-9)}}


# -------------------------------------------------------- goods in another batch now


def test_return_from_before_tracking_reversed_after_a_move(lots: Lots) -> None:
    item = lots.item("TEA")
    lots.buy(item, "10", "80")
    sold = lots.sell(item, "6")
    lots.track(item)
    first, second = lots.sales_return(sold, quantity="3"), lots.sales_return(sold, quantity="2")
    assert lots.lots(item) == {"OLD": 9}
    assert lots.move({"from_batch_id": lots.batch_id(item, OLD), "quantity": "8",
                      "to": _new("E", 40)}).status_code == 201

    def undo(done: Any, status: int = 200) -> None:
        res = lots.send("POST", f"/api/sales/returns/{done['id']}/reverse", {"reason": "Wrong"})
        assert res.status_code == status, res.text

    undo(first)  # the last OLD, then what is there
    assert lots.lots(item) == {"E": 6}
    lots.check()
    undo(first, 409)
    undo(second)
    assert lots.lots(item) == {"E": 4}
    lots.check()
    # Everything is sold: the reversal says so and changes nothing.
    again = lots.sales_return(sold, quantity="1")
    lots.sell(item, "5")
    before = lots.snapshot()
    undo(again, 409)
    assert lots.snapshot() == before
    lots.check()


@pytest.mark.parametrize("before_tracking", [False, True])
def test_reversing_a_return_never_takes_other_batches(lots: Lots, before_tracking: bool) -> None:
    """Return into the older stock, move it to a batch with a late date, reverse the return: that
    must not take expired goods (or any others) in exchange."""
    item = lots.item("TEA")
    lots.buy(item, "3", "80")
    sold = lots.sell(item, "3")
    if before_tracking:  # the return has no batches of its own
        back = lots.sales_return(sold, quantity="3")
        lots.track(item)
    else:
        lots.track(item)
        back = lots.sales_return(sold, quantity="3")
    lots.buy_lots(item, lot("A", "3", 5), lot("S", "3", 1))
    lots.correct(item, "A", expiry_date=day(-1))
    _moved(lots, item, OLD, "3", _new("Z", 300))
    url = f"/api/sales/returns/{back['id']}/reverse"
    # Z sold: nothing else pays for it.
    sale = lots.ok(INVOICES, lots.sale(item, "2", *lots.pick(item, Z="2")))
    detail = lots.refused("POST", url, {"reason": "Wrong"})
    assert "Only 1 of the 3 TEA" in detail and "No batch (older stock)" in detail
    assert lots.lots(item) == {"A": 3, "S": 3, "Z": 1}
    lots.reverse(sale)
    lots.ok(url, {"reason": "Wrong"})
    assert lots.lots(item) == {"A": 3, "S": 3}
    lots.check()


def test_moves_from_before_a_new_start_do_not_count(lots: Lots) -> None:
    item = lots.item("TEA")
    lots.buy(item, "5", "80")
    sold = lots.sell(item, "3")
    back = lots.sales_return(sold, quantity="3")
    lots.track(item)
    _moved(lots, item, OLD, "5", _new("Z", 300))
    lots.track(item, batch=False, expiry=False)
    lots.track(item)
    lots.sell(item, "5")
    lots.buy_lots(item, lot("Z", "4", 300))  # other goods with the same number
    lots.refused("POST", f"/api/sales/returns/{back['id']}/reverse", {"reason": "Wrong"})
    assert lots.lots(item) == {"Z": 4}
    lots.check()


def _moved(lots: Lots, item: str, number: str, quantity: str, to: dict[str, Any]) -> None:
    res = lots.move({"from_batch_id": lots.batch_id(item, number), "quantity": quantity, "to": to})
    assert res.status_code == 201, res.text


def test_purchase_return_follows_moved_goods(lots: Lots) -> None:
    item = lots.tracked("OIL")
    receipt = lots.buy_lots(item, lot("A", "10", 5), cost="10")
    lots.buy_lots(item, lot("C", "4", 2), cost="10")  # expires first, from another order
    _moved(lots, item, "A", "10", _new("B", 9))
    line = {"po_receipt_line_id": receipt["lines"][0]["id"]}
    lots.refused("POST", RETURNS, {
        "vendor_id": lots.vendor, "purchase_order_id": receipt["po"]["id"],
        "location_id": lots.main, "reason": "Vendor return",
        "lines": [{"item_id": item, "quantity": "1", **line, "batches": lots.pick(item, C="1")}]})
    back = lots.purchase_return(item, po=receipt["po"], quantity="4", **line)
    assert shown(back["lines"][0]["batches"]) == {"B": 4}
    assert lots.journal(back["journal_entry_id"]) == [dr(GRNI, "40"), cr(INV, "40")]
    rl = lots.db.scalars(select(PurchaseOrderReceiptLine).where(
        PurchaseOrderReceiptLine.id == uuid.UUID(line["po_receipt_line_id"]))).one()
    ordered = lots.db.get(PurchaseOrderItem, rl.po_item_id)
    assert ordered is not None and rl.quantity_returned == ordered.quantity_returned == 4
    lots.check()
    # The receipt line still caps it, and the line is found without naming it.
    lots.purchase_return(item, po=receipt["po"], quantity="6", batches=lots.pick(item, B="6"))
    lots.refused("POST", RETURNS, {
        "vendor_id": lots.vendor, "purchase_order_id": receipt["po"]["id"],
        "location_id": lots.main, "reason": "Vendor return",
        "lines": [{"item_id": item, "quantity": "1", **line}]})
    assert lots.lots(item) == {"C": 4}
    lots.check()


def test_moved_goods_of_two_receipts_need_the_receipt_line(lots: Lots) -> None:
    item = lots.tracked("OIL")
    po = lots.order({"item_id": item, "quantity_ordered": "8", "unit_cost": "10"})
    first = lots.receive(po, {"quantity_received": "4", "batches": [lot("A", "4", 5)]})
    second = lots.receive(po, {"quantity_received": "4", "unit_cost": "12",
                               "batches": [lot("B", "4", 9)]})
    _moved(lots, item, "A", "2", {"batch_id": lots.batch_id(item, "B")})
    body = {"vendor_id": lots.vendor, "purchase_order_id": po["id"], "location_id": lots.main,
            "reason": "Vendor return"}
    # B holds goods of both receipts: which price?
    unclear = {"item_id": item, "quantity": "2", "batches": lots.pick(item, B="2")}
    assert "Choose the delivery" in lots.refused("POST", RETURNS, {**body, "lines": [unclear]}, 422)
    # A can only be from the first one.
    back = lots.purchase_return(item, po=po, quantity="1", batches=lots.pick(item, A="1"))
    assert back["lines"][0]["po_receipt_line_id"] == first["lines"][0]["id"]
    for receipt in (first, second):
        cost = receipt["lines"][0]["unit_cost"]
        back = lots.purchase_return(item, po=po, **{k: unclear[k] for k in ("quantity", "batches")},
                                    po_receipt_line_id=receipt["lines"][0]["id"])
        assert D(back["lines"][0]["return_unit_cost"]) == D(cost)
    assert lots.lots(item) == {"A": 1, "B": 2}


def test_purchase_return_takes_only_the_share_that_moved(lots: Lots) -> None:
    item = lots.tracked("OIL")
    ours = lots.buy_lots(item, lot("A", "10", 9), cost="10")
    lots.buy_lots(item, lot("B", "10", 5), cost="12")
    line = {"po_receipt_line_id": ours["lines"][0]["id"]}
    _moved(lots, item, "A", "1", {"batch_id": lots.batch_id(item, "B")})
    body = {"vendor_id": lots.vendor, "purchase_order_id": ours["po"]["id"],
            "location_id": lots.main, "reason": "Vendor return"}
    for named in (line, {}):
        lots.refused("POST", RETURNS, {**body, "lines": [
            {"item_id": item, "quantity": "2", "batches": lots.pick(item, B="2"), **named}]})
    back = lots.purchase_return(item, po=ours["po"], quantity="5", **line)
    assert shown(back["lines"][0]["batches"]) == {"B": 1, "A": 4}
    assert lots.lots(item) == {"A": 5, "B": 10}
    # The share of B is used up now, and given back by the reversal.
    lots.refused("POST", RETURNS, {**body, "lines": [
        {"item_id": item, "quantity": "1", "batches": lots.pick(item, B="1"), **line}]})
    lots.ok(f"{RETURNS}/{back['id']}/reverse", {"reason": "Kept them"})
    # A new delivery of batch A does not bring back what left it: that is in B.
    lots.sell(item, "11")  # B
    lots.buy_lots(item, lot("A", "5", 9), cost="11")
    lots.refused("POST", RETURNS, {**body, "lines": [
        {"item_id": item, "quantity": "10", **line}]})
    lots.purchase_return(item, po=ours["po"], quantity="9", **line)
    assert lots.lots(item) == {"A": 5}
    lots.check()


def test_purchase_return_when_the_rest_was_sold(lots: Lots) -> None:
    item = lots.tracked("OIL")
    ours = lots.buy_lots(item, lot("A", "10", 5), cost="10")
    lots.buy_lots(item, lot("B", "10", 9), cost="12")
    _moved(lots, item, "A", "1", {"batch_id": lots.batch_id(item, "B")})
    lots.sell(item, "9")  # what was left of A
    assert lots.lots(item) == {"B": 11}
    line = {"item_id": item, "quantity": "2", "po_receipt_line_id": ours["lines"][0]["id"]}
    assert "Only 1 of OIL from that receipt" in lots.refused("POST", RETURNS, {
        "vendor_id": lots.vendor, "purchase_order_id": ours["po"]["id"],
        "location_id": lots.main, "reason": "Vendor return", "lines": [line]})
    lots.purchase_return(item, po=ours["po"], quantity="1")
    assert lots.lots(item) == {"B": 10}
    lots.check()


def test_moved_shares_in_several_steps(lots: Lots) -> None:
    """Two deliveries share batch A. Nobody knows whose goods moved, so neither loses its right
    to A; each gets at most what moved."""
    item = lots.tracked("OIL")
    po = lots.order({"item_id": item, "quantity_ordered": "8", "unit_cost": "10"})
    first, second = (lots.receive(po, {
        "quantity_received": "4", "unit_cost": cost, "batches": [lot("A", "4", 9)]})
        for cost in ("10", "12"))
    _moved(lots, item, "A", "3", _new("B", 7))
    _moved(lots, item, "B", "2", _new("C", 5))
    body = {"vendor_id": lots.vendor, "purchase_order_id": po["id"], "location_id": lots.main,
            "reason": "Vendor return"}
    chosen = {"item_id": item, "quantity": "2", "batches": lots.pick(item, C="2")}
    lots.refused("POST", RETURNS, {**body, "lines": [chosen]}, 422)  # whose price?
    # Without a choice nobody is asked: the oldest delivery gives back its own share.
    back = lots.purchase_return(item, po=po, quantity="4")
    assert back["lines"][0]["po_receipt_line_id"] == first["lines"][0]["id"]
    assert shown(back["lines"][0]["batches"]) == {"C": 2, "B": 1, "A": 1}
    # Only one delivery is left: no need to ask.
    back = lots.purchase_return(item, po=po, quantity="2", batches=lots.pick(item, A="2"))
    assert back["lines"][0]["po_receipt_line_id"] == second["lines"][0]["id"]


def test_purchase_return_after_tracking_was_off(lots: Lots) -> None:
    item = lots.tracked("OIL")
    receipt = lots.buy_lots(item, lot("A", "4", 5), lot("B", "4", 9))
    lots.track(item, batch=False, expiry=False)
    lots.track(item)
    assert lots.lots(item) == {"OLD": 8}
    back = lots.purchase_return(item, po=receipt["po"], quantity="5")
    assert back["lines"][0]["po_receipt_line_id"] == receipt["lines"][0]["id"]
    assert shown(back["lines"][0]["batches"]) == {"OLD": 5}
    lots.check()
    lots.ok(f"{RETURNS}/{back['id']}/reverse", {"reason": "Kept them"})
    assert lots.lots(item) == {"OLD": 8}
    lots.check()


# ------------------------------------------------------------------ lists and schemas


def test_component_list_counts_without_expired(bowl: tuple[Lots, str]) -> None:
    lots, _item = bowl
    rows = {r["sku"]: r for r in lots.ok("/api/boms/accounting/components", method="GET")}
    row = rows["BOWL"]
    # The goods are still there, so they stay in on hand and in the physical total.
    assert [D(row[k]) for k in ("loose_on_hand", "loose_available", "total_accounted")] == [
        27, 23, 27]


def test_quantities_have_four_decimals(lots: Lots) -> None:
    rice = lots.item("RICE", unit_of_measure="kg", whole_units_only=False)
    lots.ok(f"/api/items/{rice}/units", {"unit_code": "sack", "factor_to_base": "33.3333"})
    # Pack quantities are converted by the server, which has its own check of the result.
    lots.buy(rice, "100", "10")
    sold = lots.invoice({"item_id": rice, "entry": {
        "unit_code": "sack", "quantity": "1", "unit_price": "900"}})
    assert D(sold["lines"][0]["quantity"]) == D("33.3333")
    lots.sell(rice, "1.250000")  # zeros at the end are no decimals

    bad = {"item_id": rice, "quantity": "0.00005"}
    head = {"vendor_id": lots.vendor, "location_id": lots.main, "reason": "Vendor return"}
    for url, body in (
        (RECEIVE, bad),
        (INVOICES, lots.sale(rice, "0.00005")),
        ("/api/sales/quick-sale", {"lines": [{**bad, "unit_price": "1"}]}),
        ("/api/transfers", {"source_location_id": lots.main, "dest_location_id": lots.b2_loc,
                            "lines": [bad]}),
        (RETURNS, {**head, "lines": [bad]}),
        (RECEIVE, {**bad, "quantity": "12345678901"}),
        (ADJUST, {"reason_category": "cycle_count", "reason_notes": "Test count",
                  "lines": [{**bad, "direction": "increase"}]}),
        (ADJUST, {"reason_category": "cycle_count", "reason_notes": "Test count",
                  "lines": [{"item_id": rice, "counted_qty": "7.00005"}]}),
        ("/api/sales/returns", {
            "customer_id": lots.customer, "sales_invoice_id": sold["id"], "reason": "Broken",
            "lines": [{"sales_invoice_line_id": sold["lines"][0]["id"], "quantity": "0.00005"}]}),
        ("/api/purchase-orders", {"vendor_id": lots.vendor, "items": [
            {"item_id": rice, "quantity_ordered": "0.00005", "unit_cost": "1"}]}),
        ("/api/payables/bills", {"vendor_id": lots.vendor, "lines": [{**bad, "unit_price": "1"}]}),
    ):
        lots.refused("POST", url, body, 422)
    po = lots.order({"item_id": rice, "entry": {
        "unit_code": "sack", "quantity": "2", "unit_cost": "900"}})
    lots.refused("POST", f"/api/purchase-orders/{po['id']}/receive", {"lines": [
        {"po_item_id": po["items"][0]["id"], "quantity_received": "0.00005"}]}, 422)
    lots.receive(po, {"entry": {"unit_code": "sack", "quantity": "2"}})
    # A transfer in sacks arrives in sacks; kilograms with five decimals are refused.
    lots.buy(rice, "0.0001", "10")
    sent = lots.ok("/api/transfers", {
        "source_location_id": lots.main, "dest_location_id": lots.b2_loc,
        "dispatch_immediately": True,
        "lines": [{"item_id": rice, "entry": {"unit_code": "sack", "quantity": "2"}}]})
    lots.take_in(sent, "0.00005", 422)
    lots.at(lots.b2, "POST", f"/api/transfers/{sent['id']}/receive", {"lines": [
        {"transfer_line_id": sent["lines"][0]["id"],
         "entry": {"unit_code": "sack", "quantity": "2"}}]})
    assert lots.at_location(rice, lots.b2_loc)[0] == D("66.6666")
    for model in (AdjustStockRequest, TransferStockRequest):
        field = model.model_fields["quantity"].metadata
        assert any(getattr(m, "decimal_places", None) == 4 for m in field), model


# ------------------------------------------------- paths the first tests left out


def _journals(lots: Lots, since: int) -> tuple[int, list[Any]]:
    lots.db.expire_all()
    entries = lots.db.scalars(
        select(JournalEntry).order_by(JournalEntry.created_at, JournalEntry.entry_number)).all()
    return len(entries), [lots.journal(str(e.id)) for e in entries[since:]]


def test_journals_equal_an_item_without_batches(lots: Lots) -> None:
    """The same documents, tracked or not: as many journals, with the same lines."""
    results = []
    for item, tracked in ((lots.item("PLAIN"), False), (lots.tracked("LOTS"), True)):
        start, _ = _journals(lots, 0)
        revenue, cogs = lots.balance(SALES), lots.balance(COGS)
        po = lots.order({"item_id": item, "quantity_ordered": "20", "unit_cost": "12.5"})
        for quantity, days in (("8", 5), ("12", 9)):
            parts = {"batches": [lot(f"L{days}", quantity, days)]} if tracked else {}
            lots.receive(po, {"quantity_received": quantity, **parts})
        kept, undone = lots.sell(item, "10"), lots.sell(item, "3")
        lots.reverse(undone)
        lots.sales_return(kept, quantity="4")
        lots.sales_return(kept, quantity="1", condition="defective")
        lots.take_in(lots.transfer(item, "2"), "2")
        lots.adjust(item, direction="decrease", quantity="2")
        lots.purchase_return(item, po=po, quantity="1")
        _, entries = _journals(lots, start)
        results.append((len(entries), entries, lots.balance(SALES) - revenue,
                        lots.balance(COGS) - cogs, *lots.at_location(item)))
        lots.check()
    assert results[0] == results[1] and results[0][0] >= 9


def test_hidden_modules_refuse_tracked_items(lots: Lots) -> None:
    item = lots.tracked("JAM")
    lots.buy_lots(item, lot("A", "5"))
    kit = lots.item("KIT", item_type="custom_module", is_serialized=False)
    lots.ok("/api/boms", {
        "output_item_id": kit, "lines": [{"child_item_id": item, "quantity_per_unit": "1"}]})
    shipment = lots.ok("/api/shipments", {
        "recipient_id": lots.customer, "items": [{"item_id": item, "quantity": "1"}],
        "custom_recipient": {"recipient_name": "C", "address_line": "Road 1", "city": "Dhaka",
                             "country": "Bangladesh"}})
    for url, body in (
        ("/api/manufacturing/execute", {"output_item_id": kit, "quantity": 1}),
        (f"/api/shipments/{shipment['id']}/confirm", {}),
    ):
        assert "tracks batches" in lots.refused("POST", url, body, 422), url
    # A kit made before the item was tracked: its parts cannot come back as batches.
    lots.ok(RECEIVE, {"item_id": kit, "quantity": "1", "unit_cost": "10"})
    assert "tracks batches" in lots.refused("POST", "/api/disassembly", {
        "source_item_id": kit, "quantity": "1", "reason": "Taken apart",
        "recoveries": [{"recovered_item_id": item, "quantity": "1", "condition": "usable"}],
    }, 422)
    assert lots.lots(item) == {"A": 5}


def test_move_between_locations_of_a_branch(bowl: tuple[Lots, str]) -> None:
    lots, item = bowl
    shelf = str(lots.ok("/api/locations", {"code": "SHELF", "name": "Shelf"})["id"])
    body = {"item_id": item, "source_location_id": lots.main, "dest_location_id": shelf,
            "quantity": "6"}
    assert lots.send("POST", "/api/inventory/transfer", body).status_code == 410  # switched off
    actor = lots.db.scalar(select(User.id).where(User.username == "shop_admin"))
    branch = lots.db.scalar(select(Location.branch_id).where(Location.code == "MAIN"))
    assert actor is not None and branch is not None

    def go(**extra: Any) -> None:
        transfer_stock(lots.db, TransferStockRequest.model_validate({**body, **extra}),
                       actor_id=actor, scope=BranchScope.single(branch))

    go()  # not the expired batch
    assert lots.lots(item, shelf) == {"OLD": 2, "B": 4}
    go(quantity="1", batches=lots.pick(item, A="1"))
    assert lots.lots(item, shelf) == {"OLD": 2, "B": 4, "A": 1}
    assert lots.lots(item) == {"A": 3, "B": 1, "C": 10, "D": 6}
    lots.check()


def test_raw_reversal_of_a_receipt(lots: Lots) -> None:
    item = lots.tracked("SOAP")
    came = lots.ok(RECEIVE, {"item_id": item, "quantity": "6", "unit_cost": "10",
                             "batches": [lot("A", "4", 9), lot("B", "2", 5)]})
    more = lots.ok(RECEIVE, {"item_id": item, "quantity": "3", "unit_cost": "10",
                             "batches": [lot("A", "3", 9)]})
    url = "/api/movements/{}/reverse"
    back = lots.ok(url.format(came["id"]), {"reason": "Wrong delivery"})
    assert shown(back["batches"]) == {"A": 4, "B": 2} and lots.lots(item) == {"A": 3}
    # The goods are in another batch now: the reversal does not guess.
    _moved(lots, item, "A", "3", _new("C", 5))
    assert "batch A" in lots.refused("POST", url.format(more["id"]), {"reason": "Wrong delivery"})
    check = reconcile_balances(lots.db)
    assert check.is_reconciled and not check.batch_discrepancies


def test_many_small_returns_of_weighed_goods(lots: Lots) -> None:
    rice = lots.tracked("RICE", unit_of_measure="kg", whole_units_only=False)
    lots.buy_lots(rice, lot("A", "0.3335", 5), lot("B", "1.6665", 9), cost="30")
    sold = lots.sell(rice, "1")
    assert shown(sold["lines"][0]["batches"]) == {"A": D("0.3335"), "B": D("0.6665")}
    line = {"sales_invoice_line_id": sold["lines"][0]["id"]}
    for _ in range(3):
        lots.sales_return(sold, quantity="0.3333")
    detail = lots.ok(f"{INVOICES}/{sold['id']}", method="GET")["lines"][0]
    left = D(sold["lines"][0]["quantity"]) - 3 * D("0.3333")
    assert sum(shown(detail["batches_returnable"]).values(), D(0)) == left == D("0.0001")
    lots.sales_return(sold, quantity=str(left))
    assert lots.lots(rice) == {"A": D("0.3335"), "B": D("1.6665")}
    assert lots.ok(f"{INVOICES}/{sold['id']}", method="GET")["lines"][0][
        "batches_returnable"] == []
    lots.refused("POST", "/api/sales/returns", {
        "customer_id": lots.customer, "sales_invoice_id": sold["id"], "reason": "Broken",
        "lines": [{**line, "quantity": "0.0001"}]})
    assert lots.db.scalar(select(func.sum(StockMovement.quantity_delta)).where(
        StockMovement.item_id == uuid.UUID(rice))) == 2
    lots.check()
