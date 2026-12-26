"""Price list (phase 34): resolution, bulk edit, CSV, minimum price guard, permissions."""

import uuid
from argparse import Namespace
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.permissions import SYSTEM_ROLE_PERMISSIONS
from app.domain.pricing import (
    CORPORATE_TIER_ID,
    DEALER_TIER_ID,
    PRICE_START,
    RETAIL_TIER_ID,
    WHOLESALE_TIER_ID,
    business_today,
)
from app.models.branch import Branch
from app.models.catalogue import InventoryItem
from app.models.price import ItemPrice
from app.models.sales import SalesInvoice
from app.models.settings import AuditLog
from app.services.price_list_service import list_prices
from app.services.pricing_service import Pack, PriceBook
from tests.conftest import TEST_DATABASE_URL, make_user, set_role_permissions
from tests.test_document_posting_characterization import Shop, shop
from tests.test_erp_phase3_sales_ar_quotations import _make_role_client

__all__ = ["shop"]  # fixture

TODAY = business_today()
RETAIL, WHOLESALE = str(RETAIL_TIER_ID), str(WHOLESALE_TIER_ID)
DEALER = str(DEALER_TIER_ID)
REASON = "Cracked box, agreed with owner"


class Prices(Shop):
    """``Shop`` with an item sold per piece and per carton of 12, a second branch, and users."""

    def __init__(self, shop: Shop) -> None:
        # ``shop`` made the admin and the parties already.
        self.__dict__.update(shop.__dict__)
        self.ho = str(self.db.scalar(select(Branch.id).where(Branch.code == "HO")))
        self.b2 = self.ok("/api/branches", {"code": "B2", "name": "Branch 2"})["id"]
        self.pan = self.item("PAN", selling_price="100")
        self.carton = self.ok(
            f"/api/items/{self.pan}/units", {"unit_code": "carton", "factor_to_base": "12"}
        )["id"]

    def user(self, role: str, *branches: str) -> Any:
        name = f"user_{role}"
        user = make_user(self.db, username=name, role=role)
        if branches:
            res = self.http.put(
                f"/api/branches/users/{user.id}",
                json={"branch_ids": list(branches), "default_branch_id": branches[0]},
            )
            assert res.status_code == 200, res.text
        return _make_role_client(name)

    def row(self, price: str | None, minimum: str | None = None, **extra: Any) -> dict[str, Any]:
        """A bulk row; the expected values default to what is stored."""
        body: dict[str, Any] = {
            "item_id": self.pan, "tier_id": RETAIL, "price": price, "min_price": minimum, **extra
        }
        if "expected_price" not in body:
            seen = self.stored(
                body["item_id"], body["tier_id"], body.get("branch_id"), body.get("unit_code"),
                date.fromisoformat(body.get("effective_from") or TODAY.isoformat()),
            )
            body["expected_price"], body["expected_min_price"] = seen
        return body

    def stored(
        self, item: str, tier: str, branch: str | None, unit: str | None, day: date
    ) -> tuple[str | None, str | None]:
        self.db.rollback()
        unit_id = None
        if unit is not None:
            unit_id = self.db.scalar(
                text("SELECT id FROM item_units WHERE item_id = :i AND unit_code = :u"),
                {"i": item, "u": unit},
            )
        found = self.db.execute(
            select(ItemPrice.price, ItemPrice.min_price)
            .where(
                ItemPrice.item_id == uuid.UUID(item),
                ItemPrice.tier_id == uuid.UUID(tier),
                ItemPrice.branch_id.is_not_distinct_from(uuid.UUID(branch) if branch else None),
                ItemPrice.item_unit_id.is_not_distinct_from(unit_id),
                ItemPrice.effective_from <= day,
            )
            .order_by(ItemPrice.effective_from.desc())
            .limit(1)
        ).one_or_none()
        if found is None:
            return None, None
        return tuple(None if v is None else str(v) for v in found)  # type: ignore[return-value]

    def save(self, *rows: dict[str, Any], by: Any = None, status: int = 200) -> Any:
        res = (by or self.http).put("/api/prices/bulk", json={"rows": list(rows)})
        assert res.status_code == status, f"{res.status_code} {res.text}"
        return res.json()

    def set(self, price: str | None, minimum: str | None = None, **extra: Any) -> Any:
        return self.save(self.row(price, minimum, **extra))

    def resolve(
        self,
        *,
        unit: str = "pcs",
        tier: uuid.UUID = RETAIL_TIER_ID,
        branch: str | None = None,
        day: date = TODAY,
    ) -> Decimal | None:
        self.db.rollback()
        item = uuid.UUID(self.pan)
        book = PriceBook.load(self.db, [item])
        found = book.resolve(
            item,
            Pack("carton", Decimal("12")) if unit == "carton" else None,
            tier_id=tier,
            branch_id=uuid.UUID(branch) if branch else None,
            on_date=day,
        )
        return found.price if found is not None else None

    def sell(self, by: Any = None, *, status: int = 201, **body: Any) -> Any:
        payload = {
            "customer_id": self.customer, "post_immediately": False, "lines": [{**LINE}], **body
        }
        payload["lines"] = [{"item_id": self.pan, **ln} for ln in payload["lines"]]
        res = (by or self.http).post("/api/sales/invoices", json=payload)
        assert res.status_code == status, f"{res.status_code} {res.text}"
        return res.json()


LINE = {"quantity": "1", "unit_price": "89.99"}
OVERRIDE = {"allow_min_price_override": True, "min_price_override_reason": REASON}


@pytest.fixture()
def prices(shop: Shop) -> Prices:
    return Prices(shop)


# ------------------------------------------------------------------------ resolution


