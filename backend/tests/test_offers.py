"""Phase 46: offers at the counter, extra discounts, the minimum price, and goods that come back."""

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text

from app.domain.offers import missing_free, parse_rule, saving, spread
from app.domain.pricing import WHOLESALE_TIER_ID, business_today
from tests.cash_till import Person, money, set_clock
from tests.conftest import set_role_permissions
from tests.test_counter_returns import Returns
from tests.test_document_posting_characterization import shop

__all__ = ["shop"]  # fixture
D = Decimal
ONE_FREE = {"kind": "buy_get", "buy": 1, "free": 1}


def percent(value: str) -> dict[str, Any]:
    return {"kind": "percent", "percent": value}


class Offers(Returns):
    def offer(self, rule: dict[str, Any], *items: str, **extra: Any) -> Any:
        return self.owner_login.ok("POST", "/promotions", self.body(rule, *items, **extra))

    def body(self, rule: dict[str, Any], *items: str, **extra: Any) -> dict[str, Any]:
        goods: dict[str, Any] = {"applies_to": "products", "item_ids": list(items or [self.plate])}
        if "category_ids" in extra:
            goods = {"applies_to": "categories"}
        return {
            "name": "Eid offer", "rule": rule, "starts_on": business_today().isoformat(),
            **goods, **extra,
        }

    def price(self, cart: dict[str, Any]) -> Any:
        return self.cashier.ok("POST", "/pos/price", cart)

    def to_pay(self, qty: str, **cart: Any) -> Decimal:
        return money(self.price(self.cart(qty, **cart))["to_pay"])

    def worth(self, bill: Any, qty: str, line: int = 0) -> Decimal:
        seen = self.cashier.ok("POST", "/pos/returns/price", self.back(bill, qty, line=line))
        return money(seen["goods"])

    def give(self, bill: Any, qty: str, amount: str, line: int = 0) -> Any:
        """Goods back; ``amount`` is what the customer must get."""
        parts = self.parts(("cash", amount)) if D(amount) else []
        out = self.take(self.back(bill, qty, line=line), refunds=parts)
        assert money(out["sales_return"]["total_amount"]) == money(amount)
        return out

    def minimum(self, item: str, value: str) -> None:
        """A minimum price for the base unit."""
        self.db.execute(
            text("UPDATE item_prices SET min_price = :m WHERE item_id = :i"),
            {"m": value, "i": item},
        )
        self.db.commit()


@pytest.fixture()
def c(shop: Any, monkeypatch: pytest.MonkeyPatch) -> Offers:
    set_clock(monkeypatch, business_today(), "12:00")
    return Offers(shop)


# ---------------------------------------------------------------------------- calculation


def test_what_an_offer_saves() -> None:
    def save(rule: dict[str, Any], *parts: tuple[str, str]) -> Decimal:
        return saving(parse_rule(rule), [(D(q), D(v)) for q, v in parts])

    assert save(percent("10"), ("3", "99.99")) == D("9.9990")
    fixed = {"kind": "fixed_price", "price": "80"}
    assert save(fixed, ("2", "200"), ("1", "70")) == 40  # never dearer than before
    got = [save(ONE_FREE, (str(n), str(n * 50))) for n in range(1, 6)]
    assert got == [0, 50, 50, 100, 100]
    two_one = {"kind": "buy_get", "buy": 2, "free": 1}
    assert [save(two_one, (str(n), str(n * 10))) for n in (2, 3, 5, 6)] == [0, 10, 10, 20]
    # The free piece is the cheapest one: here from the carton, 90 per piece.
    assert save(ONE_FREE, ("1", "100"), ("12", "1080")) == 540
    assert save(ONE_FREE, ("1.5", "150")) == 0  # weighed
    slab = {
        "kind": "slab",
        "steps": [{"from_quantity": "6", "percent": "5"}, {"from_quantity": "12", "percent": "10"}],
    }
    assert [save(slab, (str(n), str(n * 10))) for n in (5, 6, 11, 12)] == [0, 3, D("5.5"), 12]
    assert save(ONE_FREE, ("2", "0")) == 0
    rule = parse_rule(two_one)
    assert [missing_free(rule, D(n)) for n in (1, 2, 3, 4, 5)] == [0, 1, 0, 0, 1]


