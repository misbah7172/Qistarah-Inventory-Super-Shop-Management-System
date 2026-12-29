"""Findings of the accounting and security reviews of the stock take."""

import csv
import io
import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.models.accounting import JournalEntry
from app.models.role import Role, RolePermission
from app.models.settings import AuditLog
from tests.conftest import login_client, make_user, set_role_permissions
from tests.stock_take import Take, ago, wall
from tests.test_batches import OLD, day, lot
from tests.test_document_posting_characterization import INV, cr, dr, shop
from tests.test_negative_stock import DIFF, SHRINKAGE

__all__ = ["shop"]  # fixture
D = Decimal


@pytest.fixture()
def take(shop: Any) -> Take:
    return Take(shop)


def _person(take: Take, role: str, name: str, *branches: str) -> TestClient:
    user = make_user(take.db, username=name, role=role)
    if branches:
        take.at(take.ho, "PUT", f"/api/branches/users/{user.id}",
                {"branch_ids": list(branches), "default_branch_id": branches[0]})
    http = TestClient(take.http.app)
    http.headers.update(login_client(http, name))
    return http


def _audits(take: Take, action: str) -> list[dict[str, Any]]:
    take.db.expire_all()
    return [dict(d or {}) for d in take.db.scalars(
        select(AuditLog.details).where(AuditLog.action == f"stock_count.{action}")
        .order_by(AuditLog.created_at))]


def _batch(take: Take, item: str, number: str, quantity: str) -> dict[str, Any]:
    return {"quantity": quantity, "batch": {"batch_id": take.batch_id(item, number)}}


def _new(number: str, days: int, quantity: str) -> dict[str, Any]:
    return {"quantity": quantity, "batch": {"batch_no": number, "expiry_date": day(days)}}


# ------------------------------------------------------------ S1: nothing tells the quantity


@pytest.mark.parametrize("counted", ["9", "10", "11"])
def test_older_stock_does_not_tell_the_quantity(take: Take, counted: str) -> None:
    milk = take.stocked("MILK", "10", "450")
    take.track(milk)
    take.start()
    take.enter(milk, _batch(take, milk, OLD, counted))
    assert take.get("/problems") == []
    take.submit()
    assert take.get("/problems") == []
    row = take.review()["MILK"]
    assert bool(row["problems"]) == (counted == "11")
    if counted == "11":
        assert "Too many are entered" in take.approve_count(409)["detail"]
    else:
        take.approve_count()
        take.check()


def test_older_stock_stops_the_submit_of_an_open_count(take: Take) -> None:
    milk = take.stocked("MILK", "10", "450")
    take.track(milk)
    take.start(is_blind=False)
    take.enter(milk, _batch(take, milk, OLD, "11"))
    assert take.problems() == {"MILK": {"older_stock"}}
    take.submit(409)


@pytest.mark.parametrize("counted", ["2", "3", "4"])
def test_sold_more_does_not_tell_the_quantity(take: Take, counted: str) -> None:
    """Three in the books, five sold after the count: below zero whatever was counted."""
    take.allow()
    pan = take.stocked("PAN", "3", "450")
    take.start()
    take.enter(pan, counted)
    take.sell(pan, "5")
    assert take.problems() == {"PAN": {"sold_more"}}
    take.submit(409)


# ------------------------------------------------------------------- S2: who sees the stock


def test_only_an_approver_starts_a_count_that_shows_the_stock(take: Take) -> None:
    take.stocked("PAN", "7", "10")
    keeper = take.user("warehouse_keeper", take.ho)
    assert "stock:count_approve" in take.start(403, by=keeper, is_blind=False)["detail"]
    take.start(by=_person(take, "branch_manager", "manager", take.ho), is_blind=False)