def test_every_resolution_step(prices: Prices) -> None:
    p = prices
    b2 = p.b2
    # Only a head-office retail piece price: everything falls back to it.
    assert p.resolve(branch=b2) == 100
    assert p.resolve(unit="carton", branch=b2) == 1200  # calculated
    assert p.resolve(tier=WHOLESALE_TIER_ID, branch=b2) == 100
    # A branch piece price also prices the carton, before the head-office piece price.
    p.set("110", branch_id=b2)
    assert (p.resolve(branch=b2), p.resolve(branch=p.ho), p.resolve()) == (110, 100, 100)
    assert p.resolve(unit="carton", branch=b2) == 1320
    # The exact unit at head office beats a branch piece price x 12.
    p.set("1150", unit_code="carton")
    assert p.resolve(unit="carton", branch=b2) == 1150
    p.set("1250", unit_code="carton", branch_id=b2)
    assert p.resolve(unit="carton", branch=b2) == 1250
    assert p.resolve(unit="carton", branch=p.ho) == 1150
    # The customer's tier first, in any unit, then retail.
    p.set("80", tier_id=WHOLESALE)
    assert p.resolve(tier=WHOLESALE_TIER_ID, branch=b2) == 80
    assert p.resolve(unit="carton", tier=WHOLESALE_TIER_ID, branch=b2) == 960
    assert p.resolve(unit="carton", tier=DEALER_TIER_ID, branch=b2) == 1250
    assert p.resolve(tier=CORPORATE_TIER_ID, branch=b2) == 110


@pytest.mark.parametrize("lock", ["item", "branch"])
def test_locked_branch_prices_are_ignored_and_refused(prices: Prices, lock: str) -> None:
    p = prices
    p.set("110", branch_id=p.b2)
    if lock == "item":
        p.ok(f"/api/prices/items/{p.pan}/lock", {"price_locked": True}, method="PUT")
    else:
        p.ok(f"/api/branches/{p.b2}", {"price_lock": True}, method="PATCH")
    assert p.resolve(branch=p.b2) == 100
    refused = p.save(p.row("115", branch_id=p.b2), status=409)
    assert "Head office locked" in refused["detail"]
    # Head office can still change its own price, and the old branch price comes back later.
    p.set("105")
    assert p.resolve(branch=p.b2) == 105
    if lock == "item":
        p.ok(f"/api/prices/items/{p.pan}/lock", {"price_locked": False}, method="PUT")
        actions = p.db.scalars(
            select(AuditLog.action).where(AuditLog.action.in_(["price.lock", "price.unlock"]))
        ).all()
        assert sorted(actions) == ["price.lock", "price.unlock"]
    else:
        p.ok(f"/api/branches/{p.b2}", {"price_lock": False}, method="PATCH")
    assert p.resolve(branch=p.b2) == 110


def test_dated_and_ended_prices(prices: Prices) -> None:
    p = prices
    tomorrow, yesterday = TODAY + timedelta(days=1), TODAY - timedelta(days=1)
    p.set("120")
    p.set("130", effective_from=tomorrow.isoformat())
    days = (yesterday, TODAY, tomorrow, tomorrow + timedelta(days=400))
    assert [p.resolve(day=d) for d in days] == [100, 120, 130, 130]
    assert p.resolve(day=PRICE_START - timedelta(days=1)) is None
    # Past start dates are refused: they would rewrite history.
    refused = p.save(p.row("90", effective_from=yesterday.isoformat()), status=422)
    assert "in the past" in refused["detail"]
    # An ended branch price goes back to head office from that day on.
    p.set("140", branch_id=p.b2)
    p.set(None, branch_id=p.b2, effective_from=tomorrow.isoformat())
    assert (p.resolve(branch=p.b2), p.resolve(branch=p.b2, day=tomorrow)) == (140, 130)
    # The catalogue shows today's price.
    assert Decimal(p.ok(f"/api/items/{p.pan}", method="GET")["selling_price"]) == 120


def test_a_key_has_one_price_per_day_also_with_empty_columns(prices: Prices) -> None:
    p = prices
    p.set("120")
    p.set("125")  # same day: changed, not added
    rows = p.db.scalars(
        select(ItemPrice.price).where(ItemPrice.effective_from == TODAY)
    ).all()
    assert rows == [125]
    copy = ItemPrice(
        item_id=uuid.UUID(p.pan), tier_id=RETAIL_TIER_ID, price=Decimal("1"), effective_from=TODAY
    )
    p.db.add(copy)
    with pytest.raises(IntegrityError, match="uq_item_prices_key"):
        p.db.flush()
    p.db.rollback()
    # A pack of another item cannot be priced for this one.
    other = p.item("POT")
    p.db.add(
        ItemPrice(
            item_id=uuid.UUID(other), item_unit_id=uuid.UUID(p.carton), tier_id=RETAIL_TIER_ID,
            unit_factor=Decimal("12"), price=Decimal("1"), effective_from=TODAY,
        )
    )
    with pytest.raises(IntegrityError, match="fk_item_prices_unit_of_item"):
        p.db.flush()
    p.db.rollback()


def test_selling_price_cannot_be_assigned_and_works_in_queries(prices: Prices) -> None:
    with pytest.raises(AttributeError):
        InventoryItem(sku="X", name="X", selling_price=Decimal("5"))
    item = prices.db.get(InventoryItem, uuid.UUID(prices.pan))
    assert item is not None and item.selling_price == 100
    with pytest.raises(AttributeError):
        item.selling_price = Decimal("5")  # type: ignore[misc]
    found = prices.db.scalars(
        select(InventoryItem.sku).where(InventoryItem.selling_price == 100)
    ).all()
    assert found == ["PAN"]


# --------------------------------------------------------------------------- editing


def test_bulk_save_rules(prices: Prices) -> None:
    p = prices
    pot = p.item("POT")

    def refused(status: int, *rows: dict[str, Any]) -> str:
        return str(p.save(*rows, status=status)["detail"])

    assert "above 0" in refused(422, p.row("0"))
    assert "below its minimum" in refused(422, p.row("50", "60"))
    assert "needs a price" in refused(422, p.row(None, "60"))
    assert "twice" in refused(422, p.row("50"), p.row("60"))
    assert "no unit 'dozen'" in refused(422, p.row("50", unit_code="dozen"))
    assert "not found" in refused(404, p.row("50", tier_id=str(uuid.uuid4())))
    unknown = {"expected_price": None, "expected_min_price": None}
    assert "not found" in refused(404, p.row("50", item_id=str(uuid.uuid4()), **unknown))
    assert "not found" in refused(404, p.row("50", branch_id=str(uuid.uuid4()), **unknown))
    # Somebody changed it since the list was loaded: nothing of the request is saved.
    stale = p.row("90", expected_price="99", expected_min_price=None)
    fine = p.row("50", item_id=pot)
    assert "Somebody else" in refused(409, fine, stale)
    assert p.stored(pot, RETAIL, None, None, TODAY) == (None, None)
    # Expected values are required, unknown fields refused.
    missing = {k: v for k, v in p.row("50").items() if k != "expected_price"}
    p.save(missing, status=422)
    p.save({**p.row("50"), "currency": "USD"}, status=422)
    p.save(*[p.row("50")] * 501, status=422)
    # The base unit may be named; the same value again changes nothing.
    out = p.save(p.row("50", item_id=pot, unit_code="PCS"), p.row("100"))
    assert (out["changed"], out["unchanged"]) == (1, 1)
    audits = p.db.scalars(select(AuditLog).where(AuditLog.action == "price.set")).all()
    assert [a.details["sku"] for a in audits] == ["POT"]
    assert audits[0].details["before"] is None and audits[0].details["after"]["price"] == "50.0000"


