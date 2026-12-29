"""Who may do what in a stock take, and what a counter must not see."""

import json
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.models.settings import AuditLog
from tests.conftest import login_client, make_user, set_role_permissions
from tests.stock_take import COUNTS, Take
from tests.test_batches import lot
from tests.test_document_posting_characterization import shop

__all__ = ["shop"]  # fixture

# Everything that would tell a counter what the system expects.
SECRET_KEYS = {
    "on_hand", "expected", "expected_qty", "difference", "difference_qty", "system_qty",
    "system_qty_snapshot", "quantity_on_hand", "moved_after", "unit_cost", "cost_value",
    "in_transit", "quantity_reserved", "available",
}


@pytest.fixture()
def take(shop: Any) -> Take:
    return Take(shop)


def _login(take: Take, username: str) -> TestClient:
    http = TestClient(take.http.app)
    http.headers.update(login_client(http, username))
    return http


def _another(take: Take, role: str, username: str, *branches: str) -> TestClient:
    user = make_user(take.db, username=username, role=role)
    if branches:
        take.at(take.ho, "PUT", f"/api/branches/users/{user.id}",
                {"branch_ids": list(branches), "default_branch_id": branches[0]})
    return _login(take, username)


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def test_a_blind_count_never_shows_the_system_quantity(take: Take) -> None:
    """7391 pans and 4183 bottles are in the books. Nothing a counter can call says so, not even
    when he does something wrong."""
    pan = take.stocked("PAN", "7391", "10")
    milk = take.tracked("MILK")
    take.buy_lots(milk, lot("A", "4183", 30), lot("B", "5267", 60), cost="10")
    counter = take.user("warehouse_keeper", take.ho)
    take.start(by=counter)
    batch_a = {"batch": {"batch_id": take.batch_id(milk, "A")}}

    seen: list[Any] = [
        take.count,
        take.get(by=counter), take.get("/lines", by=counter), take.get("/sheet", by=counter),
        take.get(f"/items/{pan}", by=counter), take.get(f"/items/{milk}", by=counter),
        take.do("scan", {"code": "PAN"}, by=counter),
        take.do("scan", {"code": "MILK"}, by=counter),
        take.call("GET", COUNTS, by=counter),
        take.enter(pan, "5", by=counter),
        take.enter(pan, "6", status=409, by=counter),
        take.enter(pan, "0.5", mode="replace", status=422, by=counter),
        take.enter(pan, "99999999999999999", mode="replace", status=422, by=counter),
        take.enter(milk, "7", status=422, by=counter),
        take.enter(milk, {"quantity": "1", **batch_a}, by=counter),
        take.submit(409, by=counter),
        take.get("/problems", by=counter),
    ]
    take.sell(pan, "6000")  # 5 counted, 6000 sold after it
    seen += [take.submit(409, by=counter), take.get("/problems", by=counter)]
    assert "sold_more" in {p["code"] for p in seen[-1]}
    take.enter(pan, "1391", mode="replace", by=counter)
    batch_b = {"batch": {"batch_id": take.batch_id(milk, "B")}}
    seen.append(take.enter(milk, {"quantity": "5", **batch_b}, mode="add", by=counter))
    seen.append(take.submit(by=counter))
    refused = [
        take.get("/review", 403, by=counter),
        take.call("GET", f"{take.url}/review.csv", None, 403, by=counter),
        take.approve_count(403, by=counter),
        take.do("leave-out", {"item_ids": [pan], "reason": "Because"}, 403, by=counter),
    ]
    for answer in seen + refused:
        assert not _keys(answer) & SECRET_KEYS, answer
        plain = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}|\d{4}-\d\d-\d\dT[\d:.]+(Z|\+00:00)", "",
                       json.dumps(answer))
        for number in ("7391", "4183", "5267", "9450", "6000", "4182", "7386"):
            assert number not in plain, (number, answer)


def test_an_open_count_shows_the_quantity(take: Take) -> None:
    pan = take.stocked("PAN", "7", "10")
    counter = take.user("warehouse_keeper", take.ho)
    take.start(is_blind=False)
    assert Decimal(take.get(f"/items/{pan}", by=counter)["on_hand"]) == 7
    assert Decimal(take.get("/lines", by=counter)["items"][0]["on_hand"]) == 7
    assert Decimal(take.do("scan", {"code": "PAN"}, by=counter)["item"]["on_hand"]) == 7
    assert "7" not in json.dumps(take.get("/sheet", by=counter)["rows"])


def test_permissions(take: Take) -> None:
    pan = take.stocked("PAN", "7", "10")
    set_role_permissions(take.db, "warehouse_keeper", remove={"stock:count"})
    nobody = take.user("warehouse_keeper", take.ho)
    take.start()
    row = {"source": "live", "items": [
        {"item_id": pan, "age_seconds": 0, "parts": [{"quantity": "1"}]}]}
    entry = uuid.uuid4()
    items = {"item_ids": [pan], "reason": "Because"}
    for method, url, body in (
        ("GET", COUNTS, None), ("POST", COUNTS, {"location_id": take.main}),
        *(("GET", take.url + p, None) for p in (
            "", "/lines", f"/items/{pan}", "/sheet", "/problems", "/review", "/review.csv")),
        *(("POST", f"{take.url}/{p}", b) for p, b in (
            ("scan", {"code": "PAN"}), ("entries", row), (f"entries/{entry}/void", items),
            ("submit", None), ("send-back", items), ("leave-out", items),
            ("approve", {"revision": 0}), ("cancel", {"reason": "Because"}))),
    ):
        take.call(method, url, body, 403, by=nobody)
        res = TestClient(take.http.app).request(method, url, json=body)
        assert res.status_code in (401, 403), (url, res.status_code)