@pytest.mark.parametrize(
    "rule",
    [
        percent("100"), percent("0"), percent("-5"), {"kind": "percent"},
        {"kind": "buy_get", "buy": 0, "free": 1}, {"kind": "fixed_price", "price": "0"},
        {"kind": "slab", "steps": []}, {"kind": "gift", "percent": "5"},
        {"kind": "slab", "steps": [{"from_quantity": "6", "percent": "9"},
                                   {"from_quantity": "12", "percent": "5"}]},
        {**ONE_FREE, "extra": 1},
    ],
)
def test_a_rule_without_sense_is_refused(c: Offers, rule: dict[str, Any]) -> None:
    c.owner_login.fails(422, "POST", "/promotions", c.body(rule))


# --------------------------------------------------------------------------------- selling


def test_buy_one_get_one(c: Offers) -> None:
    c.offer(ONE_FREE)
    one = c.price(c.cart("1"))
    assert money(one["to_pay"]) == 100
    assert one["lines"][0]["offer_name"] is None
    assert one["lines"][0]["offer_hint"] == "1 more free: Eid offer"
    seen = c.price(c.cart("2"))
    line = seen["lines"][0]
    assert money(seen["to_pay"]) == 100 and money(seen["offer_discount"]) == 100
    assert line["offer_name"] == "Eid offer" and line["offer_hint"] is None
    # Nobody has to approve an offer.
    assert seen["needs_approval"] == [] and line["extra_discount_allowed"] is False

    c.refuse(409, c.cart("2"), ("cash", "200"))
    invoice = c.sell(c.cart("2"), ("cash", "100"))["invoice"]
    assert money(invoice["total"]) == 100 and money(invoice["subtotal"]) == 200
    assert money(invoice["discount_total"]) == money(invoice["offer_discount_total"]) == 100
    booked = invoice["lines"][0]
    assert booked["offer_name"] == "Eid offer" and money(booked["offer_discount_amount"]) == 100
    assert c.plates() == 48 and c.balance(c.drawer) == 600
    assert c.lines(invoice["journal_entry_id"])["4000"] == -100
    c.check()
    row = c.owner_login.ok("GET", "/promotions")[0]
    assert (row["bill_count"], money(row["saved_total"])) == (1, 100)


def test_two_lines_of_one_product_count_together(c: Offers) -> None:
    c.offer(ONE_FREE)
    line = {"item_id": c.plate, "quantity": "1"}
    seen = c.price({"lines": [line, {"item_id": c.cup, "quantity": "1"}, line]})
    assert money(seen["to_pay"]) == money("133.33")
    assert [money(ln["offer_discount"]) for ln in seen["lines"]] == [50, 0, 50]


def test_the_best_offer_counts_and_only_one(c: Offers) -> None:
    c.offer(percent("10"), name="Ten percent")
    c.offer(ONE_FREE, name="One free")
    assert [c.price(c.cart(n))["lines"][0]["offer_name"] for n in ("1", "2", "3")] == [
        "Ten percent", "One free", "One free",
    ]
    assert [c.to_pay(n) for n in ("1", "2", "3")] == [90, 100, 200]


def test_when_and_where_an_offer_counts(c: Offers) -> None:
    today = business_today()
    day = timedelta(days=1)
    later = c.offer(percent("10"), name="Later", starts_on=(today + day).isoformat())
    past = c.offer(
        percent("20"), name="Past", starts_on=(today - 3 * day).isoformat(),
        ends_on=(today - day).isoformat(),
    )
    assert (later["status"], past["status"]) == ("planned", "ended")
    assert c.to_pay("1") == 100
    last = c.offer(percent("5"), name="Last day", ends_on=today.isoformat())
    assert last["status"] == "running" and c.to_pay("1") == 95
    stopped = c.owner_login.ok("POST", f"/promotions/{last['id']}/active", {"is_active": False})
    assert stopped["status"] == "stopped" and c.to_pay("1") == 100
    c.owner_login.ok("POST", f"/promotions/{last['id']}/active", {"is_active": True})
    assert c.to_pay("1") == 95
    assert {o["name"] for o in c.cashier.ok("GET", "/promotions?current=true")} == {
        "Later", "Last day",
    }