def test_bulk_save_is_idempotent(prices: Prices) -> None:
    body = {"rows": [prices.row("120")]}
    key = {"Idempotency-Key": "price-1"}
    first = prices.http.put("/api/prices/bulk", json=body, headers=key)
    again = prices.http.put("/api/prices/bulk", json=body, headers=key)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    other = prices.http.put(
        "/api/prices/bulk", json={"rows": [prices.row("121")]}, headers=key
    )
    assert other.status_code == 409


def test_branch_prices_respect_the_central_minimum(prices: Prices) -> None:
    p = prices
    p.set("100", "90")
    low = p.save(p.row("89", branch_id=p.b2), status=422)["detail"]
    assert "head-office minimum (90.00)" in low
    # Also for a carton: the minimum is 12 x 90.
    p.save(p.row("1079", unit_code="carton", branch_id=p.b2), status=422)
    p.set("1080", unit_code="carton", branch_id=p.b2)
    p.set("95", "92", branch_id=p.b2)
    # A higher central minimum is saved, and names the branch prices below it.
    out = p.set("100", "97")
    assert [(c["branch_code"], c["unit_code"], Decimal(c["central_min_price"])) for c in
            out["conflicts"]] == [("B2", "carton", 1164), ("B2", "pcs", 97)]
    # And the ones that only start later.
    p.set(None, unit_code="carton", branch_id=p.b2)
    p.set("99", branch_id=p.b2)
    p.set("98", branch_id=p.b2, effective_from=(TODAY + timedelta(days=9)).isoformat())
    out = p.set("100", "98.5")
    assert [Decimal(c["price"]) for c in out["conflicts"]] == [98]
    # Central and branch rows in one request: the branch is checked against the new minimum.
    p.save(p.row("100", "80"), p.row("85", branch_id=p.b2))


def test_who_may_change_which_prices(prices: Prices) -> None:
    p = prices
    p.set("100", "90")
    manager = p.user("branch_manager", p.b2)
    p.save(p.row("105", branch_id=p.b2), by=manager)
    central = p.save(p.row("105", "90"), by=manager, status=403)["detail"]
    assert "head-office prices" in central
    p.save(p.row("105", branch_id=p.ho), by=manager, status=404)
    # One forbidden row refuses the whole request.
    p.save(p.row("106", branch_id=p.b2), p.row("99", "90"), by=manager, status=403)
    assert p.resolve(branch=p.b2) == 105
    for url, body, method in (
        (f"/api/prices/items/{p.pan}/lock", {"price_locked": True}, "PUT"),
        ("/api/price-tiers", {"code": "vip", "name": "VIP"}, "POST"),
        (f"/api/price-tiers/{WHOLESALE}", {"name": "Trade"}, "PATCH"),
    ):
        assert manager.request(method, url, json=body).status_code == 403
    # The item form: the same price is fine, another one needs prices:manage.
    form = {"name": "Frying pan", "selling_price": "100.00"}
    assert manager.patch(f"/api/items/{p.pan}", json=form).status_code == 200
    changed = manager.patch(f"/api/items/{p.pan}", json={**form, "selling_price": "99"})
    assert changed.status_code == 403
    # Reading: another branch does not exist for the manager, in lists, history and exports.
    p.set("107", branch_id=p.ho)
    assert manager.get(f"/api/prices?branch_id={p.ho}").status_code == 404
    assert manager.get(f"/api/prices/export?branch_id={p.ho}").status_code == 404
    history = manager.get(f"/api/prices/history?item_id={p.pan}").json()
    assert {h["branch_code"] for h in history} == {None, "B2"}
    cashier = p.user("cashier", p.b2)
    assert cashier.put("/api/prices/bulk", json={"rows": []}).status_code == 403


def test_price_permissions_need_costs_read(prices: Prices) -> None:
    for role, codes in SYSTEM_ROLE_PERMISSIONS.items():
        assert not codes & {"prices:write", "prices:manage"} or "costs:read" in codes, role
    assert "prices:manage" not in SYSTEM_ROLE_PERMISSIONS["branch_manager"]
    res = prices.http.post(
        "/api/roles",
        json={
            "code": "pricer", "name": "Pricer", "data_scope": "single",
            "permissions": ["items:read", "prices:write"],
        },
    )
    assert res.status_code == 422 and "costs:read" in res.text


def test_minimum_prices_are_hidden_everywhere_without_costs_read(prices: Prices) -> None:
    p = prices
    p.set("100", "91.37")
    p.set("105", "93.37", branch_id=p.b2)
    inv = p.sell(**OVERRIDE, lines=[{"quantity": "1", "unit_price": "50"}])
    cashier = p.user("cashier", p.ho, p.b2)
    set_role_permissions(p.db, "cashier", add={"audit:read"})
    for url in (
        "/api/prices", f"/api/prices?branch_id={p.b2}", "/api/prices/export",
        f"/api/prices/history?item_id={p.pan}", "/api/sales/invoices",
        f"/api/sales/invoices/{inv['id']}", "/api/settings/audit-logs",
        f"/api/items/{p.pan}",
    ):
        res = cashier.get(url)
        assert res.status_code == 200, f"{url} {res.text}"
        assert "91.37" not in res.text and "93.37" not in res.text, url
        assert REASON not in res.text, url
    res = cashier.post("/api/prices/resolve", json={"item_ids": [p.pan]})
    assert res.status_code == 200 and res.json()[0]["min_price"] is None
    assert Decimal(res.json()[0]["price"]) == 100
    at_b2 = {"X-Branch-Id": p.b2}
    res = cashier.post("/api/prices/resolve", json={"item_ids": [p.pan]}, headers=at_b2)
    assert Decimal(res.json()[0]["price"]) == 105
    own = p.http.post("/api/prices/resolve", json={"item_ids": [p.pan]}).json()
    assert Decimal(own[0]["min_price"]) == Decimal("91.37")


