"""Reorder levels per branch: what is low, what to order, and who may change it."""

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.domain.branch_scope import BranchScope
from app.models.branch import Branch
from app.models.catalogue import InventoryItem
from app.models.settings import AuditLog
from app.models.stock_rules import ItemBranchSetting
from app.schemas.reorder import ReorderSettingRow
from app.services.reorder_service import save_branch_settings, suggest_quantity
from tests.conftest import login_client, make_user
from tests.test_concurrent_documents import Actor, overlap
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["shop"]  # fixture
D = Decimal
SETTINGS = "/api/inventory/reorder-settings"


class Branches(Shop):
    """``Shop`` with a second branch B2 (one warehouse) and calls for a given branch."""

    def __init__(self, shop: Shop) -> None:
        self.__dict__.update(shop.__dict__)
        self.ho = str(self.db.scalar(select(Branch.id).where(Branch.code == "HO")))
        self.b2 = self.ok("/api/branches", {"code": "B2", "name": "Branch 2"})["id"]
        self.b2_loc = self.at(
            self.b2, "POST", "/api/locations", {"code": "B2WH", "name": "B2 Warehouse"}, 201
        )["id"]

    def at(
        self, branch: str, method: str, url: str, body: Any = None, status: int = 200,
        by: TestClient | None = None,
    ) -> Any:
        res = (by or self.http).request(
            method, url, json=body, headers={"X-Branch-Id": branch}
        )
        assert res.status_code == status, f"{url}: {res.status_code} {res.text}"
        return res.json() if res.content else None

    def user(self, role: str, *branches: str) -> TestClient:
        user = make_user(self.db, username=f"user_{role}", role=role)
        if branches:
            self.at(
                self.ho, "PUT", f"/api/branches/users/{user.id}",
                {"branch_ids": list(branches), "default_branch_id": branches[0]},
            )
        http = TestClient(self.http.app)
        http.headers.update(login_client(http, f"user_{role}"))
        return http

    def stock_in(self, branch: str, location: str, item: str, quantity: str) -> None:
        self.at(
            branch, "POST", "/api/inventory/receive",
            {"item_id": item, "location_id": location, "quantity": quantity, "unit_cost": "10"},
            201,
        )

    def level(self, branch: str, item: str, level: str | None, **extra: Any) -> None:
        row = {"item_id": item, "reorder_level": level, **extra}
        self.at(branch, "PUT", SETTINGS, {"rows": [row]})

    def low(self, branch: str = "all") -> list[tuple[str, str, str]]:
        """(sku, branch, status) of the low list; the summary must agree with it."""
        page = self.at(branch, "GET", "/api/inventory/low-stock")
        rows = page["items"]
        summary = self.at(branch, "GET", "/api/inventory/low-stock/summary")
        assert summary["rows"] == page["total"] == len(rows)
        assert summary["items"] == len({r["item_id"] for r in rows})
        report = self.at(branch, "GET", "/api/reports/low-stock")
        listed = self.at(branch, "GET", "/api/items?stock_status=low_stock")["items"]
        assert {r["sku"] for r in report} == {r["sku"] for r in rows} == {
            i["sku"] for i in listed
        }
        assert [(r["sku"], r["branch"]) for r in report] == [
            (r["sku"], r["branch_code"]) for r in rows
        ]
        return sorted((r["sku"], r["branch_code"], r["status"]) for r in rows)

    def suggestions(self, branch: str = "all") -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = self.at(
            branch, "GET", "/api/purchase-orders/reorder-suggestions"
        )
        return out


@pytest.fixture()
def two(shop: Shop) -> Branches:
    return Branches(shop)