def test_branches_and_price_groups(c: Offers) -> None:
    branch = c.admin.ok("POST", "/branches", {"code": "COX", "name": "Cox's Bazar"})
    c.offer(percent("10"), branch_ids=[branch["id"]], name="There")
    assert c.to_pay("1") == 100
    head_office = str(c.db.scalar(text("SELECT id FROM branches WHERE id <> :b"),
                                  {"b": branch["id"]}))
    here = c.offer(percent("5"), branch_ids=[head_office], name="Here")
    assert c.to_pay("1") == 95 and here["branches"][0]["id"] == head_office
    # A customer with a price group of their own: only when the offer says so.
    c.db.execute(
        text("UPDATE recipients SET price_tier_id = :t WHERE id = :c"),
        {"t": WHOLESALE_TIER_ID, "c": c.customer},
    )
    c.db.commit()
    assert c.to_pay("1", customer_id=c.customer) == 100
    c.offer(percent("3"), for_price_groups=True, name="Everybody")
    assert c.to_pay("1", customer_id=c.customer) == 97 and c.to_pay("1") == 95


def test_categories_and_their_sub_categories(c: Offers) -> None:
    top = c.admin.ok("POST", "/categories", {"name": "Tableware"})["id"]
    sub = c.admin.ok("POST", "/categories", {"name": "Plates", "parent_id": top})["id"]
    c.db.execute(
        text("UPDATE inventory_items SET category_id = :s WHERE id = :i"),
        {"s": sub, "i": c.plate},
    )
    c.db.commit()
    made = c.offer(percent("10"), category_ids=[top])
    assert [g["name"] for g in made["categories"]] == ["Tableware"]
    assert c.to_pay("1") == 90
    seen = c.price({"lines": [{"item_id": c.cup, "quantity": "1"}]})
    assert money(seen["offer_discount"]) == 0
    everything = {"applies_to": "all", "item_ids": []}
    c.offer(percent("20"), name="All", **everything)
    assert c.to_pay("1") == 80
    fixed = {"kind": "fixed_price", "price": "10"}
    c.owner_login.fails(422, "POST", "/promotions", c.body(fixed, **everything))


def test_a_price_typed_by_hand_gets_no_offer(c: Offers) -> None:
    c.offer(percent("10"))
    set_role_permissions(c.db, "cashier", add={"sales:price_override"})
    assert c.to_pay("1", line={"unit_price": "99"}) == 99


def test_cartons(c: Offers) -> None:
    c.admin.ok("POST", f"/items/{c.plate}/units", {"unit_code": "carton", "factor_to_base": "12"})
    c.offer({"kind": "fixed_price", "price": "80"})
    cart = {"lines": [{"item_id": c.plate, "entry": {"unit_code": "carton", "quantity": "1"}}]}
    assert money(c.price(cart)["to_pay"]) == 960
    out = c.sell(cart, ("cash", "960"))
    assert money(out["invoice"]["total"]) == 960 and c.plates() == 38
    c.check()


# ------------------------------------------------------------------------- extra discount


def test_no_other_discount_unless_the_offer_allows_it(c: Offers) -> None:
    made = c.offer(percent("10"))
    own = c.cart("1", line={"discount_percent": "2"})
    assert c.cashier.fails(422, "POST", "/pos/price", own) == "offer_no_discount"
    whole = c.cart("1", bill_discount_percent="2")
    assert c.cashier.fails(422, "POST", "/pos/price", whole) == "offer_no_discount"
    assert c.refuse(422, whole, ("cash", "88.20")) == "offer_no_discount"
    # Other goods on the bill take the whole discount.
    mixed = {
        "lines": [{"item_id": c.plate, "quantity": "1"}, {"item_id": c.cup, "quantity": "3"}],
        "bill_discount_percent": "5",
    }
    seen = c.price(mixed)
    assert [money(ln["bill_discount"]) for ln in seen["lines"]] == [0, 5]
    assert money(seen["to_pay"]) == money("184.99")
    too_much = {**mixed, "bill_discount_amount": "100"}
    del too_much["bill_discount_percent"]
    assert c.cashier.fails(422, "POST", "/pos/price", too_much) == "offer_no_discount"

    body = c.body(percent("10"), allow_extra_discount=True)
    c.owner_login.ok("PUT", f"/promotions/{made['id']}", body)
    # 5% of the 90 that are left, and the limit of the cashier counts from there.
    five = c.cart("1", line={"discount_percent": "5"})
    seen = c.price(five)
    assert money(seen["to_pay"]) == money("85.50") and seen["needs_approval"] == []
    assert c.needs(c.cart("1", line={"discount_amount": "4.80"})) == ["discount", "discount"]
    invoice = c.sell(five, ("cash", "85.50"))["invoice"]
    assert money(invoice["offer_discount_total"]) == 10
    assert money(invoice["discount_total"]) == money("14.50")
    # The approval belongs to this offer: another price needs another approval.
    dear = c.cart("1", line={"discount_percent": "12"})
    approval = c.ask(dear)["id"]
    c.owner_login.ok(
        "PUT", f"/promotions/{made['id']}",
        c.body(percent("11"), allow_extra_discount=True),
    )
    assert c.refuse(409, dear, ("cash", "78.32"), approval_id=approval) == "approval_required"
    c.check()