# --------------------------------------------------------------------- list, tiers, items


def test_price_grid(prices: Prices) -> None:
    p = prices
    soon = (TODAY + timedelta(days=3)).isoformat()
    p.set("110", branch_id=p.b2)
    p.set("115", branch_id=p.b2, effective_from=soon)
    (row,) = p.ok(f"/api/prices?branch_id={p.b2}&search=pan", method="GET")["items"]
    piece, carton = row["units"]
    assert (piece["unit_code"], carton["unit_code"]) == ("pcs", "carton")
    assert Decimal(piece["own_price"]) == Decimal(piece["price"]) == 110
    assert (piece["source"], piece["calculated"]) == ("branch", False)
    assert Decimal(piece["central_price"]) == 100
    assert (Decimal(piece["next_price"]), piece["next_from"]) == (115, soon)
    assert carton["own_price"] is None and carton["calculated"] is True
    assert Decimal(carton["price"]) == 1320 and carton["source"] == "branch"
    (later,) = p.ok(f"/api/prices?branch_id={p.b2}&on_date={soon}", method="GET")["items"]
    assert Decimal(later["units"][0]["price"]) == 115
    (dealer,) = p.ok(f"/api/prices?tier_id={DEALER}", method="GET")["items"]
    assert dealer["units"][0]["own_price"] is None
    assert dealer["units"][0]["source_tier_id"] == RETAIL
    assert p.ok("/api/prices?search=%25", method="GET")["total"] == 0
    assert p.send("GET", f"/api/prices?tier_id={uuid.uuid4()}").status_code == 404


def test_the_grid_needs_the_same_queries_for_200_items(
    prices: Prices, test_engine: Engine
) -> None:
    p = prices
    p.db.execute(
        text(
            "INSERT INTO inventory_items (id, sku, name, item_type, unit_of_measure, attributes, "
            "is_serialized, min_stock_threshold) "
            "SELECT gen_random_uuid(), 'BULK-' || n, 'Bulk ' || n, 'goods', 'pcs', "
            "'{}', false, 0 FROM generate_series(1, 199) n"
        )
    )
    p.db.execute(
        text(
            "INSERT INTO item_prices (id, item_id, tier_id, price, effective_from) "
            f"SELECT gen_random_uuid(), id, '{RETAIL}', 10, '2000-01-01' FROM inventory_items "
            "WHERE sku LIKE 'BULK-%'"
        )
    )
    p.db.commit()
    count = 0

    def counting(*_args: Any) -> None:
        nonlocal count
        count += 1

    from app.domain.branch_scope import BranchScope

    scope = BranchScope.single(uuid.UUID(p.b2))
    queries = []
    event.listen(test_engine, "before_cursor_execute", counting)
    try:
        for size in (1, 200):
            count = 0
            rows, total = list_prices(
                p.db, scope=scope, branch_id=uuid.UUID(p.b2), page_size=size
            )
            assert (len(rows), total) == (size, 200)
            queries.append(count)
    finally:
        event.remove(test_engine, "before_cursor_execute", counting)
    assert queries[0] == queries[1]


def test_price_groups(prices: Prices) -> None:
    p = prices
    codes = [t["code"] for t in p.ok("/api/price-tiers", method="GET")]
    assert codes == ["retail", "wholesale", "dealer", "corporate"]
    vip = p.ok("/api/price-tiers", {"code": " VIP ", "name": "VIP"})
    assert vip["code"] == "vip"
    assert p.send("POST", "/api/price-tiers", {"code": "vip", "name": "X"}).status_code == 409
    off = {"is_active": False}
    assert p.send("PATCH", f"/api/price-tiers/{RETAIL}", off).status_code == 409
    customer = p.ok("/api/recipients", {"name": "Hotel", "price_tier_id": vip["id"]})
    assert customer["price_tier_id"] == vip["id"] and customer["default_currency"] == "BDT"
    in_use = p.send("PATCH", f"/api/price-tiers/{vip['id']}", off)
    assert in_use.status_code == 409 and "1 customers" in in_use.text
    url = f"/api/recipients/{customer['id']}"
    assert p.ok(url, {"price_tier_id": None}, method="PATCH")["price_tier_id"] is None
    p.ok(f"/api/price-tiers/{vip['id']}", off, method="PATCH")
    assert p.send("PATCH", url, {"price_tier_id": vip["id"]}).status_code == 422
    p.save(p.row("50", tier_id=vip["id"]), status=422)
    # Head office decides the group, and the walk-in customer pays retail.
    manager = p.user("branch_manager", p.b2)
    assert manager.patch(url, json={"price_tier_id": WHOLESALE}).status_code == 403
    assert manager.patch(url, json={"price_tier_id": None, "notes": "x"}).status_code == 200
    assert manager.post(
        "/api/recipients", json={"name": "Pal", "price_tier_id": WHOLESALE}
    ).status_code == 403
    walk_in = p.ok("/api/recipients", {"name": "Walk-in Customer"})
    res = p.send("PATCH", f"/api/recipients/{walk_in['id']}", {"price_tier_id": WHOLESALE})
    assert res.status_code == 422
    p.ok(url, {"price_tier_id": WHOLESALE}, method="PATCH")
    assert p.send("PATCH", url, {"name": "Walk-in Customer"}).status_code == 422


