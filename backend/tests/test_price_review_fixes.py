"""Findings of the security and accounting review of the price list (phase 34)."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError
from app.models.catalogue import InventoryItem
from app.models.price import ItemPrice, PriceTier
from app.models.sales import SalesInvoiceLine
from app.models.settings import AuditLog
from app.schemas.units import ItemUnitUpdateRequest
from app.services import price_list_service
from app.services.pricing_service import DefaultPrices
from app.services.unit_service import update_item_unit
from tests.test_concurrent_documents import Actor, actor, overlap
from tests.test_concurrent_prices import _save
from tests.test_document_posting_characterization import shop
from tests.test_prices import (
    BEFORE,
    OVERRIDE,
    RETAIL,
    TODAY,
    WHOLESALE,
    Prices,
    _alembic,
    _csv,
    floor,
    prices,
)

__all__ = ["actor", "floor", "prices", "shop"]  # fixtures

HAS_PRICE = "Carton has its own price. End that price first, then change the pack size."


def _resize(p: Prices, factor: str, *, by: Any = None, status: int = 200) -> Any:
    res = (by or p.http).patch(
        f"/api/items/{p.pan}/units/{p.carton}", json={"factor_to_base": factor}
    )
    assert res.status_code == status, res.text
    return res.json()


def _carton(price: str | None, quantity: str = "1") -> dict[str, Any]:
    return {"entry": {"unit_code": "carton", "quantity": quantity, "unit_price": price}}


def _cells(p: Prices, **query: str) -> dict[str, Any]:
    params = "&".join(f"{k}={v}" for k, v in {"search": "pan", **query}.items())
    (row,) = p.ok(f"/api/prices?{params}", method="GET")["items"]
    return {cell["unit_code"]: cell for cell in row["units"]}


def _effective(p: Prices, **query: str) -> list[Decimal | None]:
    cells = _cells(p, **query)
    return [
        None if (v := cells[u]["effective_min_price"]) is None else Decimal(v)
        for u in ("pcs", "carton")
    ]


# ------------------------------------------------------------------------- 1: pack size


def test_pack_size_is_fixed_while_the_pack_has_a_price(prices: Prices) -> None:
    p = prices
    manager = p.user("branch_manager", p.ho)
    soon = (TODAY + timedelta(days=5)).isoformat()
    p.set("1100", "1050", unit_code="carton")
    for by in (manager, None):
        assert _resize(p, "120", by=by, status=409)["detail"] == HAS_PRICE
    _resize(p, "12", by=manager)  # not a change
    # A price of another group or branch, or one that starts later, counts as well.
    p.set(None, unit_code="carton")
    for where in (
        {"tier_id": WHOLESALE}, {"branch_id": p.b2}, {"effective_from": soon},
    ):
        p.set("1100", unit_code="carton", **where)
        assert _resize(p, "120", by=manager, status=409)["detail"] == HAS_PRICE
        p.set(None, unit_code="carton", **where)
    _resize(p, "24", by=manager)
    assert _cells(p)["carton"]["calculated"] is True
    assert Decimal(_cells(p)["carton"]["price"]) == 2400


def test_the_price_of_a_switched_off_unit_can_be_ended(prices: Prices) -> None:
    p = prices
    p.set("1100", unit_code="carton")
    p.ok(f"/api/items/{p.pan}/units/{p.carton}", {"is_active": False}, method="PATCH")
    _resize(p, "24", status=409)
    p.save(p.row("1200", unit_code="carton"), status=422)
    p.set(None, unit_code="carton")
    _resize(p, "24")


def test_a_draft_with_the_old_pack_size_is_checked_per_piece(floor: Prices) -> None:
    p = floor
    p.set("1000", "950", unit_code="carton")
    low = p.sell(lines=[_carton("960")])
    fair = p.sell(lines=[_carton("1080")])
    p.set(None, unit_code="carton")
    _resize(p, "24")
    # Still 12 pieces: 12 x 90 = 1,080, not half of a carton of 24 and not the ended 950.
    res = p.send("POST", f"/api/sales/invoices/{low['id']}/post", {})
    assert res.status_code == 422 and "minimum 1,080.00 per carton" in res.json()["detail"]
    p.ok(f"/api/sales/invoices/{fair['id']}/post", {})


def test_a_price_is_not_saved_for_another_pack_size(prices: Prices) -> None:
    """The grid was opened with 12 per carton; the size changed before Save."""
    p = prices
    row = p.row("1100", unit_code="carton", expected_unit_factor="12")
    _resize(p, "120")
    assert "120" in p.save(row, status=409)["detail"]
    p.save({**row, "expected_unit_factor": "120"})


def test_pack_size_changed_while_the_pack_gets_a_price(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices

    def resize(factor: str) -> Any:
        payload = ItemUnitUpdateRequest(factor_to_base=Decimal(factor))
        return lambda db: update_item_unit(
            db, uuid.UUID(p.pan), uuid.UUID(p.carton), payload, actor_id=actor.id
        )

    row = p.row("1100", unit_code="carton", expected_unit_factor="12")
    saved, refused = overlap(test_engine, _save(p, actor, row), resize("120"))
    assert saved.changed == 1
    assert isinstance(refused, ConflictError) and refused.message == HAS_PRICE
    p.set(None, unit_code="carton")
    row = p.row("1100", unit_code="carton", expected_unit_factor="12")
    resized, refused = overlap(test_engine, resize("120"), _save(p, actor, row))
    assert resized.factor_to_base == 120
    assert isinstance(refused, ConflictError)


def test_a_pack_price_keeps_the_size_it_was_made_for(prices: Prices) -> None:
    p = prices
    p.set("1100", "1050", unit_code="carton")
    p.db.execute(
        text("UPDATE item_prices SET effective_from = :day WHERE item_unit_id IS NOT NULL"),
        {"day": TODAY - timedelta(days=10)},
    )
    p.db.commit()
    p.set(None, unit_code="carton")
    _resize(p, "24")
    old = (TODAY - timedelta(days=5)).isoformat()
    line = {"entry": {"unit_code": "carton", "quantity": "1"}}
    assert Decimal(p.sell(invoice_date=old, lines=[line])["total"]) == 2200
    assert Decimal(p.sell(lines=[line])["total"]) == 2400
    # The list of that day and the history name the size.
    cell = _cells(p, on_date=old)["carton"]
    assert (Decimal(cell["own_price"]), Decimal(cell["unit_factor"])) == (1100, 12)
    assert Decimal(cell["price"]) == 1100 and cell["calculated"] is False
    rows = p.ok(f"/api/prices/history?item_id={p.pan}", method="GET")
    assert [None if r["unit_factor"] is None else Decimal(r["unit_factor"]) for r in rows] == [
        12, 12, None
    ]


def test_only_pack_prices_have_a_size(prices: Prices) -> None:
    p = prices
    p.set("1100", unit_code="carton")
    for change in (
        "SET unit_factor = NULL WHERE item_unit_id IS NOT NULL",
        "SET unit_factor = 1 WHERE item_unit_id IS NULL",
        "SET unit_factor = 0 WHERE item_unit_id IS NOT NULL",
    ):
        with pytest.raises(IntegrityError, match="ck_item_prices_unit_factor"):
            p.db.execute(text(f"UPDATE item_prices {change}"))
        p.db.rollback()


def test_variants_keep_the_size_of_a_pack_price(prices: Prices) -> None:
    p = prices
    p.set("1100", unit_code="carton")
    p.ok(
        f"/api/items/{p.pan}/variants/generate",
        {
            "axes": [{"key": "size", "values": ["20"]}],
            "variants": [{"sku": "PAN-20", "name": "Pan 20", "attributes": {"size": "20"}}],
        },
    )
    rows = p.db.scalars(select(ItemPrice.unit_factor).where(ItemPrice.item_unit_id.is_not(None)))
    assert list(rows) == [12, 12]


def test_an_old_pack_line_gets_no_share_of_a_larger_pack(floor: Prices) -> None:
    p = floor
    p.set("90", "80")
    low = p.sell(lines=[_carton("960")])
    fair = p.sell(lines=[_carton("1080")])
    p.set("100", "90")
    _resize(p, "120")
    p.set("6000", "5000", unit_code="carton")
    res = p.send("POST", f"/api/sales/invoices/{low['id']}/post", {})
    assert res.status_code == 422 and "minimum 1,080.00 for 1 carton" in res.json()["detail"]

    def edit(quantity: str, price: str) -> int:
        entry = {
            "unit_code": "carton", "unit_factor": "12", "quantity": quantity, "unit_price": price,
        }
        body = {"lines": [{"item_id": p.pan, "entry": entry}]}
        return p.send("PATCH", f"/api/sales/invoices/{fair['id']}", body).status_code

    assert [edit("5", "500"), edit("5", "1079.99"), edit("5", "1080")] == [422, 422, 200]
    # 11 x 12 pieces are one carton of 120 and 12 pieces: 5,000 + 1,080.
    assert [edit("11", "552"), edit("11", "553")] == [422, 200]
    assert edit("1", "1080") == 200
    p.ok(f"/api/sales/invoices/{fair['id']}/post", {})


# -------------------------------------------------------------- 2, 3, 8: amounts of a line


def test_part_of_a_pack_also_needs_the_minimum_per_piece(floor: Prices) -> None:
    p = floor
    p.set("1000", "950", unit_code="carton")
    p.sell(lines=[_carton("950")])
    p.sell(lines=[_carton("950", "2")])
    # Half a carton is 6 pieces: at least 540.
    error = p.sell(lines=[_carton("1079", "0.5")], status=422)
    assert "minimum 540.00 for 0.5 carton" in error["detail"]
    p.sell(lines=[_carton("1080", "0.5")])
    # One carton and 6 pieces: 950 + 540.
    p.sell(lines=[_carton("1000", "1.5")])
    error = p.sell(lines=[_carton("950", "1.5")], status=422)
    assert "minimum 1,490.00 for 1.5 carton" in error["detail"]
    p.sell(lines=[_carton("1000", "1.5") | {"discount_amount": "10"}])
    p.sell(lines=[_carton("1000", "1.5") | {"discount_amount": "10.01"}], status=422)
    # The sales form can work out the same amount: 950 per whole carton, 1,080 for the rest.
    piece, carton = p.ok("/api/prices/resolve", {"item_ids": [p.pan]})
    assert Decimal(piece["min_price"]) == 90 and piece["min_price_part"] is None
    assert (Decimal(carton["min_price"]), Decimal(carton["min_price_part"])) == (950, 1080)
    # Without a minimum per piece the carton's own one stays.
    p.set("100", "0")
    p.sell(lines=[_carton("950", "0.5")])
    p.sell(lines=[_carton("949", "0.5")], status=422)


def test_a_tiny_unit_keeps_its_minimum(prices: Prices) -> None:
    p = prices
    wire = p.item("WIRE", unit_of_measure="km", selling_price="40")
    p.save(p.row("40", "36", item_id=wire))
    p.ok(f"/api/items/{wire}/units", {"unit_code": "mm", "factor_to_base": "0.000001"})
    # 1,000,000 mm = 1 km: 36.00, although one mm is 0.000036.
    entry = {"unit_code": "mm", "quantity": "1000000"}

    def line(price: str | None, **extra: Any) -> dict[str, Any]:
        return {"item_id": wire, "entry": {**entry, "unit_price": price}, **extra}

    p.sell(lines=[line("0")], status=422)
    p.sell(lines=[line("0.0001", discount_amount="64.01")], status=422)
    p.sell(lines=[line("0.0001", discount_amount="64")])
    # 0.00004 per mm cannot be written with 4 decimals: no calculated price, not 0.0001.
    assert "Enter a price" in p.sell(lines=[line(None)], status=422)["detail"]
    listed = p.ok("/api/prices/resolve", {"item_ids": [wire]})
    assert [r["price"] for r in listed] == ["40.0000", None]
    # An approval of such a line still covers it.
    inv = p.sell(lines=[line("0")], **OVERRIDE)
    assert inv["lines"][0]["min_price_overridden"] is True
    p.ok(f"/api/sales/invoices/{inv['id']}", {"lines": [line("0")]}, method="PATCH")


def test_the_allowed_discount_on_a_weighed_quantity(prices: Prices) -> None:
    p = prices
    rice = p.item("RICE", unit_of_measure="kg", selling_price="50.10")
    p.save(p.row("50.10", "45.09", item_id=rice))
    line = {"item_id": rice, "quantity": "1.005", "unit_price": "50.10"}
    out = p.sell(lines=[{**line, "discount_percent": "10"}])
    assert Decimal(out["total"]) == Decimal("45.3154")
    p.sell(lines=[{**line, "discount_percent": "10.001"}], status=422)
    p.sell(lines=[{**line, "quantity": "1", "discount_amount": "5.0101"}], status=422)


# ---------------------------------------------------------------------------- 4: leaks


def test_a_refusal_does_not_show_where_the_minimum_is(floor: Prices) -> None:
    p = floor
    cashier = p.user("cashier", p.ho)
    lid = p.item("LID", selling_price="100")
    p.save(p.row("100", "50", item_id=lid))
    ladder = [{"quantity": "1", "unit_price": str(price)} for price in range(100, 40, -1)]
    lines = [*ladder, *({"item_id": lid, **ln} for ln in ladder)]
    texts = set()
    for minimum in ("99", "77", "42"):
        p.set("100", minimum)
        texts.add(p.sell(cashier, lines=lines, status=422)["detail"])
        texts.add(p.sell(cashier, lines=lines[::-1], status=422)["detail"])
    assert texts == {"Below minimum price: LID, PAN"}
    # With costs:read the lines are named.
    assert "line 60 (PAN)" in p.sell(lines=ladder[:59] + ladder[-1:], status=422)["detail"]


# --------------------------------------------------------------- 5: a blank minimum inherits


def test_a_blank_minimum_takes_the_next_one(floor: Prices) -> None:
    p = floor
    # No carton price: calculated.
    assert _effective(p) == [90, 1080]
    # A carton price without a minimum: the piece minimum x 12, but never above the price.
    p.set("1100", unit_code="carton")
    assert _effective(p) == [90, 1080]
    p.sell(lines=[_carton("1079.99")], status=422)
    p.set("1050", unit_code="carton")
    assert _effective(p) == [90, 1050]
    p.sell(lines=[_carton("1050")])
    p.sell(lines=[_carton("1049.99")], status=422)
    # Wholesale without a minimum: retail's, up to the wholesale price.
    p.set("95", tier_id=WHOLESALE)
    assert _effective(p, tier_id=WHOLESALE) == [90, 1050]
    p.set("80", tier_id=WHOLESALE)
    # Its carton is calculated from the wholesale piece: the same tier comes first.
    assert _effective(p, tier_id=WHOLESALE) == [80, 960]
    p.set("900", unit_code="carton", tier_id=WHOLESALE)
    assert _effective(p, tier_id=WHOLESALE) == [80, 900]
    hotel = p.ok("/api/recipients", {"name": "Hotel", "price_tier_id": WHOLESALE})["id"]
    p.sell(customer_id=hotel, lines=[{"quantity": "1", "unit_price": "80"}, _carton("900")])
    p.sell(customer_id=hotel, lines=[{"quantity": "1", "unit_price": "79.99"}], status=422)
    # 0 = no minimum, also for the rows that inherit from it.
    p.set("80", "0", tier_id=WHOLESALE)
    p.set(None, unit_code="carton", tier_id=WHOLESALE)
    p.sell(customer_id=hotel, lines=[{"quantity": "1", "unit_price": "1"}])
    assert _effective(p, tier_id=WHOLESALE)[0] is None


def test_blank_minimums_of_a_branch(floor: Prices) -> None:
    p = floor
    p.set("110", branch_id=p.ho)
    assert _effective(p, branch_id=p.ho) == [90, 1080]
    # The branch's own minimum also holds for a carton price it leaves blank.
    p.set("110", "100", branch_id=p.ho)
    p.set("1300", unit_code="carton", branch_id=p.ho)
    assert _effective(p, branch_id=p.ho) == [100, 1200]
    p.sell(lines=[_carton("1199")], status=422)
    p.sell(lines=[_carton("1200")])
    # The floor and the conflict list use the inherited head-office minimum.
    p.set("1150", unit_code="carton")
    p.save(p.row("1079", unit_code="carton", branch_id=p.b2), status=422)
    p.set("1090", unit_code="carton", branch_id=p.b2)
    out = p.set("100", "92")
    assert [(c["branch_code"], c["unit_code"], Decimal(c["central_min_price"])) for c in
            out["conflicts"]] == [("B2", "carton", 1104)]


def test_unlocking_names_branch_prices_below_the_minimum(prices: Prices) -> None:
    p = prices
    soon = (TODAY + timedelta(days=5)).isoformat()
    lid = p.item("LID", selling_price="50")
    p.save(p.row("95", branch_id=p.b2), p.row("50", item_id=lid, branch_id=p.b2))
    item_url, branch_url = f"/api/prices/items/{p.pan}/lock", f"/api/branches/{p.b2}"

    def names(out: Any) -> list[tuple[str, str, Decimal]]:
        return [
            (c["branch_code"], c["sku"], Decimal(c["central_min_price"])) for c in out["conflicts"]
        ]

    # Locked prices are not compared while the minimum goes up.
    p.ok(item_url, {"price_locked": True}, method="PUT")
    assert p.set("100", "97")["conflicts"] == []
    out = p.ok(item_url, {"price_locked": False}, method="PUT")
    assert out["price_locked"] is False and names(out) == [("B2", "PAN", 97)]
    assert p.ok(item_url, {"price_locked": True}, method="PUT")["conflicts"] == []
    p.set("100", "90")
    assert p.ok(item_url, {"price_locked": False}, method="PUT")["conflicts"] == []

    assert p.ok(branch_url, {"price_lock": True}, method="PATCH")["conflicts"] == []
    p.set("100", "98", effective_from=soon)  # only later
    p.save(p.row("50", "49", item_id=lid))
    assert p.ok(branch_url, {"name": "Branch two"}, method="PATCH")["conflicts"] == []
    out = p.ok(branch_url, {"price_lock": False}, method="PATCH")
    assert out["price_lock"] is False and names(out) == [("B2", "PAN", 98)]
    # Only a change of the lock lists them.
    assert p.ok(branch_url, {"price_lock": False}, method="PATCH")["conflicts"] == []


# ------------------------------------------------------------ 6: older document, new item


def test_first_price_today_for_an_older_document(prices: Prices) -> None:
    p = prices
    old = (TODAY - timedelta(days=20)).isoformat()
    service = p.item("CLEAN", item_type="service")
    p.set("150", effective_from=TODAY.isoformat())  # already had 100 on the older date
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
    template = {
        "name": "Cleaning", "template_type": "sales_invoice", "frequency": "monthly",
        "start_date": old,
        "payload": {
            "customer_id": p.customer,
            "lines": [{"item_id": service, "quantity": "1"}, {"item_id": p.pan, "quantity": "1"}],
        },
    }
    p.ok("/api/recurring/templates", template)
    body = {"shipment_id": shipment["id"], "post_immediately": False, "invoice_date": old}
    url = "/api/sales/invoices/from-shipment"
    assert "No selling price" in p.send("POST", url, body).json()["detail"]

    p.save(p.row("70", item_id=service))
    assert Decimal(p.ok(url, body)["total"]) == 70
    p.ok("/api/recurring/run-due", {"as_of": old})
    drafts = p.ok("/api/sales/invoices", method="GET")
    assert sorted(Decimal(d["total"]) for d in drafts) == [70, 170]
    # The form shows the same price.
    listed = p.ok(
        "/api/prices/resolve", {"item_ids": [service, p.pan], "on_date": old}
    )
    assert [Decimal(r["price"]) for r in listed if r["is_base_unit"]] == [70, 100]
    # A price that starts later is not used early.
    later = p.item("LATER")
    soon = (TODAY + timedelta(days=5)).isoformat()
    p.save(p.row("70", item_id=later, effective_from=soon))
    p.sell(invoice_date=old, lines=[{"item_id": later, "unit_price": None}], status=422)


def test_older_documents_need_the_same_queries_for_many_items(prices: Prices) -> None:
    p = prices
    ids = [uuid.UUID(p.item(f"NEW-{n}")) for n in range(12)]
    p.save(*(p.row("70", item_id=str(i)) for i in ids))
    statements: list[str] = []

    def counting(_c: Any, _cur: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    engine = p.db.get_bind()
    event.listen(engine, "before_cursor_execute", counting)
    try:
        counts = []
        for some in (ids[:1], ids):
            statements.clear()
            loaded = DefaultPrices.load(
                p.db, some, customer_id=None, branch_id=uuid.UUID(p.ho),
                on_date=TODAY - timedelta(days=20),
            )
            assert all(loaded.find(i, None) is not None for i in some)
            counts.append(len(statements))
    finally:
        event.remove(engine, "before_cursor_execute", counting)
    assert counts[0] == counts[1] > 0
    # Only the items without a price on the older date are read again.
    loaded = DefaultPrices.load(
        p.db, [uuid.UUID(p.pan), ids[0]], customer_id=None, branch_id=None,
        on_date=TODAY - timedelta(days=20),
    )
    assert loaded.newer is not None and set(loaded.newer.items) == {ids[0]}


# ------------------------------------------------------------------------------ 7 to 14


def test_old_minimum_is_a_cost_field() -> None:
    from app.services.cost_redaction import INVENTORY_COST_FIELDS

    assert {"old_min_price", "effective_min_price"} <= INVENTORY_COST_FIELDS


def test_variants_copy_the_lock_and_coming_prices(prices: Prices) -> None:
    p = prices
    soon = (TODAY + timedelta(days=5)).isoformat()
    p.set("120", "110", effective_from=soon)
    p.set("80", tier_id=WHOLESALE, effective_from=soon)
    p.set("130", branch_id=p.b2, effective_from=soon)
    p.ok(f"/api/prices/items/{p.pan}/lock", {"price_locked": True}, method="PUT")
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
    day = date.fromisoformat(soon)
    assert p.stored(same, RETAIL, None, None, TODAY) == ("100.0000", None)
    assert p.stored(same, RETAIL, None, None, day) == ("120.0000", "110.0000")
    assert p.stored(same, WHOLESALE, None, None, TODAY) == (None, None)
    assert p.stored(same, WHOLESALE, None, None, day) == ("80.0000", None)
    assert p.stored(same, RETAIL, p.b2, None, day) == (None, None)
    assert p.stored(own, RETAIL, None, None, day) == ("150.0000", None)
    locked = {
        i.sku: i.price_locked
        for i in p.db.scalars(select(InventoryItem).execution_options(populate_existing=True))
    }
    assert (locked["PAN-20"], locked["PAN-24"]) == (True, False)


def test_a_first_price_of_zero_is_no_price(prices: Prices) -> None:
    p = prices
    zero = p.item("ZERO", item_type="service", selling_price="0")
    assert p.db.scalar(
        select(func.count()).select_from(ItemPrice).where(ItemPrice.item_id == uuid.UUID(zero))
    ) == 0
    # A 0 moved from the old column does not end up on a shipment.
    p.db.execute(text("UPDATE item_prices SET price = 0"))
    p.db.execute(text("UPDATE inventory_items SET item_type = 'service' WHERE sku = 'PAN'"))
    p.db.commit()
    shipment = p.ok(
        "/api/shipments",
        {
            "recipient_id": p.customer, "source_location_id": p.main,
            "custom_recipient": {
                "recipient_name": "Customer", "address_line": "Road 1", "city": "Dhaka",
                "country": "Bangladesh",
            },
            "items": [{"item_id": p.pan, "quantity": "1"}],
        },
    )
    assert shipment["items"][0]["unit_price"] is None
    confirmed = p.ok(f"/api/shipments/{shipment['id']}/confirm", {})
    assert confirmed["items"][0]["unit_price"] is None


def test_downgrade_names_approvals_and_own_groups(floor: Prices) -> None:
    p = floor
    p.sell(**OVERRIDE)
    p.ok("/api/price-tiers", {"code": "hotel", "name": "Hotel"})
    p.db.close()
    with pytest.raises(
        RuntimeError, match="1 minimum price approvals, 1 price groups of your own"
    ):
        _alembic("downgrade", BEFORE)
    assert p.db.scalar(select(func.count()).select_from(SalesInvoiceLine)) == 1
    assert p.db.scalar(select(func.count()).select_from(PriceTier)) == 5


def test_export_refuses_more_than_an_import_takes(
    prices: Prices, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = prices
    p.item("LID")
    # Three rows: pieces and carton of PAN, and LID.
    monkeypatch.setattr(price_list_service, "MAX_IMPORT_ROWS", 3)
    assert len(p.http.get("/api/prices/export").text.splitlines()) == 4
    monkeypatch.setattr(price_list_service, "MAX_IMPORT_ROWS", 2)
    res = p.http.get("/api/prices/export")
    assert res.status_code == 422
    assert res.json()["detail"] == "Too many rows. Filter by category."
    assert p.http.get("/api/prices/export?search=LID").status_code == 200


def test_a_price_file_names_the_pack_size(prices: Prices) -> None:
    p = prices
    p.set("1100", unit_code="carton")
    content = p.http.get("/api/prices/export").text
    header, piece, carton = content.splitlines()
    assert header.startswith("sku,name,unit,unit_factor,tier,")
    assert piece.startswith("PAN,PAN,pcs,1,") and carton.startswith("PAN,PAN,carton,12,")
    changed = content.replace("1100.0000", "1150")
    (change,) = _csv(p, changed, check=True)["changes"]
    assert (Decimal(change["unit_factor"]), change["base_unit"]) == (12, "pcs")

    p.set(None, unit_code="carton")
    _resize(p, "24")
    (error,) = _csv(p, changed, check=True)["errors"]
    assert error["row"] == 3
    assert error["message"] == "The file says 12 pcs per carton, but it is 24 now"
    # Without the column or with an empty cell the size is not checked.
    for text_in in ("sku,unit,price\nPAN,carton,2300\n",
                    "sku,unit,unit_factor,price\nPAN,carton,,2300\nPAN,pcs,1.0,100\n"):
        assert _csv(p, text_in, check=True)["errors"] == []
    for value, message in (("12 pcs", "is not a number"), ("2", "The file says 2 pcs per pcs")):
        (error,) = _csv(
            p, f"sku,unit,unit_factor,price\nPAN,pcs,{value},100\n", check=True
        )["errors"]
        assert message in error["message"]


def test_deleting_an_item_with_prices(prices: Prices) -> None:
    p = prices
    manager = p.user("branch_manager", p.ho)
    plain, locked = p.item("PLAIN", selling_price="5"), p.item("LOCKED", selling_price="5")
    p.ok(f"/api/prices/items/{locked}/lock", {"price_locked": True}, method="PUT")
    p.set("100", "90")
    for item in (locked, p.pan):
        res = manager.delete(f"/api/items/{item}")
        assert res.status_code == 403 and "prices:manage" in res.json()["detail"]
    assert manager.delete(f"/api/items/{plain}").status_code == 204
    assert p.send("DELETE", f"/api/items/{p.pan}").status_code == 204
    audits = {
        a.details["sku"]: a.details["prices"]
        for a in p.db.scalars(select(AuditLog).where(AuditLog.action == "item.delete"))
    }
    assert [(r["price"], r["min_price"]) for r in audits["PLAIN"]] == [("5.0000", None)]
    assert [(r["tier"], r["branch"], r["unit"], r["price"], r["min_price"]) for r in
            audits["PAN"]] == [
        ("retail", None, "pcs", "100.0000", None), ("retail", None, "pcs", "100.0000", "90.0000"),
    ]