def test_a_role_that_may_only_count(take: Take) -> None:
    pan = take.stocked("PAN", "7", "10")
    from app.models.role import RolePermission

    keep = {"stock:count", "branches:read"}
    held = set(take.db.scalars(
        select(RolePermission.permission).join(RolePermission.role)
        .where(text("roles.code = 'cashier'"))))
    set_role_permissions(take.db, "cashier", add=keep, remove=held - keep)
    counter = take.user("cashier", take.ho)
    take.start(by=counter)
    take.enter(pan, "6", by=counter)
    take.get("/sheet", by=counter)
    take.submit(by=counter)
    take.get("/review", 403, by=counter)


def test_other_branches_do_not_exist(take: Take) -> None:
    pan = take.stocked("PAN", "7", "10")
    stranger = take.user("branch_manager", take.b2)
    take.start()
    take.enter(pan, "6")
    take.submit()
    entry = take.get(f"/items/{pan}")["entries"][0]["id"]
    items = {"item_ids": [pan], "reason": "Because"}
    for url in ("", "/lines", f"/items/{pan}", "/sheet", "/problems", "/review", "/review.csv"):
        take.get(url, 404, by=stranger)
    for action, body in (
        ("scan", {"code": "PAN"}), (f"entries/{entry}/void", {"reason": "Because"}),
        ("submit", None), ("send-back", items), ("leave-out", items), ("approve", {"revision": 1}),
        ("cancel", {"reason": "Because"}),
        ("entries", {"source": "live", "items": [
            {"item_id": pan, "age_seconds": 0, "parts": [{"quantity": "1"}]}]}),
    ):
        take.do(action, body, 404, by=stranger)
    assert take.call("GET", COUNTS, by=stranger)["total"] == 0
    take.start(404, by=stranger)
    # An entry of another count is unknown in this one.
    other = take.call("POST", COUNTS, {"location_id": take.b2_loc}, 201, by=stranger)
    take.call("POST", f"{COUNTS}/{other['id']}/entries/{entry}/void",
              {"reason": "Because"}, 404, by=stranger)
    assert take.call("GET", COUNTS, branch="all")["total"] == 2
    # The manager of the other branch cannot reach this count, so he does not stand in the way.
    assert take.approve_count()["status"] == "posted"


def test_who_worked_on_a_count_does_not_approve_it(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    first = _another(take, "branch_manager", "manager_one", take.ho)
    second = _another(take, "branch_manager", "manager_two", take.ho)
    keeper = take.user("warehouse_keeper", take.ho)

    take.start(by=first)
    take.enter(pan, "18", by=keeper)
    submitted = take.submit(by=first)
    assert submitted["worked_on"] is True
    assert "yourself" in take.approve_count(403, by=first)["detail"]  # submitted it
    assert take.get(by=second)["worked_on"] is False
    # Starting it is not working on it, entering one item is.
    take.do("send-back", {"item_ids": [pan], "reason": "Check"}, by=second)
    take.enter(pan, "17", by=second)
    take.submit(by=keeper)
    assert "yourself" in take.approve_count(403, by=second)["detail"]
    done = take.approve_count(by=first)
    assert done["approved_by_username"] == "manager_one"
    assert take.at_location(pan)[0] == 17
    take.check()


def test_the_only_approver_is_flagged(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "19")
    take.post()
    details = take.db.scalar(
        select(AuditLog.details).where(AuditLog.action == "stock_count.approve"))
    assert details is not None and details["self_approved_sole_admin"] is True


def test_costs_only_for_those_who_may_see_them(take: Take) -> None:
    pan = take.stocked("PAN", "20", "41.37")
    pot = take.stocked("POT", "20", "41.37")
    set_role_permissions(take.db, "branch_manager", remove={"costs:read"})
    manager = take.user("branch_manager", take.ho)
    take.start()
    take.enter(pan, "18")
    take.submit()
    review = take.get("/review", by=manager)
    assert {review["totals"][k] for k in
            ("loss_value", "gain_value", "net_value", "uncounted_value")} == {None}
    assert {(i["unit_cost"], i["cost_value"]) for i in review["items"]} == {(None, None)}
    head, *rows = manager.get(f"{take.url}/review.csv").text.splitlines()
    assert "41.37" not in "".join(rows) and "82.74" not in "".join(rows)
    assert "82.74" in take.http.get(f"{take.url}/review.csv").text
    # A manager who sees no costs can still approve; the answer has none either.
    assert "82.74" not in json.dumps(take.approve_count(by=manager))
    _ = pot, head


def test_cancel(take: Take) -> None:
    pan = take.stocked("PAN", "20", "10")
    keeper = take.user("warehouse_keeper", take.ho)
    take.start()
    take.enter(pan, "18", by=keeper)
    take.do("cancel", {"reason": "Not mine"}, 403, by=keeper)
    take.submit(by=keeper)
    out = take.do("cancel", {"reason": "Wrong day"})
    assert out["status"] == "cancelled"
    take.do("cancel", {"reason": "Wrong day"}, 409)
    take.enter(pan, "18", status=409)
    assert take.at_location(pan)[0] == 20
    # A counter may cancel what he started himself.
    take.start(by=keeper)
    take.do("cancel", {"reason": "By mistake"}, by=keeper)