def test_item_form_and_prices(prices: Prices) -> None:
    p = prices
    p.set("100", "90")
    url = f"/api/items/{p.pan}"
    low = p.send("PATCH", url, {"selling_price": "80"})
    assert low.status_code == 422 and "minimum" in low.text
    changed = p.ok(url, {"selling_price": "95"}, method="PATCH")
    assert Decimal(changed["selling_price"]) == 95
    assert p.stored(p.pan, RETAIL, None, None, TODAY) == ("95.0000", "90.0000")
    yesterday = TODAY - timedelta(days=1)
    assert p.resolve(day=yesterday) == 100
    assert p.ok(url, {"selling_price": None}, method="PATCH")["selling_price"] is None
    assert p.resolve() is None and p.resolve(day=yesterday) == 100
    # Prices keep the base unit and a priced pack in place, and go with the item.
    loose = p.item("LOOSE", selling_price="5")
    unit = p.send("PATCH", f"/api/items/{loose}", {"unit_of_measure": "kg"})
    assert unit.status_code == 409 and "prices" in unit.text
    p.set("1100", unit_code="carton")
    kept = p.send("DELETE", f"{url}/units/{p.carton}")
    assert kept.status_code == 409 and "own prices" in kept.text
    assert p.send("DELETE", url).status_code == 204
    left = select(func.count()).select_from(ItemPrice).where(ItemPrice.item_id == uuid.UUID(p.pan))
    assert p.db.scalar(left) == 0


def test_variants_copy_the_price_list(prices: Prices) -> None:
    p = prices
    p.set("100", "90")
    p.set("1100", unit_code="carton")
    p.set("80", tier_id=WHOLESALE)
    p.set("110", branch_id=p.b2)
    out = p.ok(
        f"/api/items/{p.pan}/variants/generate",
        {
            "axes": [{"key": "size", "values": ["20", "24"]}],
            "variants": [
                {"sku": "PAN-20", "name": "Pan 20", "attributes": {"size": "20"}},
                {"sku": "PAN-24", "name": "Pan 24", "attributes": {"size": "24"},
                 "selling_price": "150"},
            ],
        },
    )
    same, own = (i["id"] for i in out["created"])
    assert [Decimal(i["selling_price"]) for i in out["created"]] == [100, 150]
    assert p.stored(same, RETAIL, None, None, TODAY) == ("100.0000", "90.0000")
    assert p.stored(same, RETAIL, None, "carton", TODAY) == ("1100.0000", None)
    assert p.stored(same, WHOLESALE, None, None, TODAY) == ("80.0000", None)
    assert p.stored(same, RETAIL, p.b2, None, TODAY) == (None, None)
    assert p.stored(own, RETAIL, None, "carton", TODAY) == (None, None)


# ------------------------------------------------------------------------------- CSV


def _csv(p: Prices, content: str, *, status: int = 200, by: Any = None, check: bool = False) -> Any:
    url = "/api/prices/import" + ("/validate" if check else "")
    res = (by or p.http).post(url, json={"csv_content": content, "file_name": "p.csv"})
    assert res.status_code == status, f"{res.status_code} {res.text}"
    return res.json()


def test_import_all_or_nothing(prices: Prices) -> None:
    p = prices
    p.item("=EVIL", selling_price="7")
    content = (
        "\ufeffSKU,unit,tier,branch_code,price,min price,effective_from\r\n"
        "pan,,,,120,95.5,\r\n"
        "\r\n"
        "PAN,Carton,wholesale,B2,1300,,2999-01-31\r\n"
        "'=EVIL,,,,8,,\r\n"
    )
    checked = _csv(p, content, check=True)
    assert (checked["rows"], checked["changed"], checked["errors"]) == (3, 3, [])
    assert [c["row"] for c in checked["changes"]] == [2, 4, 5]
    assert p.resolve() == 100  # nothing saved yet
    assert _csv(p, content)["changed"] == 3
    assert p.stored(p.pan, RETAIL, None, None, TODAY) == ("120.0000", "95.5000")
    assert p.resolve(
        unit="carton", tier=WHOLESALE_TIER_ID, branch=p.b2, day=date(2999, 1, 31)
    ) == 1300
    assert _csv(p, content)["unchanged"] == 3

    bad = (
        "sku,unit,tier,branch_code,price,min_price,effective_from\n"
        "PAN,,,,150,,\n"
        "NOPE,,,,1,,\n"
        "PAN,box,,,1,,\n"
        "PAN,,vip,,1,,\n"
        "PAN,,,B9,1,,\n"
        "PAN,,wholesale,,abc,,\n"
        "PAN,,dealer,,1,,31/01/2027\n"
        "PAN,,corporate,,-5,,\n"
        "PAN,,,,1,250.00,,,\n"
        "PAN,,,,151,,\n"
        "PAN,carton,,,NaN,,\n"
    )
    checked = _csv(p, bad, check=True)
    assert [e["row"] for e in checked["errors"]] == list(range(3, 13))
    refused = _csv(p, bad, status=422)["detail"]
    assert "Nothing was saved: 10 rows have errors. Row 3 (NOPE)" in refused
    assert p.resolve() == 120
    short = _csv(p, "name,price,sku\nPan\n,125,PAN\n", check=True)
    assert [(e["row"], e["message"]) for e in short["errors"]] == [(2, "'sku' is empty")]
    # An empty price cell never ends a price.
    empty = _csv(p, "sku,price\nPAN,\n", check=True)
    assert "'price' is empty" in empty["errors"][0]["message"]
    # Without the column the minimum stays.
    _csv(p, "sku,price\nPAN,130\n")
    assert p.stored(p.pan, RETAIL, None, None, TODAY) == ("130.0000", "95.5000")


def test_import_limits_and_scope(prices: Prices) -> None:
    p = prices
    for content, message in (
        ("name,price\nPan,1\n", "Column missing: sku"),
        ("sku,price,price\nPAN,1,2\n", "Column twice"),
        ("sku,price\n", "no data rows"),
        ("sku,price\n" + "PAN,1\n" * 5001, "Too many rows"),
        ("sku,price\nPAN," + "9" * 2_000_000, "too large"),
    ):
        assert message in _csv(p, content, status=422, check=True)["detail"], message
    # A branch manager's file reaches only the own branch; other branches do not exist.
    manager = p.user("branch_manager", p.b2)
    _csv(p, "sku,branch_code,price\nPAN,b2,111\n", by=manager)
    checked = _csv(p, "sku,branch_code,price\nPAN,HO,111\nPAN,,111\n", by=manager, check=True)
    assert "Branch 'HO' not found" in checked["errors"][0]["message"]
    assert "head-office prices" in checked["errors"][1]["message"]