def test_branch_level_overrides_the_default(two: Branches) -> None:
    pan = two.item("PAN", min_stock_threshold="5")
    two.stock_in(two.ho, two.main, pan, "100")
    two.stock_in(two.b2, two.b2_loc, pan, "4")
    # The surplus of the head office does not hide the shortage in B2.
    assert two.low() == [("PAN", "B2", "low_stock")]
    assert two.low(two.ho) == []
    listed = two.at("all", "GET", "/api/items")["items"][0]
    assert listed["stock_status"] == "low_stock" and listed["low_branch_count"] == 1
    assert listed["effective_reorder_level"] is None
    detail = two.at(two.b2, "GET", f"/api/items/{pan}")
    assert detail["stock_status"] == "low_stock" and D(detail["effective_reorder_level"]) == 5

    two.level(two.b2, pan, "3")
    assert two.low() == []
    two.level(two.b2, pan, "4")
    assert two.low() == [("PAN", "B2", "low_stock")]
    two.level(two.b2, pan, "0")  # no alert in this branch
    assert two.low() == [] and two.suggestions() == []
    two.level(two.b2, pan, None)  # back to the default
    assert two.low() == [("PAN", "B2", "low_stock")]
    assert two.db.scalars(select(ItemBranchSetting)).all() == []
    in_stock = two.at(two.ho, "GET", "/api/items?stock_status=in_stock")["items"]
    assert [i["sku"] for i in in_stock] == ["PAN"]
    assert two.at("all", "GET", "/api/items?stock_status=in_stock")["items"] == []


def test_new_branch_does_not_report_the_whole_catalogue(two: Branches) -> None:
    for sku in ("A", "B", "C"):
        two.item(sku, min_stock_threshold="5")
    assert two.low(two.b2) == []
    # The head office answers for items nobody has stock of.
    assert [row[1] for row in two.low()] == ["HO", "HO", "HO"]
    rows = two.at(two.b2, "GET", SETTINGS)["items"]
    assert [(r["sku"], r["is_carried"], D(r["effective_level"])) for r in rows] == [
        ("A", False, 0), ("B", False, 0), ("C", False, 0)
    ]
    two.level(two.b2, rows[1]["item_id"], "2")
    assert two.low(two.b2) == [("B", "B2", "out_of_stock")]


def test_zero_stock_needs_a_level_to_be_low(two: Branches) -> None:
    two.item("NO-LEVEL")
    two.item("LEVEL", min_stock_threshold="1")
    two.item("SERVICE", item_type="service", min_stock_threshold="1", unit_of_measure="hr")
    assert two.low() == [("LEVEL", "HO", "out_of_stock")]
    empty = two.at("all", "GET", "/api/items?stock_status=out_of_stock")["items"]
    assert {i["sku"] for i in empty} == {"LEVEL", "NO-LEVEL"}


def test_what_is_coming_counts_and_drafts_do_not(two: Branches) -> None:
    pan = two.item("PAN", min_stock_threshold="10")
    two.stock_in(two.ho, two.main, pan, "50")
    two.stock_in(two.b2, two.b2_loc, pan, "3")
    ordered = {"item_id": pan, "quantity_ordered": "2", "unit_cost": "10"}
    po = {"vendor_id": two.vendor, "destination_location_id": two.b2_loc, "items": [ordered]}
    two.at(two.b2, "POST", "/api/purchase-orders", {**po, "submit_immediately": True}, 201)
    two.at(
        two.b2, "POST", "/api/purchase-orders",
        {**po, "submit_immediately": False, "items": [{**ordered, "quantity_ordered": "40"}]}, 201,
    )
    two.at(
        two.ho, "POST", "/api/transfers",
        {
            "source_location_id": two.main, "dest_location_id": two.b2_loc,
            "dispatch_immediately": True,
            "lines": [{"item_id": pan, "quantity": "1"}],
        },
        201,
    )
    (row,) = two.suggestions()
    assert row["branch_code"] == "B2"
    got = {k: D(row[k]) for k in ("available_loose", "on_order", "in_transit", "in_draft")}
    assert got == {"available_loose": 3, "on_order": 2, "in_transit": 1, "in_draft": 40}
    assert D(row["projected"]) == 6 and D(row["suggested_order_qty"]) == 14
    assert row["packs"] is None and D(row["estimated_cost"]) == 140

    two.ok(
        f"/api/items/{pan}/units",
        {"unit_code": "carton", "factor_to_base": "12", "is_purchase_default": True},
    )
    two.level(two.b2, pan, None, reorder_qty="20")
    (row,) = two.suggestions()
    assert (D(row["packs"]), row["unit_code"], D(row["suggested_order_qty"])) == (2, "carton", 24)
    # Another 5 are ordered: 11 are above the level, so nothing to suggest.
    two.at(
        two.b2, "POST", "/api/purchase-orders",
        {**po, "submit_immediately": True, "items": [{**ordered, "quantity_ordered": "5"}]}, 201,
    )
    assert two.suggestions() == []
    assert two.low() == [("PAN", "B2", "low_stock")]  # still low on the shelf


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        # projected, level, reorder qty, max, whole, pack -> quantity, packs, over max
        (("6", "10", None, None, True, None), ("14", None, False)),
        (("6", "10", "20", None, True, "12"), ("24", "2", False)),
        (("0", "50", "20", None, True, None), ("60", None, False)),  # 40 would stay below
        (("-30", "10", "20", None, True, None), ("60", None, False)),
        (("10", "10", "5", None, True, None), ("5", None, False)),
        (("6", "10", None, "30", True, None), ("24", None, False)),
        (("6", "10", None, "33", True, "12"), ("24", "2", False)),  # 36 pass the maximum
        (("6", "10", None, "15", True, "12"), ("12", "1", True)),  # less than one pack
        (("6", "10", "40", "30", True, None), ("40", None, True)),
        (("0", "1.25", None, None, True, None), ("3", None, False)),  # 2.5 rounds up
        (("0", "1.25", None, None, False, None), ("2.5", None, False)),
        (("6", "10", None, "8", True, None), ("14", None, False)),  # maximum below the level
    ],
)
def test_suggested_quantity(args: tuple[Any, ...], expected: tuple[Any, ...]) -> None:
    projected, level, qty, maximum, whole, pack = args

    def number(value: str | None) -> Decimal | None:
        return None if value is None else D(value)

    got = suggest_quantity(
        projected=D(projected), level=D(level), reorder_qty=number(qty),
        max_level=number(maximum), whole_units=whole, pack=number(pack),
    )
    assert got == (D(expected[0]), number(expected[1]), expected[2])