# ------------------------------------------------------------------------- minimum price


def test_below_the_minimum_only_when_confirmed(c: Offers) -> None:
    c.minimum(c.plate, "70")
    fine = c.owner_login.ok("POST", "/promotions/check", {
        "rule": percent("30"), "applies_to": "products", "item_ids": [c.plate, c.cup],
    })
    assert (fine["product_count"], fine["below_minimum_count"]) == (2, 0)
    seen = c.owner_login.ok("POST", "/promotions/check", {
        "rule": ONE_FREE, "applies_to": "products", "item_ids": [c.plate, c.cup],
    })
    assert seen["below_minimum_count"] == 1
    row = seen["below_minimum"][0]
    assert (row["sku"], money(row["price"]), money(row["offer_price"]), money(row["min_price"])) \
        == ("PLATE", 100, 50, 70)
    assert c.owner_login.fails(409, "POST", "/promotions", c.body(ONE_FREE)) \
        == "offer_below_minimum"
    made = c.offer(ONE_FREE, confirm_below_minimum=True, allow_extra_discount=True)
    assert made["below_minimum_confirmed"] is True
    # The cashier sells it normally.
    sold = c.sell(c.cart("2"), ("cash", "100"))["invoice"]
    assert sold["below_min_price"] is False and sold["lines"][0]["below_min_price"] is False
    # A discount on top still cannot go below the minimum.
    more = c.cart("2", line={"discount_percent": "1"})
    assert c.cashier.fails(422, "POST", "/pos/price", more) == "below_min_price"
    c.refuse(422, more, ("cash", "99"))
    c.check()


def test_a_minimum_that_is_raised_later(c: Offers) -> None:
    made = c.offer(percent("20"))
    assert made["below_minimum_confirmed"] is False and c.to_pay("1") == 80
    c.minimum(c.plate, "90")
    # Nobody allowed that: the offer leaves the product out.
    seen = c.price(c.cart("1"))
    assert money(seen["to_pay"]) == 100 and seen["lines"][0]["offer_name"] is None
    url = f"/promotions/{made['id']}/active"
    c.owner_login.ok("POST", url, {"is_active": False})
    assert c.owner_login.fails(409, "POST", url, {"is_active": True}) == "offer_below_minimum"
    c.owner_login.ok("POST", url, {"is_active": True, "confirm_below_minimum": True})
    assert c.to_pay("1") == 80


def test_no_hint_for_an_offer_that_will_not_count(c: Offers) -> None:
    c.offer(ONE_FREE)
    c.minimum(c.plate, "90")
    assert c.price(c.cart("1"))["lines"][0]["offer_hint"] is None
    assert c.to_pay("2") == 200


# ------------------------------------------------------------------------------- goods back


def test_one_of_two_cups_gives_nothing_back(c: Offers) -> None:
    made = c.offer(ONE_FREE)
    sold = c.sell(c.cart("2"), ("cash", "100"))
    # What was sold counts, not the offer of today.
    c.owner_login.ok("PUT", f"/promotions/{made['id']}", c.body(percent("1")))
    seen = c.cashier.ok("POST", "/pos/returns/price", c.back(sold, "1"))
    assert money(seen["goods"]) == 0 and seen["lines"][0]["lost_offer"] == "Eid offer"
    both = c.cashier.ok("POST", "/pos/returns/price", c.back(sold, "2"))
    assert money(both["goods"]) == 100 and both["lines"][0]["lost_offer"] is None
    first = c.give(sold, "1", "0")
    assert c.plates() == 49 and c.balance(c.drawer) == 600
    c.check()
    c.give(sold, "1", "100")
    assert c.plates() == 50 and c.balance(c.drawer) == 500
    c.check()
    # The second return counted on the first one.
    url = f"/sales/returns/{first['sales_return']['id']}/reverse"
    c.manager.fails(409, "POST", url, {"reason": "Mistake"})


