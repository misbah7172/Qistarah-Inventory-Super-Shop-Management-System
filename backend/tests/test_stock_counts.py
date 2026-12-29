"""Stock take from start to journal. Every flow that posts ends with the books equal to the stock
(``Take.check``)."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, text, update

from app.models.accounting import JournalEntry
from app.models.batch import StockBatchEntry
from app.models.catalogue import InventoryItem
from app.models.inventory import InventoryBalance, StockMovement
from app.models.settings import AuditLog
from app.models.stock_count import StockCountLine
from tests.stock_take import COUNTS, Take, ago, wall
from tests.test_batches import OLD, lot
from tests.test_document_posting_characterization import INV, cr, dr, shop
from tests.test_negative_stock import ADJUST, SHRINKAGE
from tests.test_phase2_barcodes import PRICE, WEIGHT, _label

__all__ = ["shop"]  # fixture
D = Decimal


@pytest.fixture()
def take(shop: Any) -> Take:
    return Take(shop)


# ------------------------------------------------------- the expected quantity of an item


@pytest.mark.parametrize(("counted", "left"), [("18", 15), ("17", 14)])
def test_sales_before_and_after_the_count(take: Take, counted: str, left: int) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.sell(pan, "2")
    take.enter(pan, counted)
    take.sell(pan, "3")
    take.submit()
    row = take.review()["PAN"]
    assert (D(row["expected"]), D(row["moved_after"])) == (18, -3)
    assert D(row["difference"]) == D(counted) - 18
    assert [(m["movement_type"], D(m["quantity_delta"])) for m in row["movements"]] == [
        ("sales_out", -3)
    ]
    take.approve_count()
    assert take.at_location(pan) == (left, 450)
    take.check()


def test_paper_sheet_typed_late(take: Take) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.shift(6)
    take.sell(pan, "3")
    take.shift(1)  # sold an hour ago, after the counting
    take.paper(pan, "17", ago(hours=3), ago(hours=2))
    take.post()
    assert D(take.review()["PAN"]["expected"]) == 20
    assert take.at_location(pan) == (14, 450)
    take.check()


def test_times_of_a_paper_sheet(take: Take) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.shift(5)

    def sheet(status: int = 422, **times: Any) -> str:
        body = {"source": "paper", "items": [{"item_id": pan, "parts": [{"quantity": "1"}]}]}
        res = take.do("entries", {**body, **times}, status)
        return str(res.get("detail"))

    assert "start and finish time" in sheet()
    assert "start and finish time" in sheet(started_at=wall(ago(hours=2)))
    assert "before the start" in sheet(
        started_at=wall(ago(hours=1)), finished_at=wall(ago(hours=2)))
    assert "future" in sheet(started_at=wall(ago(hours=1)), finished_at=wall(ago(hours=-1)))
    assert "before the stock take" in sheet(
        started_at=wall(ago(hours=7)), finished_at=wall(ago(hours=2)))
    assert "'age_seconds' is required" in str(take.do("entries", {
        "source": "live", "items": [{"item_id": pan, "parts": [{"quantity": "1"}]}]}, 422))


def test_a_sale_in_the_time_of_the_sheet_means_count_again(take: Take) -> None:
    pan, pot = take.stocked("PAN", "20", "450"), take.stocked("POT", "5", "100")
    take.start()
    take.shift(4)
    take.sell(pan, "3")
    take.shift(2)
    sheet = {
        "source": "paper", "started_at": wall(ago(hours=3)), "finished_at": wall(ago(hours=1)),
        "items": [{"item_id": i, "parts": [{"quantity": q}]} for i, q in ((pan, "17"), (pot, "5"))],
    }
    take.do("entries", sheet)
    assert take.problems() == {"PAN": {"moved_while_counted"}}
    assert take.submit(409)["code"] == "count_problems"
    take.enter(pan, "17", mode="replace")
    take.post()
    assert take.at_location(pan) == (17, 450)
    take.check()


def test_two_people_and_a_second_entry(take: Take) -> None:
    pan, pot = take.stocked("PAN", "20", "450"), take.stocked("POT", "20", "100")
    take.start()
    other = take.user("warehouse_keeper", take.ho)
    take.enter(pan, "12", by=other)
    refused = take.enter(pan, "8", status=409)
    assert refused["code"] == "already_counted"
    assert "'PAN' was already counted by user_warehouse_keeper" in refused["detail"]
    take.enter(pan, "8", mode="add")
    take.enter(pot, "12", by=other)
    take.sell(pot, "1")
    take.enter(pot, "8", mode="add")
    assert take.problems() == {"POT": {"moved_while_counted"}}
    take.enter(pot, "19", mode="replace")
    take.submit()
    rows = take.review()
    assert D(rows["PAN"]["difference"]) == D(rows["POT"]["difference"]) == 0
    assert rows["PAN"]["counted_by"] == ["shop_admin", "user_warehouse_keeper"]
    voided = [(e.quantity, e.void_reason) for e in take.entries() if e.voided_at is not None]
    assert sorted(voided) == [(8, "Counted again"), (12, "Counted again")]


def test_the_age_of_a_live_entry_covers_a_sale(take: Take) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.sell(pan, "1")
    take.enter(pan, "20", age="600")
    assert take.problems() == {"PAN": {"moved_while_counted"}}
    # A retry with the same key and a higher age is the same request.
    key = uuid.uuid4().hex
    first = take.enter(pan, "19", mode="replace", key=key, age="0")
    assert take.enter(pan, "19", mode="replace", key=key, age="30") == first
    assert len(take.entries()) == 2
    assert take.enter(pan, "18", mode="replace", key=key, status=409)
    assert take.problems() == {}


def test_below_zero_and_a_late_purchase(take: Take) -> None:
    take.allow()
    pan = take.stocked("PAN", "3", "450")
    take.sell(pan, "5")
    take.start()
    take.enter(pan, "5")
    take.submit()
    take.buy(pan, "10", "450")
    take.approve_count()
    assert take.at_location(pan) == (15, 450)
    assert take.journal(take.adjustment()["journal_entry_id"]) == [
        dr(INV, "3150"), cr(SHRINKAGE, "3150")]
    assert take.db.scalar(text("SELECT count(*) FROM stock_cost_settlements")) == 0
    take.check()


# ------------------------------------------------------------------- value and journal


def test_one_journal_with_each_item_rounded_once(take: Take) -> None:
    pan, spoon = take.stocked("PAN", "20", "450"), take.stocked("SPOON", "50", "60")
    rice = take.item("RICE", unit_of_measure="kg", whole_units_only=False)
    take.buy(rice, "10", "123.4567")
    before = take.balance(INV)
    take.start()
    for item, quantity in ((pan, "17"), (spoon, "55"), (rice, "9.6667")):
        take.enter(item, quantity)
    take.submit()
    review = take.get("/review")
    totals = review["totals"]
    assert (D(totals["loss_value"]), D(totals["gain_value"]), D(totals["net_value"])) == (
        D("1391.1481"), 300, D("-1091.1481"))
    take.approve_count()
    adjustment = take.adjustment()
    assert adjustment["reason_category"] == "cycle_count" and adjustment["status"] == "approved"
    assert adjustment["stock_count_number"] == "QSH-CNT-00001" == take.count["number"]
    assert sorted(take.journal(adjustment["journal_entry_id"])) == sorted([
        dr(SHRINKAGE, "1350"), cr(INV, "1350"),
        dr(INV, "300"), cr(SHRINKAGE, "300"),
        dr(SHRINKAGE, "41.1481"), cr(INV, "41.1481"),
    ])
    entry = take.db.get(JournalEntry, uuid.UUID(adjustment["journal_entry_id"]))
    assert entry is not None and entry.total_debit == entry.total_credit == D("1691.1481")
    assert take.balance(INV) - before == D("-1091.1481")
    # The posted review shows what was booked.
    assert D(take.review()["PAN"]["cost_value"]) == -1350
    listed = take.ok(ADJUST, method="GET")[0]
    assert listed["lines"] == [] and listed["line_count"] == 3
    assert D(listed["loss_value"]) == D(adjustment["loss_value"]) == D("1391.1481")
    take.check()


def test_the_cost_of_the_day_of_approval(take: Take) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.enter(pan, "17")
    take.submit()
    assert D(take.review()["PAN"]["cost_value"]) == -1350
    take.buy(pan, "20", "500")
    take.approve_count()
    assert take.at_location(pan) == (37, 475) and take.balance(INV) == 17575
    assert D(take.review()["PAN"]["cost_value"]) == -1425
    take.check()


def test_the_day_in_dhaka(take: Take, monkeypatch: pytest.MonkeyPatch) -> None:
    """02:00 in Dhaka is still the day before in UTC; undoing it is not dated before it."""
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.enter(pan, "19")
    take.submit()
    today = datetime.now(UTC).date()
    tomorrow = date.fromordinal(today.toordinal() + 1)
    if tomorrow.year != today.year:
        monkeypatch.setattr("app.services.stock_adjustment_service.utcnow",
                            lambda: datetime.now(UTC).replace(month=6, day=1))
        today, tomorrow = date(today.year, 6, 1), date(today.year, 6, 2)
    monkeypatch.setattr("app.services.stock_count_service.business_today", lambda: tomorrow)
    take.approve_count()
    done = take.undo_adjustment(take.adjustment())

    def booked(entry_id: str) -> date:
        entry = take.db.get(JournalEntry, uuid.UUID(entry_id))
        assert entry is not None
        return entry.entry_date

    assert booked(done["journal_entry_id"]) == tomorrow
    assert booked(done["reversal_journal_entry_id"]) == tomorrow
    assert take.at_location(pan) == (20, 450)
    header = take.get()
    assert (header["status"], header["adjustment_status"]) == ("posted", "reversed")
    take.check()


def test_closed_period_changes_nothing(take: Take) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.enter(pan, "17")
    take.submit()
    take.db.execute(text("UPDATE accounting_periods SET status = 'closed'"))
    take.db.commit()
    before = take.snapshot()
    assert "period" in take.approve_count(409)["detail"].lower()
    assert take.snapshot() == before and take.get()["status"] == "submitted"
    assert take.ok(ADJUST, method="GET") == []
    take.db.execute(text("UPDATE accounting_periods SET status = 'open'"))
    take.db.commit()
    take.approve_count()
    assert take.at_location(pan) == (17, 450)


def test_items_without_a_cost(take: Take) -> None:
    gift, found = take.item("GIFT"), take.item("FOUND")
    take.buy(gift, "2", "0")
    take.start()
    take.enter(gift, "3")
    take.enter(found, "1")
    take.submit()
    rows = take.review()
    assert rows["GIFT"]["warnings"] and not rows["GIFT"]["problems"]
    assert "set its cost first" in rows["FOUND"]["problems"][0] and rows["FOUND"]["is_found"]
    assert "'FOUND'" in take.approve_count(409)["detail"]
    take.db.execute(update(InventoryItem).where(InventoryItem.sku == "FOUND").values(unit_cost=30))
    take.db.commit()
    take.approve_count()
    assert take.at_location(found) == (1, 30) and take.at_location(gift) == (3, 0)
    assert sorted(take.journal(take.adjustment()["journal_entry_id"])) == [
        *sorted([dr(INV, "30"), cr(SHRINKAGE, "30")])]
    take.check()


# ---------------------------------------------------------------- packs, weights, labels


def test_packs_weights_and_labels(take: Take) -> None:
    cup = take.item("CUP")
    take.ok(f"/api/items/{cup}/units", {"unit_code": "carton", "factor_to_base": "12"})
    take.buy(cup, "41", "10")
    rice = take.item("RICE", unit_of_measure="kg", whole_units_only=False, scale_code=77)
    take.buy(rice, "2", "100")
    take.start()
    carton = {"unit_code": "carton", "unit_factor": "12", "quantity": "3"}
    take.enter(cup, {"entry": carton}, "5")
    assert "now 12" in take.enter(
        cup, {"entry": {**carton, "unit_factor": "10"}}, mode="replace", status=409)["detail"]
    assert "whole" in take.enter(cup, "1.5", mode="replace", status=422)["detail"]
    take.enter(rice, "1.25", "0.7355")
    lines = {ln["sku"]: D(ln["counted_qty"]) for ln in take.get("/lines?filter=counted")["items"]}
    assert lines == {"CUP": 41, "RICE": D("1.9855")}
    detail = take.get(f"/items/{cup}")
    assert detail["units"] == [{"unit_code": "carton", "unit_factor": "12.000000"}]
    assert sorted(D(e["quantity"]) for e in detail["entries"]) == [5, 36]


def test_scanning(take: Take) -> None:
    cup = take.item("CUP")
    pack = take.ok(f"/api/items/{cup}/units", {"unit_code": "carton", "factor_to_base": "12"})
    take.ok("/api/barcodes", {
        "entity_type": "item", "item_id": cup, "item_unit_id": pack["id"],
        "barcode_value": "CARTON-CUP"})
    rice = take.item("RICE", unit_of_measure="kg", whole_units_only=False, scale_code=77,
                     selling_price="100")
    drill = take.item("DRILL", is_serialized=True)
    take.item("REPAIR", item_type="service")
    res = take.http.patch("/api/settings", json={"scale_barcode_formats": [WEIGHT, PRICE]})
    assert res.status_code == 200, res.text
    take.start()

    def scan(code: str) -> Any:
        return take.do("scan", {"code": code})

    found = scan("CARTON-CUP")
    assert (found["status"], found["unit_code"], D(found["unit_factor"])) == (
        "matched", "carton", 12)
    assert found["item"]["item_id"] == cup and not found["item"]["on_list"]
    assert scan("cup")["item"]["sku"] == "CUP"
    assert scan("NOTHING")["status"] == "unknown"
    assert "create the product first" in scan("NOTHING")["message"]
    assert "serial numbers" in scan("DRILL")["message"]
    assert scan("REPAIR")["status"] == "refused"
    assert "serial numbers" in take.enter(drill, "1", status=422)["detail"]
    weight = scan(_label("20", 77, 1250))
    assert (weight["status"], D(weight["quantity"])) == ("matched", D("1.25"))
    assert weight["item"]["item_id"] == rice
    price = scan(_label("21", 77, 12500))
    assert price["status"] == "refused" and "Weigh the goods" in price["message"]


# --------------------------------------------------------- what is counted and what is not


def test_only_a_typed_zero_makes_zero(take: Take) -> None:
    pan, pot, lid = (take.stocked(s, "20", "10") for s in ("PAN", "POT", "LID"))
    empty = take.stocked("EMPTY", "1", "10")
    take.sell(empty, "1")
    started = take.start()
    assert started["progress"]["listed"] == 4
    take.enter(pan, "0")
    take.enter(lid, "20")
    take.submit()
    review = take.get("/review")
    assert review["totals"]["not_counted"] == 2 and D(review["totals"]["uncounted_value"]) == 200
    assert set(take.review("not_counted")) == {"POT", "EMPTY"}
    take.approve_count()
    assert [take.at_location(i)[0] for i in (pan, pot, lid)] == [0, 20, 20]
    assert take.db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.reference_id == take.count["adjustment_code"])) == 1
    take.check()


def test_no_differences_posts_nothing(take: Take) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    assert "Nothing is counted" in take.submit(422)["detail"]
    take.enter(pan, "20")
    before = take.snapshot()
    done = take.post()
    assert done["status"] == "posted" and done["stock_adjustment_id"] is None
    assert take.snapshot() == before
    # The location is free again.
    take.start()


def test_scopes_and_one_open_count(take: Take) -> None:
    kitchen = take.ok("/api/categories", {"name": "Kitchen"})["id"]
    pans = take.ok("/api/categories", {"name": "Pans", "parent_id": kitchen})["id"]
    pan = take.item("PAN", category_id=pans)
    take.buy(pan, "2", "10")
    soap = take.stocked("SOAP", "2", "10")
    drill = take.item("DRILL", is_serialized=True)
    take.db.add(InventoryBalance(item_id=uuid.UUID(drill), location_id=uuid.UUID(take.main)))
    take.db.commit()
    first = take.start(scope_kind="categories", category_ids=[kitchen])
    assert first["category_names"] == ["Kitchen"] and first["serial_items"] == 1
    assert [ln["sku"] for ln in take.get("/lines")["items"]] == ["PAN"]
    again = take.start(409)
    assert again["code"] == "count_open" and first["number"] in again["detail"]
    take.do("cancel", {"reason": "Wrong shelf"})
    take.enter(pan, "1", status=409)

    take.start(scope_kind="chosen")
    assert take.count["progress"]["listed"] == 0
    take.enter(soap, "1")
    take.post()
    assert take.review()["SOAP"]["is_found"] is False
    assert take.at_location(soap)[0] == 1 and take.at_location(pan)[0] == 2
    take.start(422, scope_kind="categories")
    take.start(422, category_ids=[kitchen])
    take.check()


def test_send_back_leave_out_and_revision(take: Take) -> None:
    pan, pot, lid = (take.stocked(s, "20", "10") for s in ("PAN", "POT", "LID"))
    take.start()
    for item in (pan, pot, lid):
        take.enter(item, "15")
    take.submit()
    stale = take.count["revision"]
    back = take.do("send-back", {"item_ids": [pan], "reason": "Please check"})
    assert back["status"] == "counting" and back["progress"]["recount"] == 1
    assert take.get(f"/items/{pan}")["counted_qty"] is None
    take.get("/review", 409)
    # Left without a new count, the item stays as it is.
    take.submit()
    after = take.do("leave-out", {"item_ids": [pot], "reason": "Broken scale"})
    assert after["revision"] == take.count["revision"] + 1 == stale + 2
    assert take.approve_count(409)["code"] == "count_changed"
    take.count = after
    assert D(take.review()["POT"]["counted"]) == 15  # still readable
    assert take.get("/review")["totals"]["differences"] == 1
    take.approve_count()
    assert [take.at_location(i)[0] for i in (pan, pot, lid)] == [20, 20, 15]
    actions = take.db.scalars(
        select(AuditLog.action).where(AuditLog.entity_type == "stock_count")
        .order_by(AuditLog.created_at)
    ).all()
    assert actions == [f"stock_count.{a}" for a in (
        "start", "submit", "send_back", "submit", "leave_out", "approve")]
    take.check()


def test_an_item_that_was_left_out_can_be_counted_again(take: Take) -> None:
    pan, pot = take.stocked("PAN", "20", "10"), take.stocked("POT", "20", "10")
    take.start()
    take.enter(pan, "15")
    take.enter(pot, "15")
    take.submit()
    take.do("leave-out", {"item_ids": [pan], "reason": "Not sure"})
    take.adjust(pan, direction="decrease", quantity="1")  # no longer held by the count
    take.do("send-back", {"item_ids": [pot], "reason": "Check both"})
    assert "left out" in take.enter(pan, "4", mode="add", status=409)["detail"]
    take.enter(pan, "19", mode="replace")
    take.enter(pot, "20")
    take.post()
    assert take.at_location(pan)[0] == 19 and take.at_location(pot)[0] == 20
    take.check()


def test_taking_back_an_entry(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    keeper = take.user("warehouse_keeper", take.ho)
    take.enter(pan, "12", by=keeper)
    take.enter(pan, "80", mode="add")
    mine = next(e for e in take.get(f"/items/{pan}")["entries"] if e["is_mine"])
    url = f"entries/{mine['id']}/void"
    assert "Only the person" in take.do(url, {"reason": "Not mine"}, 403, by=keeper)["detail"]
    out = take.do(url, {"reason": "Typed 80, not 8"})
    assert D(out["counted_qty"]) == 12 and len(out["entries"]) == 2
    take.do(url, {"reason": "Twice"}, 409)
    other = next(e for e in out["entries"] if not e["is_mine"])
    out = take.do(f"entries/{other['id']}/void", {"reason": "Mistake"}, by=keeper)
    assert out["counted_qty"] is None
    assert take.get()["progress"]["counted"] == 0
    take.do(f"entries/{uuid.uuid4()}/void", {"reason": "Unknown"}, 404)


def test_replayed_approval_posts_once(take: Take) -> None:
    pan = take.stocked("PAN", "20", "450")
    take.start()
    take.enter(pan, "17")
    take.submit()
    key, revision = uuid.uuid4().hex, take.count["revision"]
    first = take.do("approve", {"revision": revision}, key=key)
    assert take.do("approve", {"revision": revision}, key=key) == first
    assert take.do("approve", {"revision": revision}, 409)["code"] == "count_status"
    assert take.at_location(pan)[0] == 17
    res = take.http.post(f"{COUNTS}/{take.count['id']}/submit")
    assert res.status_code == 422 and "Idempotency-Key" in res.text


# -------------------------------------------------------------------- what stands in the way


def test_later_sales_that_do_not_fit_and_reserved_stock(take: Take) -> None:
    pan, pot = take.stocked("PAN", "20", "10"), take.stocked("POT", "20", "10")
    take.start()
    take.enter(pan, "2")
    take.enter(pot, "3")
    take.sell(pan, "5")
    assert take.problems() == {"PAN": {"sold_more"}}
    take.enter(pan, "15", mode="replace")
    take.submit()
    take.db.execute(update(InventoryBalance).where(
        InventoryBalance.item_id == uuid.UUID(pot)).values(quantity_reserved=5))
    take.db.commit()
    before = take.snapshot()
    assert "5 are reserved" in take.approve_count(409)["detail"]
    assert take.snapshot() == before
    take.count = take.do("leave-out", {"item_ids": [pot], "reason": "Reserved"})
    take.approve_count()


def test_pending_adjustment_blocks_until_it_is_decided(take: Take) -> None:
    pan = take.stocked("PAN", "10", "10")
    take.start()
    asked = take.ask(pan, "damaged", direction="decrease", quantity="2")
    take.enter(pan, "8")
    assert take.problems() == {"PAN": {"pending_adjustment"}}
    assert asked["reference_code"] in take.get("/problems")[0]["message"]
    before = take.snapshot()
    held = take.send("POST", f"{ADJUST}/{asked['id']}/approve", {})
    assert held.status_code == 409 and held.json()["code"] == "being_counted"
    assert take.count["number"] in held.json()["detail"] and take.snapshot() == before
    take.ok(f"{ADJUST}/{asked['id']}/reject", {"decision_notes": "The count has it"})
    take.submit()
    asked = take.ask(pan, "damaged", direction="decrease", quantity="1")
    assert asked["reference_code"] in take.approve_count(409)["detail"]
    take.ok(f"{ADJUST}/{asked['id']}/reject", {"decision_notes": "The count has it"})
    take.approve_count()
    assert take.at_location(pan)[0] == 8
    take.check()


def test_correction_between_counting_and_typing(take: Take) -> None:
    pan = take.stocked("PAN", "10", "10")
    take.start()
    take.shift(3)
    done = take.adjust(pan, direction="decrease", quantity="2")
    take.paper(pan, "8", ago(hours=2), ago(hours=1))
    assert take.problems() == {"PAN": {"corrected_after_count"}}
    take.enter(pan, "8", mode="replace")
    assert take.problems() == {}
    take.do("cancel", {"reason": "Start again"})
    take.undo_adjustment(done)


def test_archived_items(take: Take) -> None:
    pan, old = take.stocked("PAN", "10", "10"), take.stocked("OLD", "10", "10")

    def status(item: str, value: str) -> None:
        take.db.execute(
            update(InventoryItem).where(InventoryItem.id == uuid.UUID(item)).values(status=value))
        take.db.commit()

    status(old, "archived")
    take.start()
    assert [ln["sku"] for ln in take.get("/lines")["items"]] == ["PAN"]
    assert "archived" in take.enter(old, "1", status=422)["detail"]
    status(pan, "discontinued")
    take.enter(pan, "9")
    status(pan, "archived")
    take.submit()
    assert [a["sku"] for a in take.get("/review")["archived"]] == ["OLD", "PAN"]
    assert "restore it first" in take.approve_count(409)["detail"]
    status(pan, "active")
    take.approve_count()
    assert take.at_location(pan)[0] == 9


# ----------------------------------------------------------------------------- batches


def _batch(take: Take, item: str, number: str, quantity: str) -> dict[str, Any]:
    return {"quantity": quantity, "batch": {"batch_id": take.batch_id(item, number)}}


@pytest.fixture()
def milk(take: Take) -> tuple[Take, str]:
    item = take.tracked("MILK")
    take.buy_lots(item, lot("A", "4", 30), lot("B", "6", 180), cost="450")
    return take, item


def test_swapped_batches_move_without_a_journal(milk: tuple[Take, str]) -> None:
    take, item = milk
    take.start()
    take.enter(item, _batch(take, item, "A", "5"), _batch(take, item, "B", "5"))
    before = take.snapshot()
    done = take.post()
    assert done["stock_adjustment_id"] is None and take.snapshot() == before
    assert take.lots(item) == {"A": 5, "B": 5}
    moved = take.db.scalars(select(StockBatchEntry.reason).where(
        StockBatchEntry.entry_type == "move")).all()
    assert moved == [f"Stock take {done['number']}"] * 2
    row = take.review()["MILK"]
    assert [(m["from_batch_no"], m["to_batch_no"], D(m["quantity"])) for m in row["moves"]] == [
        ("B", "A", 1)]
    take.check()


def test_shortage_and_swap(milk: tuple[Take, str]) -> None:
    take, item = milk
    take.start()
    take.enter(item, _batch(take, item, "A", "6"), _batch(take, item, "B", "3"))
    take.sell(item, "2")  # the system takes them from A; the count is not disturbed
    take.post()
    adjustment = take.adjustment()
    assert [(b["batch_no"], D(b["quantity"])) for b in adjustment["lines"][0]["batches"]] == [
        ("B", 1)]
    assert take.journal(adjustment["journal_entry_id"]) == [dr(SHRINKAGE, "450"), cr(INV, "450")]
    assert take.lots(item) == {"A": 4, "B": 3}
    take.check()
    # Undoing the adjustment gives the goods back; the moves between batches stay.
    take.undo_adjustment(adjustment)
    assert take.lots(item) == {"A": 4, "B": 4}
    take.check()


def test_a_later_date_needs_the_owner(milk: tuple[Take, str]) -> None:
    take, item = milk
    take.start()
    take.enter(item, _batch(take, item, "A", "2"), _batch(take, item, "B", "7"))
    take.submit()
    assert take.get("/review")["needs_batch_correct"] is True
    manager = take.user("branch_manager", take.ho)
    before = take.snapshot()
    assert "Only the owner" in take.approve_count(403, by=manager)["detail"]
    assert take.snapshot() == before and take.lots(item) == {"A": 4, "B": 6}
    owner = take.user("owner_admin")
    take.approve_count(by=owner)
    assert take.lots(item) == {"A": 2, "B": 7}
    take.check()


def test_new_batches_and_older_stock(take: Take) -> None:
    item = take.stocked("MILK", "10", "450")
    take.track(item)
    take.start()
    refused = take.enter(item, "10", status=422)
    assert refused["code"] == "batch_required"
    new = {"batch_no": "N1", "expiry_date": lot("N1", "1", 50)["expiry_date"]}
    take.enter(item, {"quantity": "4", "batch": new}, _batch(take, item, OLD, "7"))
    # The same new number with another date is a wrong label.
    other = {**new, "expiry_date": lot("N1", "1", 51)["expiry_date"]}
    clash = take.enter(item, {"quantity": "1", "batch": other}, mode="add", status=409)
    assert clash["code"] == "batch_date_differs"
    assert take.problems() == {}
    take.post()
    assert take.lots(item) == {"OLD": 7, "N1": 4} and take.at_location(item)[0] == 11
    take.check()

    take.start()
    take.enter(item, _batch(take, item, OLD, "8"), _batch(take, item, "N1", "3"))
    assert take.problems() == {}  # the count is hidden, so only the approver hears it
    take.submit()
    assert "Too many are entered" in take.approve_count(409)["detail"]


def test_a_new_batch_that_arrives_before_the_approval(take: Take) -> None:
    item = take.tracked("MILK")
    take.buy_lots(item, lot("A", "4", 30), cost="450")
    take.start()
    new = {"batch_no": "N1", "expiry_date": lot("N1", "1", 50)["expiry_date"]}
    take.enter(item, _batch(take, item, "A", "4"), {"quantity": "1", "batch": new})
    take.submit()
    take.buy_lots(item, lot("N1", "5", 50), cost="450")
    take.approve_count()
    assert take.lots(item) == {"A": 4, "N1": 6}
    take.check()


def test_every_batch_with_stock_must_be_confirmed(milk: tuple[Take, str]) -> None:
    take, item = milk
    take.start()
    take.enter(item, _batch(take, item, "A", "4"))
    problem = take.get("/problems")[0]
    assert problem["code"] == "batches_open" and [b["batch_no"] for b in problem["batches"]] == [
        "B"]
    assert not any(ch.isdigit() for ch in problem["message"].replace("0", ""))
    take.enter(item, _batch(take, item, "B", "0"), mode="add")
    take.post()
    assert take.lots(item) == {"A": 4}
    take.check()


def test_expired_goods_are_counted_normally(milk: tuple[Take, str]) -> None:
    take, item = milk
    take.correct(item, "A", expiry_date=lot("A", "1", -3)["expiry_date"])
    take.start()
    take.enter(item, _batch(take, item, "A", "3"), _batch(take, item, "B", "6"))
    take.post()
    assert take.lots(item) == {"A": 3, "B": 6}
    take.check()


# ------------------------------------------------------------------ guards and master data


def test_corrections_wait_for_the_count(milk: tuple[Take, str]) -> None:
    take, item = milk
    pan = take.stocked("PAN", "10", "10")
    done = take.adjust(pan, direction="decrease", quantity="1")
    received = take.at(take.ho, "POST", "/api/inventory/receive", {
        "item_id": pan, "location_id": take.main, "quantity": "2", "unit_cost": "10"}, 201)
    take.start()
    # Listed is not counted.
    take.adjust(pan, direction="increase", quantity="1")
    take.enter(pan, "12")
    take.enter(item, _batch(take, item, "A", "4"), _batch(take, item, "B", "6"))
    number = take.count["number"]
    move = {"location_id": take.main, "from_batch_id": take.batch_id(item, "B"),
            "to": {"batch_id": take.batch_id(item, "A")}, "quantity": "1", "reason": "Wrong box"}
    for method, url, body in (
        ("POST", f"{ADJUST}/{done['id']}/reverse", {"reason": "Wrong"}),
        ("POST", f"/api/movements/{received['id']}/reverse", {"reason": "Wrong"}),
        ("DELETE", f"/api/movements/{received['id']}", None),
        ("PUT", f"/api/items/{item}/batch-tracking",
         {"track_batch": True, "track_expiry": False, "reason": "Switch"}),
        ("POST", "/api/inventory/batches/move", move),
    ):
        before = take.snapshot()
        res = take.http.request(method, url, json=body, headers={"Idempotency-Key": "k" + url})
        assert res.status_code == 409 and number in res.json()["detail"], (url, res.text)
        assert take.snapshot() == before
    # Documents go on, and so do corrections at another location.
    take.sell(pan, "1")
    take.post()
    take.undo_adjustment(done)


def test_master_data_waits_for_an_open_count(take: Take) -> None:
    rice = take.item("RICE", unit_of_measure="kg", whole_units_only=False)
    shelf = take.ok("/api/locations", {"code": "BACK", "name": "Back room"})["id"]
    take.start(location_id=shelf)
    take.enter(rice, "1.5")
    number = take.count["number"]

    def refused(method: str, url: str, body: Any = None) -> None:
        res = take.send(method, url, body)
        assert res.status_code == 409, res.text
        assert number in res.text or "stock takes" in res.text, res.text
        take.db.rollback()

    refused("PATCH", f"/api/locations/{shelf}", {"is_active": False})
    refused("PATCH", f"/api/items/{rice}", {"whole_units_only": True})
    refused("PATCH", f"/api/items/{rice}", {"unit_of_measure": "g"})
    refused("DELETE", f"/api/items/{rice}")
    refused("DELETE", f"/api/items/{rice}?force=true")
    take.do("cancel", {"reason": "Not needed"})
    res = take.send("DELETE", f"/api/locations/{shelf}")
    assert res.status_code == 409
    take.db.rollback()
    assert take.send("PATCH", f"/api/locations/{shelf}", {"is_active": False}).status_code == 200
    assert take.send("DELETE", f"/api/items/{rice}?force=true").status_code in (200, 204)
    assert take.db.scalar(select(func.count()).select_from(StockCountLine)) == 0


def test_branch_with_an_open_count_stays_on(take: Take) -> None:
    take.call("POST", COUNTS, {"location_id": take.b2_loc}, 201, branch=take.b2)
    res = take.send("PATCH", f"/api/branches/{take.b2}", {"is_active": False})
    assert res.status_code == 409 and "QSH-CNT-00001" in res.json()["detail"]


def test_sheet_and_csv(milk: tuple[Take, str]) -> None:
    take, item = milk
    pan = take.stocked("=PAN", "37", "11")
    take.start()
    sheet = take.get("/sheet")
    assert [r["sku"] for r in sheet["rows"]] == ["=PAN", "MILK"]
    assert [b["batch_no"] for b in sheet["rows"][1]["batches"]] == ["A", "B"]
    take.enter(pan, "36")
    assert [r["sku"] for r in take.get("/sheet?only_open=true")["rows"]] == ["MILK"]
    take.enter(item, _batch(take, item, "A", "4"), _batch(take, item, "B", "6"))
    take.submit()
    res = take.http.get(f"{take.url}/review.csv")
    rows = res.text.splitlines()
    assert rows[0].startswith("sku,name,unit,batch,expiry_date,expected,counted,difference")
    assert rows[1].startswith("'=PAN,'=PAN,pcs,,,37,36,-1,0,11,-11,shop_admin,")
    assert sum(1 for r in rows if r.endswith(",batch,")) == 2  # no cost basis


def test_lists_and_search(take: Take) -> None:
    for sku in ("PAN", "POT", "LID"):
        take.stocked(sku, "3", "10")
    take.start()
    assert [ln["sku"] for ln in take.get("/lines?search=p")["items"]] == ["PAN", "POT"]
    page = take.get("/lines?page_size=1&page=2")
    assert (page["total"], [ln["sku"] for ln in page["items"]]) == (3, ["PAN"])
    listed = take.ok(f"{COUNTS}?status=counting", method="GET")
    assert listed["total"] == 1 and listed["items"][0]["progress"]["not_counted"] == 3
    assert take.ok(f"{COUNTS}?status=posted", method="GET")["total"] == 0
