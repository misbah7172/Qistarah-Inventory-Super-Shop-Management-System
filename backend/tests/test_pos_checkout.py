"""Phase 42: checkout at a counter, discount limits, approvals, split payments and due bills."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text

from app.core.exceptions import AppError
from app.domain.branch_scope import BranchScope
from app.domain.pricing import business_today
from app.models.auth import User
from app.models.pos import PosApproval
from app.models.sales import CustomerPayment, SalesInvoice
from app.schemas.pos import CheckoutRequest
from app.services.pos_service import checkout, spread
from tests.cash_till import Person, Till, money, set_clock
from tests.conftest import set_role_permissions
from tests.test_concurrent_documents import actor, overlap
from tests.test_document_posting_characterization import shop

__all__ = ["actor", "shop"]  # fixtures
PASSWORD = "StrongPass123!"


class Counter(Till):
    """A cashier with the rights of the seeded role, a branch manager, and goods on the shelf."""

    def __init__(self, shop: Any) -> None:
        super().__init__(shop)
        set_role_permissions(self.db, "cashier", remove={"sales:post", "expenses:write"})
        self.manager = Person(self, "mitu", "branch_manager")
        self.owner_login = Person(self, "owner", "owner_admin")
        self.plate = shop.item("PLATE", selling_price="100")
        self.cup = shop.item("CUP", selling_price="33.33")
        po = shop.order(
            {"item_id": self.plate, "quantity_ordered": "50", "unit_cost": "60"},
            {"item_id": self.cup, "quantity_ordered": "50", "unit_cost": "20"},
        )
        shop.receive(po, {"quantity_received": "50"}, {"quantity_received": "50"})
        self.customer = shop.customer
        self.session_out = self.cashier.open("500")

    def cart(self, qty: str = "1", **extra: Any) -> dict[str, Any]:
        line = {"item_id": self.plate, "quantity": qty}
        line.update(extra.pop("line", {}))
        return {"lines": [line], **extra}

    def paid(self, cart: dict[str, Any], *parts: tuple[str, str], **extra: Any) -> dict[str, Any]:
        """The cart with payments like ("cash", "100") or ("bkash", "50", "TRX1")."""
        payments = [
            {"payment_mode_id": self.mode(p[0]), "amount": p[1],
             "reference": p[2] if len(p) > 2 else None}
            for p in parts
        ]
        return {**cart, "payments": payments, **extra}

    def sell(self, cart: dict[str, Any], *parts: Any, **extra: Any) -> Any:
        return self.cashier.ok("POST", "/pos/checkout", self.paid(cart, *parts, **extra))

    def refuse(self, status: int, cart: dict[str, Any], *parts: Any, **extra: Any) -> str:
        before = self.db.scalar(text("SELECT count(*) FROM sales_invoices"))
        out = self.cashier.fails(status, "POST", "/pos/checkout", self.paid(cart, *parts, **extra))
        assert self.db.scalar(text("SELECT count(*) FROM sales_invoices")) == before
        return out

    def ask(self, cart: dict[str, Any], who: str = "mitu", password: str = PASSWORD) -> Any:
        body = {**cart, "username": who, "password": password}
        return self.cashier.ok("POST", "/pos/approvals", body)

    def not_approved(
        self, cart: dict[str, Any], who: str = "mitu", password: str = PASSWORD, status: int = 403
    ) -> str:
        body = {**cart, "username": who, "password": password}
        out = self.cashier.fails(status, "POST", "/pos/approvals", body)
        assert self.db.scalar(select(PosApproval.id)) is None
        return out

    def needs(self, cart: dict[str, Any]) -> list[str]:
        return [n["kind"] for n in self.cashier.ok("POST", "/pos/price", cart)["needs_approval"]]


@pytest.fixture()
def c(shop: Any, monkeypatch: pytest.MonkeyPatch) -> Counter:
    set_clock(monkeypatch, business_today(), "12:00")
    return Counter(shop)


def test_spread_adds_up() -> None:
    def d(*values: str) -> list[Decimal]:
        return [Decimal(v) for v in values]

    assert spread(Decimal("10"), d("5", "5", "5")) == d("3.3334", "3.3333", "3.3333")
    assert spread(Decimal("0"), d("1", "2")) == d("0", "0")
    assert spread(Decimal("5"), d("0", "0")) == d("0", "0")
    values = d("0.0001", "99.9999", "33.3333", "0")
    for cents in range(1, 13334, 97):
        amount = Decimal(cents) / 100
        shares = spread(min(amount, sum(values, Decimal(0))), values)
        assert sum(shares) == min(amount, sum(values, Decimal(0)))
        assert all(0 <= s <= v for s, v in zip(shares, values, strict=True))


def test_cashier_sells_for_cash(c: Counter) -> None:
    out = c.sell(c.cart("2"), ("cash", "200"), cash_tendered="500")
    assert money(out["change_due"]) == 300 and money(out["due_amount"]) == 0
    assert out["invoice"]["status"] == "paid" and out["approved_by_name"] is None
    assert c.balance(c.drawer) == 700
    assert c.shop.stock(c.plate)[0] == "48.0000"
    c.check()
    # The counter only: the cashier still cannot post any other invoice.
    c.cashier.fails(403, "POST", "/sales/quick-sale", Person.sale(c.cashier, "100"))
    # Cost prices stay hidden.
    assert "60.0000" not in str(out)


def test_who_may_sell(c: Counter) -> None:
    c.cashier.close(c.session_out, "500")
    assert c.refuse(409, c.cart(), ("cash", "100")) == "drawer_closed"
    assert c.cashier.fails(409, "POST", "/pos/price", c.cart()) == "drawer_closed"
    viewer = Person(c, "vera", "viewer")
    for path in ("price", "approvals", "checkout"):
        viewer.fails(403, "POST", f"/pos/{path}", c.cart())
    res = c.cashier.http.post("/api/pos/checkout", json=c.paid(c.cart(), ("cash", "100")))
    assert res.status_code == 422 and "Idempotency-Key" in res.text


def test_repeated_request_books_once(c: Counter) -> None:
    body = c.paid(c.cart(), ("cash", "100"))
    first = c.cashier.ok("POST", "/pos/checkout", body, key="same")
    assert c.cashier.ok("POST", "/pos/checkout", body, key="same") == first
    assert c.db.scalar(text("SELECT count(*) FROM sales_invoices")) == 1
    other = c.paid(c.cart("2"), ("cash", "200"))
    c.cashier.fails(409, "POST", "/pos/checkout", other, key="same")


def test_split_payment(c: Counter) -> None:
    wallet = c.wallet()  # charge 1.85%
    cart = c.cart("3")
    out = c.sell(cart, ("cash", "100"), ("bkash", "200", "trx 1"), cash_tendered="100")
    assert [money(p["total_amount"]) for p in out["payments"]] == [100, 200]
    assert out["invoice"]["status"] == "paid"
    assert c.balance(c.drawer) == 600 and c.balance(wallet) == money("196.30")
    c.check()
    # The same transaction id again, also inside one bill: nothing is saved.
    c.refuse(409, cart, ("cash", "100"), ("bkash", "200", "TRX1"))
    c.refuse(409, cart, ("bkash", "100", "T2"), ("bkash", "200", "T2"))
    c.refuse(422, cart, ("cash", "100"), ("cash", "200"))
    c.refuse(422, cart, ("bkash", "300"))  # no transaction id
    c.refuse(422, cart, ("cash", "300"), cash_tendered="299")
    for amount in ("299.99", "300.01"):
        assert c.refuse(409, cart, ("cash", amount)) == "total_changed"
    c.refuse(422, cart, ("cash", "-1"), ("bkash", "301", "T3"))
    c.check()


def test_price_comes_from_the_list(c: Counter) -> None:
    cheap = c.cart(line={"unit_price": "1"})
    assert c.cashier.fails(403, "POST", "/pos/price", cheap) == "price_change"
    assert c.refuse(403, cheap, ("cash", "1")) == "price_change"
    c.admin.ok("POST", f"/items/{c.plate}/units", {"unit_code": "carton", "factor_to_base": "12"})

    def carton(**price: str) -> dict[str, Any]:
        entry = {"unit_code": "carton", "quantity": "1", **price}
        return {"lines": [{"item_id": c.plate, "entry": entry}]}

    unit = carton(unit_price="1")
    assert c.cashier.fails(403, "POST", "/pos/price", unit) == "price_change"
    set_role_permissions(c.db, "cashier", add={"sales:price_override"})
    out = c.sell(c.cart(line={"unit_price": "90"}), ("cash", "90"))
    assert money(out["invoice"]["total"]) == 90
    out = c.sell(carton(unit_price="1100"), ("cash", "1100"))
    assert money(out["invoice"]["total"]) == 1100
    assert money(c.sell(carton(), ("cash", "1200"))["invoice"]["total"]) == 1200
    c.check()


def test_discount_on_the_whole_bill_reaches_every_line(c: Counter) -> None:
    cart = {
        "lines": [
            {"item_id": c.plate, "quantity": "1", "discount_percent": "2"},
            {"item_id": c.cup, "quantity": "3"},
        ],
        "bill_discount_amount": "3",
    }
    priced = c.cashier.ok("POST", "/pos/price", cart)
    assert priced["needs_approval"] == [] and money(priced["to_pay"]) == money("194.99")
    out = c.sell(cart, ("cash", "194.99"))["invoice"]
    assert money(out["subtotal"]) == money("199.99")
    assert money(out["discount_total"]) == 5 and money(out["bill_discount_total"]) == 3
    parts = [money(ln["bill_discount_amount"]) for ln in out["lines"]]
    assert sum(parts) == 3 and parts[0] == money("1.4849")
    assert money(out["lines"][0]["discount_amount"]) == money("3.4849")
    assert sum(money(ln["line_total"]) for ln in out["lines"]) == money("194.99")
    c.check()
    # A return pays back the real price of that line, and everything together the whole bill.
    back = c.admin.ok("POST", "/sales/returns", {
        "customer_id": out["customer_id"], "sales_invoice_id": out["id"], "reason": "Broken",
        "lines": [
            {"sales_invoice_line_id": out["lines"][0]["id"], "quantity": "1"},
            {"sales_invoice_line_id": out["lines"][1]["id"], "quantity": "3"},
        ],
    })
    assert money(back["total_amount"]) == money("194.99")
    c.check()


def test_discount_limits(c: Counter) -> None:
    def line(pct: str) -> dict[str, Any]:
        return c.cart("10", line={"discount_percent": pct})

    assert c.needs(line("5")) == [] and c.needs(c.cart("10", bill_discount_percent="5")) == []
    assert c.needs(line("5.1")) == ["discount", "discount"]  # the line and the whole bill
    assert c.needs(c.cart("10", bill_discount_amount="51")) == ["discount"]
    # Line and bill discounts count together: 5% and then 3% is more than 5%.
    both = c.cart("10", line={"discount_percent": "5"}, bill_discount_percent="3")
    assert c.needs(both) == ["discount"]
    # One product far below, hidden in a big bill.
    hidden = {"lines": [
        {"item_id": c.plate, "quantity": "20"},
        {"item_id": c.cup, "quantity": "1", "discount_percent": "50"},
    ]}
    assert c.needs(hidden) == ["discount"]
    # 5% of 33.33 is 1.6665: what a cashier types as 1.67 is only rounding.
    assert c.needs({"lines": [
        {"item_id": c.cup, "quantity": "1", "discount_amount": "1.67"}
    ]}) == []
    assert c.refuse(409, both, ("cash", "921.50")) == "approval_required"
    c.db.execute(text("UPDATE roles SET max_discount_amount = 20 WHERE code = 'cashier'"))
    c.db.commit()
    assert c.needs(c.cart("10", bill_discount_amount="20")) == []
    assert c.needs(c.cart("10", bill_discount_amount="20.01")) == ["discount"]
    c.cashier.fails(422, "POST", "/pos/price", c.cart(bill_discount_amount="100.01"))
    c.cashier.fails(422, "POST", "/pos/price", c.cart(bill_discount_percent="101"))
    c.cashier.fails(
        422, "POST", "/pos/price", c.cart(bill_discount_percent="1", bill_discount_amount="1")
    )
    free = c.cart(bill_discount_percent="100")
    c.refuse(422, free)


def test_manager_approves_a_discount(c: Counter) -> None:
    cart = c.cart("10", bill_discount_percent="10")
    got = c.ask(cart)
    assert got["approved_by_name"] == "Mitu"
    # It counts for this bill only, whatever is changed.
    for other in (
        c.cart("9", bill_discount_percent="10"),
        c.cart("10", bill_discount_percent="10.5"),
        c.cart("10", line={"discount_percent": "10"}),
        {**cart, "customer_id": c.customer},
    ):
        total = c.cashier.ok("POST", "/pos/price", other)["to_pay"]
        code = c.refuse(409, other, ("cash", total), approval_id=got["id"])
        assert code == "approval_required"
    out = c.sell(cart, ("cash", "900"), approval_id=got["id"])
    assert out["approved_by_name"] == "Mitu" and money(out["invoice"]["total"]) == 900
    used = c.db.get(PosApproval, uuid.UUID(got["id"]))
    assert used is not None and str(used.invoice_id) == out["invoice"]["id"]
    # And once.
    assert c.refuse(409, cart, ("cash", "900"), approval_id=got["id"]) == "approval_required"
    logged = c.db.execute(text(
        "SELECT action, details FROM audit_logs WHERE action LIKE 'pos.%' ORDER BY created_at"
    )).all()
    assert [row.action for row in logged] == ["pos.approve", "pos.checkout"]
    assert logged[0].details["requested_by"] == "rina"
    assert logged[1].details["approved_by"] == "mitu"
    assert PASSWORD not in str(logged)
    c.check()


def test_who_may_approve(c: Counter, monkeypatch: pytest.MonkeyPatch) -> None:
    ten, twenty = (c.cart(bill_discount_percent=p) for p in ("10", "20"))
    assert c.not_approved(ten, password="wrong") == "approver_credentials"
    assert c.not_approved(ten, who="nobody") == "approver_credentials"
    assert c.not_approved(ten, who="rina") == "approver_refused"
    Person(c, "karim", "cashier")
    assert c.not_approved(ten, who="karim") == "approver_refused"
    assert c.not_approved(twenty) == "approver_refused" and "Ask the owner" in c.message
    assert c.not_approved(c.cart(), status=409) == "no_approval_needed"
    # The cashier is still signed in after all that; the manager never was.
    c.cashier.ok("GET", "/auth/me")
    got = c.ask(twenty, who="owner")
    # A manager who lost the right in the meantime.
    c.db.execute(text("UPDATE users SET is_active = false WHERE username = 'owner'"))
    c.db.commit()
    c.refuse(403, twenty, ("cash", "80"), approval_id=got["id"])
    c.db.execute(text("UPDATE users SET is_active = true WHERE username = 'owner'"))
    c.db.commit()
    c.db.execute(
        text("UPDATE pos_approvals SET expires_at = :t"),
        {"t": datetime.now(UTC) - timedelta(seconds=1)},
    )
    c.db.commit()
    assert c.refuse(409, twenty, ("cash", "80"), approval_id=got["id"]) == "approval_required"


def test_manager_of_another_branch_cannot_approve(c: Counter) -> None:
    branch = c.admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})
    c.db.execute(text("DELETE FROM user_branches WHERE user_id = :u"), {"u": c.manager.user_id})
    c.db.execute(
        text("INSERT INTO user_branches (user_id, branch_id, is_default) VALUES (:u, :b, true)"),
        {"u": c.manager.user_id, "b": branch["id"]},
    )
    c.db.commit()
    assert c.not_approved(c.cart(bill_discount_percent="10")) == "approver_refused"


def test_wrong_passwords_are_limited(c: Counter) -> None:
    body = {**c.cart(bill_discount_percent="10"), "username": "mitu", "password": "x"}
    codes = [c.cashier.send("POST", "/pos/approvals", body).status_code for _ in range(12)]
    assert codes[0] == 403 and codes[-1] == 429 and set(codes) == {403, 429}


def test_approval_of_another_cashier_does_not_count(c: Counter) -> None:
    cart = c.cart(bill_discount_percent="10")
    got = c.ask(cart)
    second = c.admin.ok("POST", "/counters", {"code": "c2", "name": "Back", "default_float": "0"})
    other = Person(c, "karim", "cashier")
    other.open("0", second["id"])
    body = c.paid(cart, ("cash", "90"), approval_id=got["id"])
    assert other.fails(409, "POST", "/pos/checkout", body) == "approval_required"


def test_due_bill(c: Counter) -> None:
    # Never for a walk-in customer, not even by hand.
    assert c.refuse(422, c.cart(due_amount="100")) == "due_needs_customer"
    c.sell(c.cart(), ("cash", "100"))
    walk_in = c.db.scalar(text("SELECT id FROM recipients WHERE name = 'Walk-in Customer'"))
    assert walk_in is not None
    by_id = c.cart(due_amount="100", customer_id=str(walk_in))
    assert c.refuse(422, by_id) == "due_needs_customer"

    c.db.execute(
        text("UPDATE recipients SET payment_terms_days = 7, credit_limit = 250 WHERE id = :i"),
        {"i": c.customer},
    )
    c.db.commit()
    cart = c.cart("3", due_amount="200", customer_id=c.customer)
    assert c.needs(cart) == ["due"]
    assert c.refuse(409, cart, ("cash", "100")) == "approval_required"
    got = c.ask(cart)
    # Another split is another bill.
    more = {**cart, "due_amount": "250"}
    assert c.refuse(409, more, ("cash", "50"), approval_id=got["id"]) == "approval_required"
    out = c.sell(cart, ("cash", "100"), approval_id=got["id"])
    inv = c.db.get(SalesInvoice, uuid.UUID(out["invoice"]["id"]))
    assert inv is not None and inv.status == "partially_paid" and inv.amount_paid == 100
    assert inv.due_date - inv.invoice_date == timedelta(days=7)
    c.check()
    # 200 is open, the limit is 250: what is paid now does not count, what is due does.
    c.sell(c.cart("9", customer_id=c.customer), ("cash", "900"))
    too_much = c.cart(due_amount="51", customer_id=c.customer)
    got = c.ask(too_much)
    c.refuse(409, too_much, ("cash", "49"), approval_id=got["id"])
    assert "credit limit" in c.message
    c.refuse(409, c.cart(due_amount="101", customer_id=c.customer))
    c.check()


def test_manager_sells_on_credit_alone(c: Counter) -> None:
    second = c.admin.ok("POST", "/counters", {"code": "c2", "name": "Back", "default_float": "0"})
    c.manager.open("0", second["id"])
    cart = c.cart(due_amount="85", customer_id=c.customer, bill_discount_percent="15")
    out = c.manager.ok("POST", "/pos/checkout", c.paid(cart))
    assert out["payments"] == [] and out["invoice"]["status"] == "posted"
    too_much = c.cart(bill_discount_percent="16")
    body = c.paid(too_much, ("cash", "84"))
    assert c.manager.fails(409, "POST", "/pos/checkout", body) == "approval_required"
    asked = {**too_much, "username": "owner", "password": PASSWORD}
    got = c.manager.ok("POST", "/pos/approvals", asked)
    c.manager.ok("POST", "/pos/checkout", {**body, "approval_id": got["id"]})
    c.check()


def test_rest_of_a_cent_goes_to_the_last_payment(c: Counter) -> None:
    c.db.execute(text("UPDATE item_prices SET price = 41.041 WHERE price = 100"))
    c.db.commit()
    c.wallet()
    out = c.sell(c.cart(), ("cash", "20"), ("bkash", "21.04", "R1"))
    assert money(out["to_pay"]) == money("41.04") and out["invoice"]["status"] == "paid"
    due = c.cart(due_amount="21.04", customer_id=c.customer)
    out = c.sell(due, ("cash", "20"), approval_id=c.ask(due)["id"])
    inv = out["invoice"]
    assert money(inv["total"]) - money(inv["amount_paid"]) == money("21.04")
    c.check()


def test_below_minimum_price_is_never_approved_at_the_counter(c: Counter) -> None:
    c.db.execute(text("UPDATE item_prices SET min_price = 95 WHERE item_id = :i"), {"i": c.plate})
    c.db.commit()
    cart = c.cart(bill_discount_percent="10")
    assert c.cashier.fails(422, "POST", "/pos/price", cart) == "below_min_price"
    assert c.not_approved(cart, status=422) == "below_min_price"
    assert c.refuse(422, cart, ("cash", "90")) == "below_min_price"
    forced = {**cart, "allow_min_price_override": True, "min_price_override_reason": "Please"}
    got = c.ask(forced)
    c.refuse(403, forced, ("cash", "90"), approval_id=got["id"])


def test_one_approval_pays_one_bill_at_the_same_time(c: Counter, test_engine: Any) -> None:
    cart = c.cart(bill_discount_percent="10")
    got = c.ask(cart)
    body = CheckoutRequest.model_validate(c.paid(cart, ("cash", "90"), approval_id=got["id"]))
    user_id, branch = c.cashier.user_id, uuid.UUID(c.branch())
    c.db.close()

    def sell(key: str) -> Any:
        def run(db: Any) -> Any:
            user = db.get(User, user_id)
            assert user is not None
            return checkout(
                db, body, actor=user, scope=BranchScope.single(branch), idempotency_key=key
            )

        return run

    results = overlap(test_engine, sell("a"), sell("b"))
    failed = [r for r in results if isinstance(r, Exception)]
    assert len(failed) == 1 and isinstance(failed[0], AppError), results
    assert failed[0].status_code == 409
    assert c.db.scalar(text("SELECT count(*) FROM customer_payments")) == 1
    c.check()


def test_last_piece_is_sold_once(c: Counter) -> None:
    c.sell(c.cart("50"), ("cash", "5000"))
    c.refuse(409, c.cart(), ("cash", "100"))
    assert c.db.scalar(select(CustomerPayment.id).offset(1)) is None
    c.check()