def test_goods_that_still_earn_the_offer_keep_it(c: Offers) -> None:
    c.offer(ONE_FREE)
    sold = c.sell(c.cart("4"), ("cash", "200"))
    assert [c.worth(sold, n) for n in ("1", "2", "3", "4")] == [0, 100, 100, 200]
    c.give(sold, "1", "0")
    c.give(sold, "1", "100")
    c.give(sold, "2", "100")
    c.check()


def test_more_pieces_more_discount(c: Offers) -> None:
    steps = [{"from_quantity": "10", "percent": "20"}]
    c.offer({"kind": "slab", "steps": steps})
    sold = c.sell(c.cart("10"), ("cash", "800"))
    # 9 plates cost 900, 8 cost 800, 7 cost 700.
    assert [c.worth(sold, n) for n in ("1", "2", "3", "10")] == [0, 0, 100, 800]
    c.give(sold, "1", "0")
    c.give(sold, "2", "100")
    c.give(sold, "7", "700")
    c.check()


def test_a_percentage_goes_back_in_equal_parts(c: Offers) -> None:
    c.offer(percent("10"))
    sold = c.sell(c.cart("3"), ("cash", "270"))
    c.give(sold, "1", "90")
    c.give(sold, "2", "180")
    c.check()


def test_one_offer_over_two_lines(c: Offers) -> None:
    c.offer(ONE_FREE)
    line = {"item_id": c.plate, "quantity": "1"}
    sold = c.sell({"lines": [line, line]}, ("cash", "100"))
    one, two = (c.back(sold, "1", line=n)["lines"][0] for n in (0, 1))
    body = {"invoice_id": sold["invoice"]["id"], "lines": [one, two]}
    seen = c.cashier.ok("POST", "/pos/returns/price", body)
    assert money(seen["goods"]) == 100
    c.take(body, refunds=c.parts(("cash", "100")))
    c.check()


def test_the_office_gives_back_the_same(c: Offers) -> None:
    c.offer(ONE_FREE)
    sold = c.sell(c.cart("4", customer_id=c.customer), ("cash", "200"))["invoice"]

    def back(qty: str, **extra: Any) -> Any:
        return c.manager.ok("POST", "/sales/returns", {
            "customer_id": c.customer, "sales_invoice_id": sold["id"], "reason": "Broken",
            "lines": [{"sales_invoice_line_id": sold["lines"][0]["id"], "quantity": qty,
                       "condition": "good_condition", **extra}],
        })

    assert money(back("1")["total_amount"]) == 0
    # A lower price was agreed: the rest does not come back with the next one.
    low = back("1", return_unit_price="60")
    assert money(low["total_amount"]) == 60
    last = back("2")
    assert money(last["total_amount"]) == 100
    c.manager.fails(409, "POST", f"/sales/returns/{low['id']}/reverse", {"reason": "Mistake"})
    c.manager.ok("POST", f"/sales/returns/{last['id']}/reverse", {"reason": "Mistake"})
    c.manager.ok("POST", f"/sales/returns/{low['id']}/reverse", {"reason": "Mistake"})
    assert money(back("3")["total_amount"]) == 200
    c.check()


def test_exchange_and_cancelling(c: Offers) -> None:
    c.offer(ONE_FREE)
    sold = c.sell(c.cart("2"), ("cash", "100"))
    # Both back, two others instead: nothing to pay.
    body = {**c.back(sold, "2"), "new_bill": c.cart("2")}
    seen = c.cashier.ok("POST", "/pos/returns/price", body)
    assert money(seen["to_pay"]) == money(seen["to_give_back"]) == 0
    out = c.take(body)
    assert money(out["sale"]["invoice"]["offer_discount_total"]) == 100
    c.check()
    other = c.sell(c.cart("2"), ("cash", "100"))
    c.cancel(other)
    assert c.balance(c.drawer) == 600
    c.check()
    row = c.owner_login.ok("GET", "/promotions")[0]
    assert row["bill_count"] == 2  # not the cancelled one