def test_an_open_count_hides_the_stock_from_who_may_not_see_it(take: Take) -> None:
    pan = take.stocked("PAN", "7", "10")
    held = set(take.db.scalars(
        select(RolePermission.permission).join(RolePermission.role)
        .where(Role.code == "cashier")))
    keep = {"stock:count", "branches:read"}
    set_role_permissions(take.db, "cashier", add=keep, remove=held - keep)
    counter = take.user("cashier", take.ho)
    keeper = take.user("warehouse_keeper", take.ho)
    take.start(is_blind=False)
    entry = take.enter(pan, "6", by=counter) and take.get(f"/items/{pan}")["entries"][0]["id"]

    def answers(by: TestClient) -> list[Any]:
        return [
            take.get("/lines", by=by)["items"][0],
            take.get(f"/items/{pan}", by=by),
            take.do("scan", {"code": "PAN"}, by=by)["item"],
        ]

    assert all("on_hand" not in a for a in answers(counter))
    assert all(D(a["on_hand"]) == 7 for a in answers(keeper))
    taken = take.do(f"entries/{entry}/void", {"reason": "Wrong"}, by=counter)
    assert "on_hand" not in taken


# -------------------------------------------------------------- S3: who worked on the count


def test_taking_back_the_own_entry_does_not_make_an_approver(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    one = _person(take, "branch_manager", "manager_one", take.ho)
    keeper = take.user("warehouse_keeper", take.ho)
    take.start()
    take.enter(pan, "18", by=one)
    entry = take.get(f"/items/{pan}", by=one)["entries"][0]["id"]
    take.do(f"entries/{entry}/void", {"reason": "Mistake"}, by=one)
    take.enter(pan, "17", by=keeper)
    take.submit(by=keeper)
    assert take.get(by=one)["worked_on"] is True
    take.approve_count(403, by=one)
    [audit] = _audits(take, "void")
    assert audit == {
        "number": take.count["number"], "sku": "PAN", "reason": "Mistake",
        "entries": [{"quantity": "18", "batch": None, "counted_by": "manager_one"}],
    }


def test_replacing_the_own_entry_does_not_make_an_approver(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    one = _person(take, "branch_manager", "manager_one", take.ho)
    keeper = take.user("warehouse_keeper", take.ho)
    take.start()
    take.enter(pan, "18", by=one)
    take.enter(pan, "19", mode="replace", by=one)
    assert _audits(take, "replace") == []  # nobody else's work
    take.enter(pan, "17", mode="replace", by=keeper)
    take.submit(by=keeper)
    take.approve_count(403, by=one)


def test_who_was_replaced_by_somebody_else_may_approve(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    one = _person(take, "branch_manager", "manager_one", take.ho)
    keeper = take.user("warehouse_keeper", take.ho)
    take.start()
    take.enter(pan, "18", by=one)
    take.enter(pan, "17", mode="replace", by=keeper)
    [audit] = _audits(take, "replace")
    assert audit == {
        "number": take.count["number"], "sku": "PAN",
        "entries": [{"quantity": "18", "batch": None, "counted_by": "manager_one"}],
    }
    take.submit(by=keeper)
    row = take.review("voided")["PAN"]
    [voided] = row["voided"]
    assert (D(voided["quantity"]), voided["counted_by"], voided["voided_by"], voided["reason"]) == (
        18, "manager_one", "user_warehouse_keeper", "Counted again")
    assert row["counted_by"] == ["user_warehouse_keeper"]
    take.approve_count(by=one)
    assert take.at_location(pan)[0] == 17


# ------------------------------------------------------------------- S4: later expiry dates


@pytest.fixture()
def milk(take: Take) -> tuple[Take, str]:
    item = take.tracked("MILK")
    take.buy_lots(item, lot("A", "5", 30), lot("C", "5", 180), cost="10")
    return take, item


def test_a_later_date_is_seen_behind_a_loss(milk: tuple[Take, str]) -> None:
    """A lost 2, C lost 2 and a batch between them gained 2. The pairing C -> B is harmless, but
    goods of A can just as well have got the label of B."""
    take, item = milk
    pan = take.stocked("PAN", "5", "10")
    manager = take.user("branch_manager", take.ho)
    take.start()
    take.enter(item, _batch(take, item, "A", "3"), _batch(take, item, "C", "3"), _new("B", 90, "2"))
    take.enter(pan, "4")
    take.submit()
    assert take.get("/review")["needs_batch_correct"] is True
    assert "MILK" in take.approve_count(403, by=manager)["detail"]
    # The right to correct batches alone is for the own branch; this needs all branches too.
    set_role_permissions(take.db, "branch_manager", add={"stock:batch_correct"})
    take.approve_count(403, by=manager)
    set_role_permissions(take.db, "branch_manager", remove={"stock:batch_correct"})
    take.count = take.do("leave-out", {"item_ids": [item], "reason": "Ask owner"}, by=manager)
    assert take.get("/review")["needs_batch_correct"] is False
    take.approve_count(by=manager)
    assert take.lots(item) == {"A": 5, "C": 5} and take.at_location(pan)[0] == 4
    take.check()


def test_the_owner_approves_a_later_date(milk: tuple[Take, str]) -> None:
    take, item = milk
    take.start()
    take.enter(item, _batch(take, item, "A", "3"), _batch(take, item, "C", "3"), _new("B", 90, "2"))
    take.submit()
    take.approve_count(by=take.user("owner_admin"))
    assert take.lots(item) == {"A": 3, "C": 3, "B": 2}
    take.check()


@pytest.mark.parametrize("how", ["adjustment", "count", "undone", "later"])
def test_gain_after_a_loss_of_earlier_goods_warns(milk: tuple[Take, str], how: str) -> None:
    take, item = milk
    if how == "count":
        take.start()
        take.enter(item, _batch(take, item, "A", "3"), _batch(take, item, "C", "5"))
        take.post()
    else:
        lost = "C" if how == "later" else "A"
        done = take.adjust(item, reason="damaged", direction="decrease", quantity="2",
                           batches=take.pick(item, **{lost: "2"}))
        if how == "undone":
            take.undo_adjustment(done)
    here = take.lots(item)
    gains = "A" if how == "later" else "C"
    take.start()
    take.enter(item, *(_batch(take, item, n, str(q + (2 if n == gains else 0)))
                       for n, q in here.items()))
    take.submit()
    row = take.review()["MILK"]
    warned = any("last 90 days" in w for w in row["warnings"])
    assert warned == (how in ("adjustment", "count")), row["warnings"]
    # Only a warning: the manager can approve.
    take.approve_count(by=take.user("branch_manager", take.ho))
    take.check()


@pytest.mark.parametrize("how", ["adjustment", "count", "undone", "earlier"])
def test_loss_after_a_gain_of_later_goods_warns(milk: tuple[Take, str], how: str) -> None:
    """The same swap the other way round: first the new label is found, then the old one lost."""
    take, item = milk
    if how == "count":
        take.start()
        take.enter(item, _batch(take, item, "A", "5"), _batch(take, item, "C", "5"),
                   _new("D", 300, "2"))
        take.post()
    else:
        gained = "A" if how == "earlier" else "C"
        done = take.adjust(item, reason="found_stock", direction="increase", quantity="2",
                           batches=take.pick(item, **{gained: "2"}))
        if how == "undone":
            take.undo_adjustment(done)
    here = take.lots(item)
    loses = "C" if how == "earlier" else "A"
    take.start()
    take.enter(item, *(_batch(take, item, n, str(q - (2 if n == loses else 0)))
                       for n, q in here.items()))
    take.submit()
    row = take.review()["MILK"]
    warned = any("last 90 days" in w for w in row["warnings"])
    assert warned == (how in ("adjustment", "count")), row["warnings"]
    take.approve_count(by=take.user("branch_manager", take.ho))
    take.check()


# -------------------------------------------------------- S5: cancelled and sent back counts


def test_cancelling_a_submitted_count_leaves_a_trace(take: Take) -> None:
    pan, pot = take.stocked("PAN", "20", "10"), take.stocked("POT", "20", "7")
    take.start()
    take.enter(pan, "17")
    take.enter(pot, "22")
    take.submit()
    take.do("cancel", {"reason": "Not wanted"})
    [audit] = _audits(take, "cancel")
    assert audit == {
        "number": take.count["number"], "reason": "Not wanted", "was": "submitted",
        "differences": 2, "loss_quantity": "3", "gain_quantity": "2",
        "loss_value": "30.0000", "gain_value": "14.0000",
        "lines": [
            {"sku": "PAN", "expected": "20", "counted": "17"},
            {"sku": "POT", "expected": "20", "counted": "22"},
        ],
        "lines_not_listed": 0,
    }
    take.sell(pan, "1")
    rows = take.review("differences")
    assert {s: D(r["difference"]) for s, r in rows.items()} == {"PAN": -3, "POT": 2}
    assert rows["PAN"]["moved_after_count"] == 0 and rows["PAN"]["problems"] == []
    assert take.http.get(f"{take.url}/review.csv").status_code == 200
    for action, body in (("approve", {"revision": 1}), ("send-back", {
            "item_ids": [pan], "reason": "Again"})):
        take.do(action, body, 409)

    take.start()
    take.enter(pan, "19")
    take.do("cancel", {"reason": "Not wanted"})
    take.get("/review", 409)  # never submitted
    assert _audits(take, "cancel")[1] == {
        "number": take.count["number"], "reason": "Not wanted", "was": "counting"}


def test_sending_back_leaves_a_trace(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "17")
    take.submit()
    take.do("send-back", {"item_ids": [pan], "reason": "Check"})
    [audit] = _audits(take, "send_back")
    assert audit["items"] == [{"sku": "PAN", "expected": "20", "counted": "17"}]


def test_sending_back_does_not_wipe_the_other_differences(take: Take) -> None:
    pan, pot = take.stocked("PAN", "80", "10"), take.stocked("POT", "20", "7")
    lid = take.stocked("LID", "9", "1")
    take.start()
    take.enter(pan, "30")
    take.enter(pot, "20")
    take.enter(lid, "5")
    take.submit()
    take.do("leave-out", {"item_ids": [lid], "reason": "Ask"})
    take.do("send-back", {"item_ids": [pot], "reason": "Check"})
    take.do("cancel", {"reason": "Not wanted"})
    [audit] = _audits(take, "send_back")
    assert audit["items"] == [{"sku": "POT", "expected": "20", "counted": "20"}]
    assert (audit["differences"], audit["loss_quantity"], audit["gain_quantity"]) == (1, "50", "0")
    assert (D(audit["loss_value"]), D(audit["gain_value"])) == (500, 0)
    assert audit["lines"] == [
        {"sku": "PAN", "expected": "80", "counted": "30"},
        {"sku": "LID", "expected": "9", "counted": "5", "left_out": True},
    ]


def test_moves_between_batches_are_in_the_trace(milk: tuple[Take, str]) -> None:
    take, item = milk
    take.start()
    take.enter(item, _batch(take, item, "A", "3"), _batch(take, item, "C", "7"))
    take.submit()
    take.do("cancel", {"reason": "Not wanted"})
    [audit] = _audits(take, "cancel")
    assert audit["differences"] == 1 and audit["lines"] == [{
        "sku": "MILK", "expected": "10", "counted": "10",
        "moves": [{"from": "A", "to": "C", "quantity": "2"}]}]


@pytest.mark.parametrize("action", ["cancel", "send_back"])
def test_the_trace_of_a_large_count_is_cut(
    take: Take, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    monkeypatch.setattr("app.services.stock_count_service.MAX_AUDITED_LINES", 2)
    items = {sku: take.stocked(sku, "10", cost)
             for sku, cost in (("A1", "1"), ("B2", "50"), ("C3", "9"), ("D4", "2"))}
    take.start()
    for item in items.values():
        take.enter(item, "8")
    take.submit()
    if action == "cancel":
        take.do("cancel", {"reason": "Not wanted"})
    else:
        take.do("send-back", {"item_ids": list(items.values()), "reason": "Check"})
    [audit] = _audits(take, action)
    assert [ln["sku"] for ln in audit["lines"]] == ["B2", "C3"]
    assert (audit["lines_not_listed"], audit["differences"], audit["loss_quantity"]) == (2, 4, "8")
    assert D(audit["loss_value"]) == 124
    if action == "send_back":
        assert len(audit["items"]) == 2 and audit["items_not_listed"] == 2


def test_the_file_says_which_cost_it_shows(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")

    def basis() -> set[str]:
        res = take.http.get(f"{take.url}/review.csv")
        return {row["cost_basis"] for row in csv.DictReader(io.StringIO(res.text.lstrip("\ufeff")))}

    take.start()
    take.enter(pan, "17")
    take.submit()
    assert basis() == {"today's cost"}
    take.do("cancel", {"reason": "Not wanted"})
    assert basis() == {"today's cost"}
    take.start()
    take.enter(pan, "17")
    take.post()
    assert basis() == {"booked cost"}


# ------------------------------------------------------------------ very large quantities


def test_a_huge_quantity_is_refused_when_it_is_saved(take: Take) -> None:
    """Else the submit fails only when stock is below zero, which tells that it is."""
    take.allow()
    pan = take.stocked("PAN", "1", "1")
    take.db.execute(text("UPDATE inventory_balances SET quantity_on_hand = -9000000000"))
    take.db.commit()
    take.start()
    for typed in ("100000001", "2000000000"):
        detail = take.enter(pan, typed, status=422)["detail"]
        assert "PAN" in detail and "100,000,000" in detail
    take.enter(pan, "60000000", "40000000")
    take.enter(pan, "1", mode="add", status=422)
    take.submit()
    assert D(take.review()["PAN"]["difference"]) == 9_100_000_000


# --------------------------------------------------------------- costs in the audit log


COST_DETAILS: list[tuple[str, dict[str, Any], list[str]]] = [
    ("stock_count", {"loss_value": "77.1", "gain_value": "77.2", "differences": 1}, []),
    ("stock_adjustment", {"total_cost_impact": "77.3", "estimated_cost_impact": "77.4"}, []),
    ("stock_transfer", {"lines": [{"item_sku": "PAN", "shortfall_value": "77.5"}]}, []),
    ("opening_import_batch", {"total_value": "77.6", "total": "77.7"}, []),
    ("purchase_return", {"total_amount": "77.8"}, []),
    ("vendor_bill", {"total": "77.9"}, []),
    ("vendor_payment", {"total_amount": "77.11"}, []),
    ("vendor_advance", {"amount": "77.12"}, []),
    ("journal_entry", {"total_debit": "77.13", "total_credit": "77.13"}, []),
    ("sales_invoice", {"total": "55.1"}, ["55.1"]),
    ("customer_payment", {"total_amount": "55.2"}, ["55.2"]),
    ("bank_transaction", {"amount": "55.3"}, ["55.3"]),
]


def test_the_audit_log_hides_costs(take: Take) -> None:
    for entity, details, _kept in COST_DETAILS:
        take.db.add(AuditLog(action=f"{entity}.x", entity_type=entity, entity_id="1",
                             details=details))
    take.db.commit()
    reader = take.user("cashier", take.ho)
    set_role_permissions(take.db, "cashier", add={"audit:read"})
    url = "/api/settings/audit-logs?limit=500"
    res = reader.get(url)
    assert res.status_code == 200, res.text
    shown = {log["entity_type"]: log["details"] for log in res.json()
             if log["action"].endswith(".x")}
    leaks = [e for e, details, _k in COST_DETAILS if "77." in json.dumps(shown[e])]
    assert leaks == []
    for entity, _details, kept in COST_DETAILS:
        assert all(k in json.dumps(shown[entity]) for k in kept), entity
    assert shown["stock_count"]["differences"] == 1
    assert shown["stock_transfer"]["lines"][0]["item_sku"] == "PAN"
    # Who may see costs sees everything, and nothing was changed in the log itself.
    full = {log["entity_type"]: log["details"] for log in take.http.get(url).json()
            if log["action"].endswith(".x")}
    assert full == {entity: details for entity, details, _k in COST_DETAILS}


# ----------------------------------------------------------------- S6, S7: request bodies


@pytest.mark.parametrize("year", ["0001", "1999", "2100", "9999"])
def test_impossible_years_on_paper(take: Take, year: str) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    when = f"{year}-01-01T00:00"
    items = [{"item_id": pan, "parts": [{"quantity": "1"}]}]
    for times in ((when, wall(ago())), (wall(ago()), when), (when, when),
                  (when + "+14:00", when + "-12:00")):
        take.do("entries", {"source": "paper", "started_at": times[0], "finished_at": times[1],
                            "items": items}, 422)


def test_the_account_of_a_count_cannot_be_chosen(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "19")
    take.submit()
    take.approve_count(422, extra={"offset_account_id": str(uuid.uuid4())})
    take.approve_count()
    assert take.journal(take.adjustment()["journal_entry_id"]) == [
        dr(SHRINKAGE, "10"), cr(INV, "10")]


# ----------------------------------------------------------- S8: who else could approve it


def _own_count(take: Take) -> str:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "19")
    take.submit()
    return pan


def _approval(take: Take) -> tuple[Any, Any]:
    [audit] = _audits(take, "approve")
    return audit["self_approved_sole_admin"], audit["approvers_in_other_branches"]


def test_a_manager_of_another_branch_does_not_block(take: Take) -> None:
    _person(take, "branch_manager", "far", take.b2)
    _own_count(take)
    take.approve_count()
    assert _approval(take) == (True, True)


def test_a_manager_of_this_branch_blocks(take: Take) -> None:
    near = _person(take, "branch_manager", "near", take.b2, take.ho)
    _own_count(take)
    # Also when he is not signed in, or must change his password first.
    take.db.execute(text("UPDATE users SET must_change_password = true WHERE username = 'near'"))
    take.db.commit()
    assert "yourself" in take.approve_count(403)["detail"]
    take.db.execute(text("UPDATE users SET must_change_password = false"))
    take.db.commit()
    take.approve_count(by=near, branch=take.ho)
    assert _approval(take) == (False, False)


def test_a_role_for_one_branch_counts_only_there(take: Take) -> None:
    """Assigned to both branches, but the role works in the default branch only."""
    take.db.execute(text("UPDATE roles SET data_scope = 'single' WHERE code = 'branch_manager'"))
    take.db.commit()
    _person(take, "branch_manager", "single", take.b2, take.ho)
    _own_count(take)
    take.approve_count()
    assert _approval(take) == (True, True)


@pytest.mark.parametrize("what", ["user", "role"])
def test_inactive_approvers_do_not_block(take: Take, what: str) -> None:
    _person(take, "branch_manager", "gone", take.ho)
    if what == "user":
        take.db.execute(text("UPDATE users SET is_active = false WHERE username = 'gone'"))
    else:
        take.db.execute(text("UPDATE roles SET is_active = false WHERE code = 'branch_manager'"))
    take.db.commit()
    _own_count(take)
    take.approve_count()
    assert _approval(take) == (True, False)


def test_a_second_owner_blocks(take: Take) -> None:
    _person(take, "owner_admin", "owner_two")
    _own_count(take)
    take.approve_count(403)


def test_a_sole_approver_still_needs_the_right_for_later_dates(milk: tuple[Take, str]) -> None:
    take, item = milk
    manager = _person(take, "branch_manager", "manager", take.ho)
    take.db.execute(text(
        "UPDATE users SET is_active = false WHERE id NOT IN "
        "(SELECT id FROM users WHERE username = 'manager')"))
    take.db.commit()
    take.start(by=manager)
    take.enter(item, _batch(take, item, "A", "3"), _batch(take, item, "C", "7"), by=manager)
    take.submit(by=manager)
    assert "MILK" in take.approve_count(403, by=manager)["detail"]


# --------------------------------------------------------------------------- accounting


@pytest.mark.parametrize("kind", ["purchase_receive", "opening_balance"])
def test_undone_receipt_between_counting_and_typing(take: Take, kind: str) -> None:
    """17 pieces are there; a wrong receipt made the books 20. Counted on paper, undone, typed."""
    pan = take.stocked("PAN", "17", "10")
    received = take.at(take.ho, "POST", "/api/inventory/receive", {
        "item_id": pan, "location_id": take.main, "quantity": "3", "unit_cost": "10",
        "movement_type": kind}, 201)
    take.start()
    take.shift(3)
    take.ok(f"/api/movements/{received['id']}/reverse", {"reason": "Never came"})
    take.paper(pan, "17", ago(hours=2), ago(hours=1))
    assert take.problems() == {"PAN": {"corrected_after_count"}}
    take.enter(pan, "17", mode="replace")
    take.post()
    assert take.at_location(pan)[0] == 17 and take.count["stock_adjustment_id"] is None


def test_movements_without_a_reference_in_a_posted_review(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "20")
    take.at(take.ho, "POST", "/api/inventory/receive", {
        "item_id": pan, "location_id": take.main, "quantity": "3", "unit_cost": "10"}, 201)
    take.post()
    row = take.review()["PAN"]
    assert (row["moved_after_count"], len(row["movements"])) == (1, 1)
    assert row["movements"][0]["reference_id"] is None


def test_every_document_after_the_entry(take: Take) -> None:
    """Counted 19 of 20. Whatever is booked later, exactly one piece is missing."""
    pan = take.item("PAN")
    po = take.order({"item_id": pan, "quantity_ordered": "25", "unit_cost": "10"})
    take.receive(po, {"quantity_received": "25"})
    returned, undone = take.sell(pan, "2"), take.sell(pan, "3")
    take.start()
    take.enter(pan, "19")
    transfer = take.transfer(pan, "4")
    take.sales_return(returned, quantity="1", condition="good_condition")
    take.purchase_return(pan, po=po, quantity="2", unit_cost="10")
    take.reverse(undone)
    take.take_in(transfer, "4")
    take.submit()
    row = take.review()["PAN"]
    assert (D(row["expected"]), D(row["moved_after"]), D(row["difference"])) == (20, -2, -1)
    assert row["moved_after_count"] == 4
    take.approve_count()
    assert take.at_location(pan) == (17, 10)
    take.check()


def test_a_purchase_settles_before_the_gain_is_booked(take: Take) -> None:
    """-2 in the books, 1 on the shelf. Ten arrive at another cost before the approval: 2 of them
    settle what was sold too early, and the 3 found pieces come in at the new cost."""
    take.allow()
    pan = take.stocked("PAN", "3", "450")
    take.sell(pan, "5")
    take.start()
    take.enter(pan, "1")
    take.submit()
    take.buy(pan, "10", "500")
    assert take.balance(DIFF) == 100 and take.at_location(pan) == (8, 500)
    take.approve_count()
    assert take.at_location(pan) == (11, 500) and take.balance(DIFF) == 100
    assert take.journal(take.adjustment()["journal_entry_id"]) == [
        dr(INV, "1500"), cr(SHRINKAGE, "1500")]
    take.check()


def test_the_journal_of_a_count_is_not_reversed_alone(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "17")
    take.post()
    entry = take.adjustment()["journal_entry_id"]
    before = take.snapshot()
    res = take.send(
        "POST", f"/api/accounting/journal-entries/{entry}/reverse", {"reason": "Not right"})
    assert res.status_code == 409 and "reverse that document" in res.json()["detail"], res.text
    assert take.snapshot() == before
    stored = take.db.get(JournalEntry, uuid.UUID(entry))
    assert stored is not None and stored.status == "posted"