def test_export_is_a_safe_import_file(prices: Prices) -> None:
    p = prices
    p.item("=EVIL", selling_price="7", name="+cmd|' /C calc'!A0")
    p.set("100", "90")
    text_out = p.http.get("/api/prices/export").text
    lines = text_out.splitlines()
    assert lines[0].startswith(
        "sku,name,unit,unit_factor,tier,branch_code,price,min_price,effective_from"
    )
    assert any(line.startswith("'=EVIL,'+cmd") for line in lines)
    back = _csv(p, text_out, check=True)
    # Units without their own price stay empty: skipped, not errors.
    assert (back["errors"], back["changed"]) == ([], 0)
    hidden = p.user("cashier", p.b2).get("/api/prices/export").text
    assert "90.0000" not in hidden and "100.0000" in hidden


# --------------------------------------------------------------------------- default price


def test_lines_without_a_price_take_the_price_list(prices: Prices) -> None:
    p = prices
    p.set("80", tier_id=WHOLESALE)
    p.set("85", tier_id=WHOLESALE, effective_from=(TODAY + timedelta(days=5)).isoformat())
    hotel = p.ok("/api/recipients", {"name": "Hotel", "price_tier_id": WHOLESALE})["id"]
    carton = {"entry": {"unit_code": "carton", "quantity": "2"}}
    inv = p.sell(lines=[{"quantity": "3"}, carton])
    assert [Decimal(ln["line_total"]) for ln in inv["lines"]] == [300, 2400]
    assert inv["price_tier_id"] == RETAIL
    inv = p.sell(customer_id=hotel, lines=[{"quantity": "3"}, carton])
    assert [Decimal(ln["line_total"]) for ln in inv["lines"]] == [240, 1920]
    assert inv["price_tier_id"] == WHOLESALE
    later = (TODAY + timedelta(days=5)).isoformat()
    inv = p.sell(customer_id=hotel, invoice_date=later, lines=[{"quantity": "1"}])
    assert Decimal(inv["total"]) == 85
    quote = p.ok(
        "/api/sales/quotations",
        {"customer_id": hotel, "lines": [{"item_id": p.pan, "quantity": "1"}]},
    )
    assert Decimal(quote["total"]) == 80


def test_no_selling_price_never_falls_back_to_cost(prices: Prices) -> None:
    p = prices
    bare = p.item("BARE", unit_cost="40")
    zero = p.item("ZERO", unit_cost="40", selling_price="0")
    for item in (bare, zero):
        line = {"item_id": item, "quantity": "1"}
        for url, body in (
            ("/api/sales/invoices", {"customer_id": p.customer, "lines": [line]}),
            ("/api/sales/quotations", {"customer_id": p.customer, "lines": [line]}),
            ("/api/sales/quick-sale", {"lines": [line]}),
        ):
            res = p.send("POST", url, body)
            assert res.status_code == 422, url
            assert "No selling price for" in res.text and "40" not in res.text
    typed = p.sell(lines=[{"item_id": bare, "quantity": "1", "unit_price": "0"}])
    assert Decimal(typed["total"]) == 0


# --------------------------------------------------------------------------- minimum price


@pytest.fixture()
def floor(prices: Prices) -> Iterator[Prices]:
    """Price 100, minimum 90, stock of 100 pieces."""
    prices.set("100", "90")
    po = prices.order({"item_id": prices.pan, "quantity_ordered": "100", "unit_cost": "50"})
    prices.receive(po, {"quantity_received": "100"})
    yield prices


@pytest.mark.parametrize(
    ("line", "is_low"),
    [
        ({"quantity": "3", "unit_price": "90"}, False),
        ({"quantity": "3", "unit_price": "89.9999"}, True),
        ({"quantity": "3", "unit_price": "100", "discount_percent": "10"}, False),
        ({"quantity": "3", "unit_price": "100", "discount_amount": "30.0001"}, True),
        ({"quantity": "3", "unit_price": "100", "discount_percent": "100"}, True),
        ({"quantity": "3", "unit_price": "0"}, True),
        ({"entry": {"unit_code": "carton", "quantity": "1", "unit_price": "1080"}}, False),
        ({"entry": {"unit_code": "carton", "quantity": "1", "unit_price": "1079.99"}}, True),
    ],
)
def test_guard_boundary(floor: Prices, line: dict[str, Any], is_low: bool) -> None:
    if not is_low:
        assert floor.sell(lines=[line])["below_min_price"] is False
        return
    error = floor.sell(lines=[line], status=422)
    assert error["code"] == "below_min_price"
    assert error["detail"].startswith("Below minimum price: line 1 (PAN), minimum ")


def test_a_calculated_carton_minimum_and_its_own_one(floor: Prices) -> None:
    p = floor
    line = {"entry": {"unit_code": "carton", "quantity": "1", "unit_price": "1050"}}
    p.sell(lines=[line], status=422)  # 12 x 90
    p.set("1100", "1050", unit_code="carton")
    p.sell(lines=[line])
    # A branch can only be stricter.
    p.set("1150", "1100", unit_code="carton", branch_id=p.ho)
    p.sell(lines=[line], status=422)