@pytest.mark.parametrize("seed", range(6))
def test_returns_in_any_order_add_up(c: Offers, seed: int) -> None:
    import random

    rng = random.Random(seed)
    rule = rng.choice([
        ONE_FREE, {"kind": "buy_get", "buy": 2, "free": 1},
        {"kind": "slab", "steps": [{"from_quantity": "3", "percent": "7"},
                                   {"from_quantity": "6", "percent": "13"}]},
    ])
    c.offer(rule, c.cup, allow_extra_discount=True)
    count = rng.randint(3, 8)
    cart = {
        "lines": [{"item_id": c.cup, "quantity": str(count)}, {"item_id": c.plate,
                                                               "quantity": "1"}],
        "bill_discount_amount": "1.37",
    }
    due = c.price(cart)["to_pay"]
    sold = c.sell(cart, ("cash", str(due)))["invoice"]
    left, given = count, D(0)
    while left:
        n = rng.randint(1, left)
        out = c.manager.ok("POST", "/sales/returns", {
            "customer_id": sold["customer_id"], "sales_invoice_id": sold["id"],
            "reason": "Broken",
            "lines": [{"sales_invoice_line_id": sold["lines"][0]["id"], "quantity": str(n),
                       "condition": "good_condition"}],
        })
        given += money(out["total_amount"])
        left -= n
        assert given <= money(sold["lines"][0]["line_total"])
    assert given == money(sold["lines"][0]["line_total"])
    c.check()


# ------------------------------------------------------------------------------------ who


def test_who_may_make_offers(c: Offers) -> None:
    made = c.offer(percent("10"), name="  Eid   sale ")
    assert made["name"] == "Eid sale"
    for person in (c.cashier, c.manager):
        assert [o["name"] for o in person.ok("GET", "/promotions")] == ["Eid sale"]
        person.fails(403, "POST", "/promotions", c.body(percent("50")))
        person.fails(403, "POST", "/promotions/check", {
            "rule": percent("5"), "applies_to": "all",
        })
        person.fails(403, "PUT", f"/promotions/{made['id']}", c.body(percent("50")))
        person.fails(403, "POST", f"/promotions/{made['id']}/active", {"is_active": False})
    Person(c, "vera", "viewer").fails(403, "GET", "/promotions")
    actions = c.db.scalars(
        text("SELECT action FROM audit_logs WHERE entity_type = 'promotion'")
    ).all()
    assert list(actions) == ["promotion.create"]


def test_a_manager_with_the_right_stays_in_the_own_branch(c: Offers) -> None:
    set_role_permissions(c.db, "branch_manager", add={"promotions:manage"})
    other = c.admin.ok("POST", "/branches", {"code": "COX", "name": "Cox's Bazar"})["id"]
    mine = str(c.db.scalar(text("SELECT id FROM branches WHERE id <> :b"), {"b": other}))
    c.manager.fails(403, "POST", "/promotions", c.body(percent("10")))
    c.manager.fails(403, "POST", "/promotions", c.body(percent("10"), branch_ids=[mine, other]))
    c.manager.ok("POST", "/promotions", c.body(percent("10"), branch_ids=[mine]))
    goods = {"rule": percent("10"), "applies_to": "products", "item_ids": [c.plate]}
    c.manager.ok("POST", "/promotions/check", {**goods, "branch_ids": [mine]})
    for where in (None, [other]):
        c.manager.fails(403, "POST", "/promotions/check", {**goods, "branch_ids": where})
    everywhere = c.offer(percent("5"), name="Everywhere")
    theirs = c.offer(percent("5"), name="Theirs", branch_ids=[other])
    c.manager.fails(403, "POST", f"/promotions/{everywhere['id']}/active", {"is_active": False})
    c.manager.fails(404, "POST", f"/promotions/{theirs['id']}/active", {"is_active": False})
    assert {o["name"] for o in c.manager.ok("GET", "/promotions")} == {"Eid offer", "Everywhere"}


def test_the_bill_cannot_bring_its_own_offer(c: Offers) -> None:
    """What the browser says about an offer counts for nothing."""
    made = c.offer(percent("10"), c.cup)
    fake = {"promotion_id": made["id"], "offer_discount_amount": "90", "offer": {"name": "x"}}
    assert c.to_pay("1", line=fake) == 100
    out = c.sell(c.cart("1", line=fake), ("cash", "100"))
    assert money(out["invoice"]["offer_discount_total"]) == 0


def test_targets_must_exist(c: Offers) -> None:
    ghost = str(uuid.uuid4())
    for extra in ({"item_ids": [ghost]}, {"item_ids": []}, {"branch_ids": [ghost]},
                  {"branch_ids": []}, {"ends_on": "2020-01-01"}, {"name": "x"}):
        c.owner_login.fails(422, "POST", "/promotions", c.body(percent("10"), **extra))
    c.owner_login.fails(404, "PUT", f"/promotions/{ghost}", c.body(percent("10")))


def test_shares_of_an_offer_add_up() -> None:
    values = [D("33.33"), D("0"), D("66.67")]
    assert sum(spread(D("49.9999"), values)) == D("49.9999")