def test_who_may_change_levels(two: Branches) -> None:
    pan = two.item("PAN", min_stock_threshold="5")
    manager = two.user("branch_manager", two.b2)
    keeper = two.user("warehouse_keeper", two.b2)
    row = {"rows": [{"item_id": pan, "reorder_level": "7"}]}
    two.at(two.b2, "PUT", SETTINGS, row, by=manager)
    two.at(two.ho, "PUT", SETTINGS, row, 403, by=manager)
    two.at(two.b2, "PUT", SETTINGS, row, 403, by=keeper)
    two.at("all", "PUT", SETTINGS, row, 422)
    two.at("all", "GET", SETTINGS, None, 422)
    seen = two.at(two.b2, "GET", f"{SETTINGS}?item_id={pan}", by=manager)["items"]
    assert [r["branch_code"] for r in seen] == ["B2"]
    every = two.at("all", "GET", f"{SETTINGS}?item_id={pan}")["items"]
    assert [(r["branch_code"], D(r["effective_level"])) for r in every] == [("HO", 5), ("B2", 7)]

    # The company default needs access to all branches; other fields do not.
    patch = {"min_stock_threshold": "1"}
    refused = two.at(two.b2, "PATCH", f"/api/items/{pan}", patch, 403, by=manager)
    assert "all branches" in refused["detail"]
    same = {"name": "New name", "min_stock_threshold": "5"}
    two.at(two.b2, "PATCH", f"/api/items/{pan}", same, by=manager)
    two.at(two.ho, "PATCH", f"/api/items/{pan}", patch)
    two.db.expire_all()
    audits = two.db.scalars(
        select(AuditLog).where(AuditLog.action == "item.reorder_settings")
    ).all()
    assert [a.details["after"]["reorder_level"] for a in audits] == ["7"]
    change = two.db.scalars(
        select(AuditLog.details).where(AuditLog.action == "item.update")
        .order_by(AuditLog.created_at.desc())
    ).first()
    assert change is not None
    assert change["before"]["min_stock_threshold"] == "5"
    assert change["after"]["min_stock_threshold"] == "1"