def test_guard_at_every_entry_point(floor: Prices) -> None:
    p = floor
    line = {"item_id": p.pan, "quantity": "1", "unit_price": "89.99"}
    good = {**line, "unit_price": "90"}
    quote = p.ok("/api/sales/quotations", {"customer_id": p.customer, "lines": [good]})
    invoice = p.sell(lines=[good])
    before = p.db.scalar(select(func.count()).select_from(SalesInvoice))
    attempts: list[tuple[str, str, dict[str, Any]]] = [
        ("POST", "/api/sales/quotations", {"customer_id": p.customer, "lines": [line]}),
        ("PATCH", f"/api/sales/quotations/{quote['id']}", {"lines": [line]}),
        ("POST", "/api/sales/invoices", {"customer_id": p.customer, "lines": [line]}),
        ("POST", "/api/sales/invoices",
         {"customer_id": p.customer, "post_immediately": True, "lines": [line]}),
        ("PATCH", f"/api/sales/invoices/{invoice['id']}", {"lines": [line]}),
        ("POST", "/api/sales/quick-sale", {"lines": [line]}),
    ]
    for method, url, body in attempts:
        res = p.send(method, url, body)
        assert res.status_code == 422 and res.json()["code"] == "below_min_price", url
    # The minimum goes up after the drafts were saved: converting and posting refuse them.
    p.set("100", "95")
    for url, body in (
        (f"/api/sales/quotations/{quote['id']}/convert-to-invoice", {}),
        (f"/api/sales/quotations/{quote['id']}/convert-to-invoice", {"post_immediately": True}),
        (f"/api/sales/invoices/{invoice['id']}/post", {}),
    ):
        res = p.send("POST", url, body)
        assert res.status_code == 422 and res.json()["code"] == "below_min_price", url
    assert p.db.scalar(select(func.count()).select_from(SalesInvoice)) == before
    assert p.stock(p.pan)[0] == "100.0000"
    # An older document date does not get around today's minimum.
    old = (TODAY - timedelta(days=20)).isoformat()
    p.sell(invoice_date=old, lines=[{"quantity": "1", "unit_price": "90"}], status=422)
    # With the override each of them works, and posts the price that was typed.
    out = p.ok(f"/api/sales/invoices/{invoice['id']}/post", OVERRIDE)
    assert out["status"] == "posted" and Decimal(out["total"]) == 90
    out = p.ok(
        f"/api/sales/quotations/{quote['id']}/convert-to-invoice",
        {"post_immediately": True, **OVERRIDE},
    )
    assert out["status"] == "posted" and out["lines"][0]["min_price_overridden"] is True
    sale = p.ok("/api/sales/quick-sale", {"lines": [line], **OVERRIDE})
    assert sale["invoice"]["lines"][0]["min_price_override_reason"] == REASON
    p.reconcile()


def test_guard_on_an_invoice_from_a_shipment(prices: Prices) -> None:
    p = prices
    service = p.item("CLEAN", item_type="service", selling_price="100")
    p.save(p.row("100", "90", item_id=service))
    shipment = p.ok(
        "/api/shipments",
        {
            "recipient_id": p.customer, "source_location_id": p.main,
            "custom_recipient": {
                "recipient_name": "Customer", "address_line": "Road 1", "city": "Dhaka",
                "country": "Bangladesh",
            },
            "items": [{"item_id": service, "quantity": "1"}],
        },
    )
    p.ok(f"/api/shipments/{shipment['id']}/confirm", {})
    body = {
        "shipment_id": shipment["id"], "post_immediately": False,
        "line_overrides": [
            {"shipment_item_id": shipment["items"][0]["id"], "discount_percent": "20"}
        ],
    }
    url = "/api/sales/invoices/from-shipment"
    res = p.send("POST", url, body)
    assert res.status_code == 422 and res.json()["code"] == "below_min_price"
    assert p.ok(url, {**body, **OVERRIDE})["lines"][0]["min_price_overridden"] is True


def test_only_the_override_permission_with_a_reason(floor: Prices) -> None:
    p = floor
    for role in ("owner_admin", "branch_manager", "cashier"):
        user = p.user(role, p.ho)
        refused = p.sell(user, status=422)
        assert refused["code"] == "below_min_price"
        # The amount only for users who may see costs.
        assert ("90.00" in refused["detail"]) is (role != "cashier"), role
        assert "90" not in refused["detail"] or role != "cashier"
        assert p.sell(user, **OVERRIDE, status=403)["detail"].endswith("sales:min_price_override")
        # Not even on a line that does not need it.
        p.sell(user, **OVERRIDE, lines=[{"quantity": "1", "unit_price": "99"}], status=403)
    for reason in (None, "  ", "ab"):
        p.sell(**{**OVERRIDE, "min_price_override_reason": reason}, status=422)
    inv = p.sell(**OVERRIDE)
    line = inv["lines"][0]
    assert line["min_price_overridden"] is True and line["below_min_price"] is False
    (audit,) = p.db.scalars(
        select(AuditLog).where(AuditLog.action == "sales.min_price_override")
    ).all()
    assert audit.entity_id == inv["id"] and audit.details["document"] == inv["invoice_number"]
    assert audit.details["min_price_override_reason"] == REASON
    assert (audit.details["unit_price"], audit.details["min_price"]) == ("89.9900", "90.0000")


def test_an_approval_covers_only_the_line_it_was_given_for(floor: Prices) -> None:
    p = floor
    owner = p.user("owner_admin")
    line = {"item_id": p.pan, **LINE}
    inv = p.sell(**OVERRIDE)
    url = f"/api/sales/invoices/{inv['id']}"

    def edit(status: int, **body: Any) -> Any:
        res = owner.patch(url, json=body)
        assert res.status_code == status, res.text
        return res.json()

    # Saved again unchanged: still approved. A second copy, a lower price, a larger discount or
    # another customer: not.
    assert edit(200, lines=[line])["lines"][0]["min_price_overridden"] is True
    edit(422, lines=[line, line])
    edit(422, lines=[{**line, "unit_price": "89.98"}])
    edit(422, lines=[{**line, "discount_percent": "1"}])
    edit(422, lines=[{**line, "quantity": "2"}])
    other = p.ok("/api/recipients", {"name": "Other"})["id"]
    edit(422, customer_id=other)
    # An approved line that becomes normal loses its approval.
    assert edit(200, lines=[{**line, "unit_price": "95"}])["lines"][0][
        "min_price_overridden"
    ] is False
    edit(422, lines=[line])

    # The minimum went up since: the approval no longer covers it. Posting asks again.
    inv = p.sell(**OVERRIDE)
    p.set("100", "95")
    post = f"/api/sales/invoices/{inv['id']}/post"
    assert owner.post(post, json={}).status_code == 422
    p.set("100", "90")
    assert owner.post(post, json={}).status_code == 200


def test_an_approved_quotation_converts_without_asking_again(floor: Prices) -> None:
    p = floor
    owner = p.user("owner_admin")
    quote = p.ok(
        "/api/sales/quotations",
        {"customer_id": p.customer, "lines": [{"item_id": p.pan, **LINE}], **OVERRIDE},
    )
    res = owner.post(
        f"/api/sales/quotations/{quote['id']}/convert-to-invoice", json={"post_immediately": True}
    )
    assert res.status_code == 201, res.text
    assert res.json()["lines"][0]["min_price_override_reason"] == REASON
    audits = p.db.scalars(
        select(AuditLog).where(AuditLog.action == "sales.min_price_override")
    ).all()
    assert len(audits) == 1


def test_the_customers_price_group_decides_the_minimum(floor: Prices) -> None:
    p = floor
    p.set("80", "75", tier_id=WHOLESALE)
    hotel = p.ok("/api/recipients", {"name": "Hotel", "price_tier_id": WHOLESALE})["id"]
    line = {"quantity": "1", "unit_price": "78"}
    inv = p.sell(customer_id=hotel, lines=[line])
    p.sell(lines=[line], status=422)
    # Moved to retail before posting: the group of today counts.
    p.ok(f"/api/recipients/{hotel}", {"price_tier_id": None}, method="PATCH")
    res = p.send("POST", f"/api/sales/invoices/{inv['id']}/post", {})
    assert res.status_code == 422 and res.json()["code"] == "below_min_price"


def test_a_recurring_run_flags_the_draft_and_posting_refuses_it(floor: Prices) -> None:
    p = floor
    template = p.ok(
        "/api/recurring/templates",
        {
            "name": "Monthly pans", "template_type": "sales_invoice", "frequency": "monthly",
            "start_date": TODAY.isoformat(),
            "payload": {
                "customer_id": p.customer, "lines": [{"item_id": p.pan, **LINE}], **OVERRIDE
            },
        },
    )
    assert not set(OVERRIDE) & set(template["payload"])
    p.ok("/api/recurring/run-due", {"as_of": TODAY.isoformat()})
    (draft,) = p.ok("/api/sales/invoices", method="GET")
    assert (draft["status"], draft["below_min_price"]) == ("draft", True)
    url = f"/api/sales/invoices/{draft['id']}"
    detail = p.ok(url, method="GET")
    assert detail["below_min_price"] is detail["lines"][0]["below_min_price"] is True
    assert p.send("POST", f"{url}/post", {}).json()["code"] == "below_min_price"
    assert p.ok(f"{url}/post", OVERRIDE)["below_min_price"] is False


# --------------------------------------------------------------------------- migration

BEFORE = "c7e2a4b9d835"


def _alembic(step: str, revision: str, **x: str) -> None:
    root = Path(__file__).resolve().parents[1]
    cfg = Config(
        str(root / "alembic.ini"), cmd_opts=Namespace(x=[f"{k}={v}" for k, v in x.items()])
    )
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    getattr(command, step)(cfg, revision)


def _currency(db: Session) -> tuple[str, str]:
    row = db.execute(text("SELECT currency_code, currency_symbol FROM system_settings")).one()
    db.rollback()
    return row.currency_code, row.currency_symbol


def test_migration_moves_the_prices_there_and_back(prices: Prices) -> None:
    p, db = prices, prices.db
    free = p.item("FREE")
    # Older versions stored 0; new items with 0 get no price.
    db.add(ItemPrice(
        item_id=uuid.UUID(free), tier_id=RETAIL_TIER_ID, price=Decimal("0"),
        effective_from=PRICE_START,
    ))
    db.commit()
    p.item("NONE")
    p.item("ODD", selling_price="0.0001")
    listed = "SELECT sku, selling_price FROM inventory_items ORDER BY sku"
    p.set("120.5555", "90")
    p.set("80", tier_id=WHOLESALE)
    db.close()
    with pytest.raises(RuntimeError, match="1 prices of other tiers, 1 minimum prices"):
        _alembic("downgrade", BEFORE)
    assert p.resolve() == Decimal("120.5555")
    db.close()
    try:
        _alembic("downgrade", BEFORE, drop_prices="yes")
        old = [tuple(r) for r in db.execute(text(listed))]
        assert old == [
            ("FREE", 0), ("NONE", None), ("ODD", Decimal("0.0001")), ("PAN", Decimal("120.5555")),
        ]
        held = "SELECT count(*) FROM role_permissions WHERE permission LIKE 'prices:%'"
        assert db.scalar(text(held)) == 0
        # A used database keeps its currency.
        db.execute(text("UPDATE system_settings SET currency_code = 'USD', currency_symbol = '$'"))
        db.commit()
    finally:
        db.close()
        _alembic("upgrade", "head")
    rows = db.execute(
        select(InventoryItem.sku, ItemPrice.price, ItemPrice.tier_id, ItemPrice.effective_from)
        .outerjoin(ItemPrice, ItemPrice.item_id == InventoryItem.id)
        .order_by(InventoryItem.sku)
    ).all()
    assert [(r.sku, r.price) for r in rows] == old
    assert {(r.tier_id, r.effective_from) for r in rows if r.price is not None} == {
        (RETAIL_TIER_ID, PRICE_START)
    }
    assert db.scalar(text(held)) == 5
    assert _currency(db) == ("USD", "$")
    db.execute(text("UPDATE system_settings SET currency_code = 'BDT', currency_symbol = '৳'"))
    db.commit()


@pytest.mark.parametrize(
    ("used", "before", "after"),
    [
        (False, ("USD", "$"), ("BDT", "৳")),
        (False, ("EUR", "€"), ("EUR", "€")),
        (True, ("USD", "$"), ("USD", "$")),
    ],
)
def test_only_an_unused_database_changes_to_bdt(
    db_session: Session, used: bool, before: tuple[str, str], after: tuple[str, str]
) -> None:
    db = db_session
    if used:
        make_user(db, username="somebody", role="viewer")
    else:
        # What a new database looks like: roles from migrations, nothing else.
        db.execute(text("DELETE FROM audit_logs"))
    db.commit()
    db.close()
    try:
        _alembic("downgrade", BEFORE)
        db.execute(
            text("UPDATE system_settings SET currency_code = :c, currency_symbol = :s"),
            {"c": before[0], "s": before[1]},
        )
        db.commit()
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert _currency(db) == after
    db.execute(text("UPDATE system_settings SET currency_code = 'BDT', currency_symbol = '৳'"))
    db.commit()