def test_settings_are_checked_and_saved_together(two: Branches) -> None:
    pan, rice = two.item("PAN", min_stock_threshold="5"), two.item("RICE", unit_of_measure="kg")
    service = two.item("SRV", item_type="service", unit_of_measure="hr")

    def save(*rows: dict[str, Any], status: int) -> str:
        return str(two.at(two.b2, "PUT", SETTINGS, {"rows": list(rows)}, status))

    good = {"item_id": rice, "reorder_level": "2.5", "max_level": "10"}
    assert "whole" in save(good, {"item_id": pan, "reorder_level": "2.5"}, status=422)
    # Checked against the company default too.
    assert "(5)" in save(good, {"item_id": pan, "max_level": "5"}, status=422)
    save(good, {"item_id": service, "reorder_level": "1"}, status=422)
    save(good, good, status=422)
    save({"item_id": pan, "reorder_level": "-1"}, status=422)
    save({"item_id": pan, "reorder_qty": "0"}, status=422)
    save({"item_id": pan, "branch_id": two.ho}, status=422)
    save({"item_id": two.ho, "reorder_level": "1"}, status=404)
    two.db.rollback()
    assert two.db.scalars(select(ItemBranchSetting)).all() == []

    save(good, {"item_id": pan, "max_level": "6"}, status=200)
    # Fractional levels keep the item from becoming whole-only, and the unit is fixed.
    whole = two.at(two.ho, "PATCH", f"/api/items/{rice}", {"whole_units_only": True}, 409)
    assert "B2" in whole["detail"]
    unit = two.at(two.ho, "PATCH", f"/api/items/{rice}", {"unit_of_measure": "g"}, 409)
    assert "reorder" in unit["detail"]


def test_lists_run_a_fixed_number_of_queries(two: Branches, test_engine: Engine) -> None:
    from sqlalchemy import event

    def queries(call: Callable[[], Any]) -> int:
        seen: list[str] = []

        def note(_c: Any, _cur: Any, sql: str, *_: Any) -> None:
            seen.append(sql)

        event.listen(test_engine, "before_cursor_execute", note)
        try:
            two.db.expunge_all()
            call()
        finally:
            event.remove(test_engine, "before_cursor_execute", note)
        return len(seen)

    calls: list[Callable[[], Any]] = [
        two.suggestions,
        lambda: two.at("all", "GET", "/api/inventory/low-stock"),
        lambda: two.at(two.ho, "GET", SETTINGS),
        lambda: two.at("all", "GET", "/api/items"),
    ]
    two.item("I-0", min_stock_threshold="5")
    few = [queries(call) for call in calls]
    for n in range(1, 8):
        two.item(f"I-{n}", min_stock_threshold="5")
    assert [queries(call) for call in calls] == few


def test_two_people_save_the_same_levels(shop: Shop, test_engine: Engine) -> None:
    item = shop.item("RACE", min_stock_threshold="5")
    actor = Actor(shop)

    def save(level: str) -> Callable[[Session], Any]:
        rows = [ReorderSettingRow(item_id=item, reorder_level=D(level))]  # type: ignore[arg-type]
        return lambda db: save_branch_settings(db, rows, **actor.args)

    assert overlap(test_engine, save("7"), save("9")) == (1, 1)
    shop.db.rollback()
    assert shop.db.scalar(select(ItemBranchSetting.reorder_level)) == 9
    details = shop.db.scalars(
        select(AuditLog.details).where(AuditLog.action == "item.reorder_settings")
        .order_by(AuditLog.created_at)
    ).all()
    assert [(d["before"]["reorder_level"], d["after"]["reorder_level"]) for d in details] == [
        (None, "7"), ("7", "9")
    ]


def test_level_waits_for_an_item_that_changes(shop: Shop, test_engine: Engine) -> None:
    """The item is read again after its lock: it just became whole-only."""
    item = shop.item("KG", unit_of_measure="kg")
    actor = Actor(shop)

    def make_whole(db: Session) -> None:
        from app.schemas.catalogue import ItemUpdateRequest
        from app.services.catalogue_service import update_item

        update_item(
            db, uuid_of(item), ItemUpdateRequest(whole_units_only=True), actor_id=actor.id
        )

    row = ReorderSettingRow(item_id=uuid_of(item), reorder_level=D("1.5"))

    def save(db: Session) -> int:
        db.get(InventoryItem, uuid_of(item))
        scope: BranchScope = actor.args["scope"]
        return save_branch_settings(db, [row], actor_id=actor.id, scope=scope)

    _first, second = overlap(test_engine, make_whole, save)
    assert "whole" in second.message
    shop.db.rollback()
    assert shop.db.scalar(text("SELECT count(*) FROM item_branch_settings")) == 0


def uuid_of(value: str) -> Any:
    import uuid

    return uuid.UUID(value)
