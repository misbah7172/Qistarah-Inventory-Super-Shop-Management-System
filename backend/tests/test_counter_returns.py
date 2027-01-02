"""Phase 45: goods back at the counter, exchange, customer credit, refunds, cancelling a bill."""

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text

from app.domain.branch_scope import BranchScope
from app.domain.pricing import business_today
from app.models.auth import User
from app.schemas.pos import CancelBillRequest, CheckoutRequest, CounterReturnRequest
from app.services.pos_return_service import cancel_bill, take_back
from app.services.pos_service import checkout
from tests.cash_till import Person, money, set_clock
from tests.conftest import set_role_permissions
from tests.test_concurrent_documents import actor, overlap
from tests.test_document_posting_characterization import shop
from tests.test_pos_checkout import PASSWORD, Counter

__all__ = ["actor", "shop"]  # fixtures


class Returns(Counter):
    """Counter with helpers for goods that come back."""

    def bill(self, qty: str = "2", *parts: Any, **cart: Any) -> Any:
        """A paid bill of today: plates at 100."""
        return self.sell(self.cart(qty, **cart), *(parts or [("cash", str(int(qty) * 100))]))

    def back(
        self, bill: Any, qty: str = "1", *, line: int = 0, condition: str = "good_condition",
        **extra: Any,
    ) -> dict[str, Any]:
        invoice = bill["invoice"]
        return {
            "invoice_id": invoice["id"],
            "lines": [
                {
                    "sales_invoice_line_id": invoice["lines"][line]["id"],
                    "quantity": qty,
                    "condition": condition,
                }
            ],
            **extra,
        }

    def parts(self, *parts: tuple[str, ...]) -> list[dict[str, Any]]:
        return [
            {"payment_mode_id": self.mode(p[0]), "amount": p[1],
             "reference": p[2] if len(p) > 2 else None}
            for p in parts
        ]

    def allow(self, body: dict[str, Any], who: str = "mitu", by: Person | None = None) -> str:
        out = (by or self.cashier).ok(
            "POST", "/pos/returns/approvals", {**body, "username": who, "password": PASSWORD}
        )
        return str(out["id"])

    def take(self, body: dict[str, Any], who: str | None = "mitu", **extra: Any) -> Any:
        if who is not None:
            extra["approval_id"] = self.allow(body, who)
        return self.cashier.ok("POST", "/pos/returns", {**body, "reason": "Too small", **extra})

    def not_taken(
        self, status: int, body: dict[str, Any], *, by: Person | None = None, **extra: Any
    ) -> str:
        before = self.counts()
        out = (by or self.cashier).fails(
            status, "POST", "/pos/returns", {**body, "reason": "Too small", **extra}
        )
        assert self.counts() == before
        return out

    def counts(self) -> Any:
        return self.db.execute(
            text(
                "SELECT (SELECT count(*) FROM sales_returns), (SELECT count(*) FROM "
                "customer_refunds), (SELECT count(*) FROM sales_invoices), "
                "(SELECT count(*) FROM journal_entries), (SELECT count(*) FROM customer_payments)"
            )
        ).one()

    def credit(self) -> Decimal:
        url = f"/pos/customers/{self.customer}/credit"
        return money(self.cashier.ok("GET", url)["available"])

    def plates(self) -> Decimal:
        return Decimal(self.shop.stock(self.plate)[0])

    def cancel(self, bill: Any, who: str | None = "mitu", by: Person | None = None) -> Any:
        person, url = by or self.cashier, f"/pos/bills/{bill['invoice']['id']}"
        body: dict[str, Any] = {"reason": "Wrong goods"}
        if who is not None:
            sign = {"username": who, "password": PASSWORD}
            body["approval_id"] = person.ok("POST", f"{url}/cancel-approval", sign)["id"]
        return person.ok("POST", f"{url}/cancel", body)


@pytest.fixture()
def c(shop: Any, monkeypatch: pytest.MonkeyPatch) -> Returns:
    set_clock(monkeypatch, business_today(), "12:00")
    return Returns(shop)


# ---------------------------------------------------------------------------------- return


def test_money_back_from_the_drawer(c: Returns) -> None:
    sold = c.bill("2")
    body = c.back(sold)
    seen = c.cashier.ok("POST", "/pos/returns/price", body)
    assert money(seen["to_give_back"]) == 100 and money(seen["to_pay"]) == 0
    assert [n["kind"] for n in seen["needs_approval"]] == ["return"]
    assert seen["may_keep_credit"] is False

    out = c.take(body, refunds=c.parts(("cash", "100")))
    ret, refund = out["sales_return"], out["refunds"][0]
    assert out["approved_by_name"] and money(out["given_back"]) == 100
    assert money(ret["credit_used"]) == 100 and money(ret["credit_left"]) == 0
    assert c.lines(refund["journal_entry_id"]) == {"1100": 100, "1000-HO-C1": -100}
    assert c.balance(c.drawer) == 600 and c.plates() == 49
    # No cost price for the cashier.
    assert ret["total_cogs_restored"] is None and "60.0000" not in str(out)
    c.check()
    # The drawer expects exactly this cash, and the day shows the refund.
    day = c.manager.ok("GET", f"/branch-days/{business_today()}")
    cash = next(m for m in day["methods"] if m["payment_mode_id"] == c.mode("cash"))
    assert money(cash["amount"]) == 200 and money(cash["refunded"]) == 100
    done = c.cashier.close(c.session_out, "600")
    assert money(done["difference"]) == 0


def test_the_price_that_was_paid(c: Returns) -> None:
    cart = c.cart("3", bill_discount_amount="10")
    sold = c.sell(cart, ("cash", "290"))
    first = c.take(c.back(sold, "1"), refunds=c.parts(("cash", "96.67")))
    second = c.take(c.back(sold, "2"), refunds=c.parts(("cash", "193.33")))
    total = money(first["sales_return"]["total_amount"])
    assert total + money(second["sales_return"]["total_amount"]) == 290
    assert abs(c.balance(c.drawer) - 500) <= Decimal("0.01")
    c.check()
    # Nothing is left to bring back, and a price cannot be typed.
    c.cashier.fails(409, "POST", "/pos/returns/price", c.back(sold, "1"))
    typed = c.back(c.bill("1"))
    typed["lines"][0]["return_unit_price"] = "500"
    c.cashier.fails(422, "POST", "/pos/returns/price", typed)


def test_damaged_goods_do_not_go_on_the_shelf(c: Returns) -> None:
    sold = c.bill("2")
    out = c.take(c.back(sold, condition="damaged"), refunds=c.parts(("cash", "100")))
    assert c.plates() == 48
    booked = c.lines(out["sales_return"]["journal_entry_id"])
    assert booked["5100"] == 60 and "1200" not in booked
    c.check()


def test_a_manager_must_approve(c: Returns) -> None:
    sold = c.bill("2")
    body, cash = c.back(sold), c.parts(("cash", "100"))
    assert c.not_taken(409, body, refunds=cash) == "approval_required"
    other = Person(c, "karim", "cashier")
    sign = {"username": "karim", "password": PASSWORD}
    assert c.cashier.fails(
        403, "POST", "/pos/returns/approvals", {**body, **sign}
    ) == "approver_refused"
    approval = c.allow(body)
    # Of other goods, in another condition, or of somebody else: refused.
    more = c.back(sold, "2")
    assert c.not_taken(
        409, more, refunds=c.parts(("cash", "200")), approval_id=approval
    ) == "approval_required"
    worse = c.back(sold, condition="damaged")
    assert c.not_taken(409, worse, refunds=cash, approval_id=approval) == "approval_required"
    c.cashier.ok("POST", "/pos/returns", {
        **body, "reason": "Too small", "refunds": cash, "approval_id": approval,
    })
    # Used once.
    assert c.not_taken(409, body, refunds=cash, approval_id=approval) == "approval_required"
    # Without a drawer of their own nobody takes goods back.
    assert other.fails(409, "POST", "/pos/returns/price", body) == "drawer_closed"
    viewer = Person(c, "vera", "viewer")
    for url in ("/pos/returns/price", "/pos/returns", "/pos/returns/approvals"):
        viewer.fails(403, "POST", url, body)
    viewer.fails(403, "GET", "/pos/bills")


def test_a_manager_at_the_counter_needs_nobody(c: Returns) -> None:
    sold = c.bill("2")
    c.cashier.close(c.session_out, "700")
    c.manager.open("500")
    body = {**c.back(sold), "reason": "Broken", "refunds": c.parts(("cash", "100"))}
    out = c.manager.ok("POST", "/pos/returns", body)
    assert out["approved_by_name"] is None
    c.check()


def test_the_last_day(c: Returns, monkeypatch: pytest.MonkeyPatch) -> None:
    sold = c.bill("3")
    c.cashier.close(c.session_out, "800")
    bill = f"/pos/bills/{sold['invoice']['id']}"
    later = business_today() + timedelta(days=7)
    set_clock(monkeypatch, later, "12:00")
    c.cashier.open("500")
    assert c.cashier.ok("GET", bill)["is_late"] is False
    c.take(c.back(sold), refunds=c.parts(("cash", "100")))
    c.admin.ok("PUT", "/settings/return-days", {"return_days": 6})
    assert c.cashier.ok("GET", bill)["is_late"] is True
    body, cash = c.back(sold), c.parts(("cash", "100"))
    sign = {"username": "mitu", "password": PASSWORD}
    c.cashier.fails(403, "POST", "/pos/returns/approvals", {**body, **sign})
    assert "ask the owner" in c.message.lower()
    c.take(body, "owner", refunds=cash)
    # The office page keeps the same rule.
    office = {
        "customer_id": sold["invoice"]["customer_id"],
        "sales_invoice_id": sold["invoice"]["id"], "reason": "Late",
        "lines": body["lines"],
    }
    assert c.manager.fails(403, "POST", "/sales/returns", office) == "return_late"
    c.admin.ok("PUT", "/settings/return-days", {"return_days": None})
    assert c.cashier.ok("GET", bill)["is_late"] is False
    c.manager.ok("POST", "/sales/returns", office)
    c.manager.fails(403, "PUT", "/settings/return-days", {"return_days": 3})
    c.admin.fails(422, "PUT", "/settings/return-days", {"return_days": -1})
    c.check()


def test_back_by_bkash_and_cash(c: Returns) -> None:
    wallet = c.wallet()
    sold = c.bill("3", ("cash", "300"))
    body = c.back(sold, "3")
    assert c.not_taken(422, body, refunds=c.parts(("bkash", "300")),
                       approval_id=c.allow(body))  # no transaction id
    out = c.take(body, refunds=c.parts(("cash", "100"), ("bkash", "200", "R 1")))
    # The full amount leaves the wallet, without the charge for receiving money.
    assert c.balance(wallet) == -200 and c.balance(c.drawer) == 700
    assert len(out["refunds"]) == 2
    c.check()
    again = c.back(c.bill("1"))
    assert c.not_taken(
        409, again, refunds=c.parts(("bkash", "100", "r1")), approval_id=c.allow(again)
    ) == "txn_ref_used"


def test_the_drawer_cannot_give_what_it_does_not_have(c: Returns) -> None:
    c.wallet()
    sold = c.bill("9", ("bkash", "900", "B1"))
    body = c.back(sold, "9")
    assert c.not_taken(
        409, body, refunds=c.parts(("cash", "900")), approval_id=c.allow(body)
    ) == "drawer_short"
    # Amounts that do not fit.
    for refunds in (c.parts(("cash", "100")), c.parts(("cash", "901")), []):
        assert c.not_taken(409, body, refunds=refunds) == "total_changed"


def test_goods_of_a_due_bill_lower_the_debt(c: Returns) -> None:
    cart = c.cart("3", customer_id=c.customer, due_amount="250")
    sold = c.sell(cart, ("cash", "50"), approval_id=c.ask(cart)["id"])
    body = c.back(sold, "1")
    seen = c.cashier.ok("POST", "/pos/returns/price", body)
    assert money(seen["settles_due"]) == 100 and money(seen["to_give_back"]) == 0
    c.take(body)
    seen = c.cashier.ok("POST", "/pos/returns/price", c.back(sold, "2"))
    assert money(seen["settles_due"]) == 150 and money(seen["to_give_back"]) == 50
    c.take(c.back(sold, "2"), refunds=c.parts(("cash", "50")))
    assert c.balance(c.account("1100")) == 0
    c.check()


def test_repeated_request_books_once(c: Returns) -> None:
    sold = c.bill("2")
    body = c.back(sold)
    full = {**body, "reason": "Too small", "refunds": c.parts(("cash", "100")),
            "approval_id": c.allow(body)}
    first = c.cashier.ok("POST", "/pos/returns", full, key="same")
    before = c.counts()
    assert c.cashier.ok("POST", "/pos/returns", full, key="same") == first
    assert c.counts() == before
    res = c.cashier.http.post("/api/pos/returns", json=full)
    assert res.status_code == 422 and "Idempotency-Key" in res.text


# ---------------------------------------------------------------------------------- credit


def test_credit_for_a_later_bill(c: Returns) -> None:
    sold = c.bill("3", customer_id=c.customer)
    body = c.back(sold, "3")
    out = c.take(body, keep_credit="300")
    assert money(out["sales_return"]["credit_left"]) == 300 and c.credit() == 300
    c.check()
    new = c.cart("2", customer_id=c.customer)
    bill = c.sell(new, ("cash", "50"), credit_amount="150")
    assert bill["invoice"]["status"] == "paid" and money(bill["credit_used"]) == 150
    assert money(bill["invoice"]["amount_credited"]) == 150 and c.credit() == 150
    c.check()
    # Not more than there is, not for a walk-in, and the amounts must fit.
    assert c.refuse(409, new, ("cash", "40"), credit_amount="160") == "credit_changed"
    c.refuse(422, c.cart("1"), ("cash", "50"), credit_amount="50")
    assert c.refuse(409, new, ("cash", "60"), credit_amount="150") == "total_changed"
    one = c.sell(c.cart("1", customer_id=c.customer), credit_amount="100")
    assert one["payments"] == [] and one["invoice"]["status"] == "paid" and c.credit() == 50
    c.check()
    # Goods of a bill that credit paid for come back too.
    c.take(c.back(one), refunds=c.parts(("cash", "100")))
    c.check()
    # A walk-in customer cannot keep credit.
    walk_in = c.back(c.bill("1"))
    c.not_taken(422, walk_in, keep_credit="100", approval_id=c.allow(walk_in))


def test_credit_counts_for_the_credit_limit(c: Returns) -> None:
    c.take(c.back(c.bill("1", customer_id=c.customer)), keep_credit="100")
    c.db.execute(text("UPDATE recipients SET credit_limit = 50 WHERE id = :i"), {"i": c.customer})
    c.db.commit()
    cart = c.cart("2", customer_id=c.customer, due_amount="100")
    approval = c.ask(cart)["id"]
    c.refuse(409, cart, credit_amount="100", approval_id=approval)
    assert "credit limit" in c.message
    cart = c.cart("2", customer_id=c.customer, due_amount="50")
    c.sell(cart, ("cash", "50"), credit_amount="100", approval_id=c.ask(cart)["id"])
    c.check()


def test_the_office_pays_credit_out_and_back(c: Returns) -> None:
    out = c.take(c.back(c.bill("1", customer_id=c.customer)), keep_credit="100")
    ret = out["sales_return"]
    url = f"/sales/returns/{ret['id']}"
    body = {"payment_mode_id": c.mode("cash"), "amount": "60"}
    c.cashier.fails(403, "POST", f"{url}/refund", body)
    c.manager.fails(409, "POST", f"{url}/refund", {**body, "amount": "100.01"})
    safe = c.balance(c.safe)
    paid = c.manager.ok("POST", f"{url}/refund", body)  # no drawer: from the safe
    assert c.balance(c.safe) == safe - 60 and money(paid["credit_left"]) == 40
    assert c.credit() == 40
    c.check()
    c.manager.fails(409, "POST", f"{url}/reverse", {"reason": "Mistake"})
    undo = f"/sales/refunds/{paid['refunds'][0]['id']}/reverse"
    c.cashier.fails(403, "POST", undo, {"reason": "Mistake"})
    assert money(c.manager.ok("POST", undo, {"reason": "Mistake"})["credit_left"]) == 100
    c.manager.fails(409, "POST", undo, {"reason": "Mistake"})
    assert c.balance(c.safe) == safe
    c.manager.ok("POST", f"{url}/reverse", {"reason": "Mistake"})
    assert c.credit() == 0
    c.check()


# -------------------------------------------------------------------------------- exchange


def test_exchange_for_something_dearer(c: Returns) -> None:
    sold = c.bill("1")
    body = c.back(sold, new_bill={"lines": [{"item_id": c.cup, "quantity": "4"}]})
    seen = c.cashier.ok("POST", "/pos/returns/price", body)
    assert money(seen["new_bill"]["to_pay"]) == money("133.32")
    assert money(seen["to_pay"]) == money("33.32") and money(seen["to_give_back"]) == 0
    out = c.take(body, payments=c.parts(("cash", "33.32")), cash_tendered="50")
    sale = out["sale"]
    assert sale["invoice"]["status"] == "paid" and money(sale["credit_used"]) == 100
    assert money(sale["change_due"]) == money("16.68") and sale["approved_by_name"]
    assert out["sales_return"]["exchange_invoice_number"] == sale["invoice"]["invoice_number"]
    assert c.balance(c.drawer) == money("633.32") and c.plates() == 50
    c.check()
    # Neither side can be undone alone; the goods simply come back.
    c.manager.fails(
        409, "POST", f"/sales/returns/{out['sales_return']['id']}/reverse", {"reason": "No no"}
    )
    problem = c.cashier.ok("GET", f"/pos/bills/{sale['invoice']['id']}")["cancel_problem"]
    assert "exchange" in problem
    c.take(c.back(sale, "4"), refunds=c.parts(("cash", "133.32")))
    c.check()


def test_exchange_for_something_cheaper(c: Returns) -> None:
    sold = c.bill("2")
    new = {"lines": [{"item_id": c.cup, "quantity": "1"}]}
    body = c.back(sold, "1", new_bill=new)
    assert c.not_taken(409, body, payments=c.parts(("cash", "1"))) == "total_changed"
    out = c.take(body, refunds=c.parts(("cash", "66.67")))
    assert out["sale"]["payments"] == [] and out["sale"]["invoice"]["status"] == "paid"
    assert c.balance(c.drawer) == money("633.33")
    c.check()
    # The same goods in exchange: no money at all.
    even = c.back(sold, "1", condition="defective")
    even["new_bill"] = {"lines": [{"item_id": c.plate, "quantity": "1"}]}
    c.take(even)
    assert c.plates() == 48
    c.check()


def test_discount_on_the_new_goods(c: Returns) -> None:
    sold = c.bill("1")
    new = {"lines": [{"item_id": c.plate, "quantity": "2"}], "bill_discount_percent": "20"}
    body = c.back(sold, new_bill=new)
    seen = c.cashier.ok("POST", "/pos/returns/price", body)
    assert [n["kind"] for n in seen["needs_approval"]] == ["return", "discount"]
    sign = {"username": "mitu", "password": PASSWORD}
    c.cashier.fails(403, "POST", "/pos/returns/approvals", {**body, **sign})  # 15% at most
    approval = c.allow(body, "owner")
    dearer = {**body, "new_bill": {**new, "bill_discount_percent": "30"}}
    assert c.not_taken(
        409, dearer, payments=c.parts(("cash", "40")), approval_id=approval
    ) == "approval_required"
    c.cashier.ok("POST", "/pos/returns", {
        **body, "reason": "Other colour", "payments": c.parts(("cash", "60")),
        "approval_id": approval,
    })
    c.check()


def test_nothing_is_saved_when_the_new_goods_are_missing(c: Returns) -> None:
    sold = c.bill("1")
    body = c.back(sold, new_bill={"lines": [{"item_id": c.cup, "quantity": "51"}]})
    c.not_taken(409, body, payments=c.parts(("cash", "1599.83")), approval_id=c.allow(body))
    c.check()


# ------------------------------------------------------------------------------ cancelling


def test_cancel_a_bill_of_today(c: Returns) -> None:
    wallet = c.wallet()
    sold = c.bill("3", ("cash", "100"), ("bkash", "200", "T1"))
    url = f"/pos/bills/{sold['invoice']['id']}"
    assert c.cashier.ok("GET", url)["cancel_problem"] is None
    assert c.cashier.fails(
        409, "POST", f"{url}/cancel", {"reason": "Wrong goods"}
    ) == "approval_required"
    out = c.cancel(sold)
    assert [money(p["amount"]) for p in out["given_back"]] in ([100, 200], [200, 100])
    assert c.balance(wallet) == 0 and c.balance(c.drawer) == 500 and c.plates() == 50
    c.check()
    c.cashier.fails(409, "GET", url)
    assert c.cashier.ok("GET", "/pos/bills") == []
    c.cashier.fails(409, "POST", f"{url}/cancel", {"reason": "Again"})
    c.bill("2", ("bkash", "200", "T1"))  # the transaction id is free again


def test_cancel_frees_the_credit(c: Returns) -> None:
    c.take(c.back(c.bill("1", customer_id=c.customer)), keep_credit="100")
    paid = c.sell(c.cart("2", customer_id=c.customer), ("cash", "100"), credit_amount="100")
    out = c.cancel(paid)
    assert money(out["credit_back"]) == 100 and c.credit() == 100
    c.check()
    c.sell(c.cart("1", customer_id=c.customer), credit_amount="100")
    c.check()


def test_what_cannot_be_cancelled(c: Returns, monkeypatch: pytest.MonkeyPatch) -> None:
    sold, other = c.bill("2"), c.bill("1")
    url = f"/pos/bills/{other['invoice']['id']}"
    c.take(c.back(sold), refunds=c.parts(("cash", "100")))
    sign = {"username": "mitu", "password": PASSWORD}
    part = f"/pos/bills/{sold['invoice']['id']}/cancel-approval"
    assert c.cashier.fails(409, "POST", part, sign) == "cannot_cancel"
    set_role_permissions(c.db, "branch_manager", remove={"sales:cancel"})
    c.cashier.fails(403, "POST", f"{url}/cancel-approval", sign)
    set_role_permissions(c.db, "branch_manager", add={"sales:cancel"})
    c.cashier.close(c.session_out, "700")
    set_clock(monkeypatch, business_today() + timedelta(days=1), "12:00")
    assert "bill of today" in c.cashier.ok("GET", url)["cancel_problem"]
    assert c.cashier.fails(409, "POST", f"{url}/cancel-approval", sign) == "cannot_cancel"


def test_cancel_after_the_drawer_is_closed(c: Returns) -> None:
    sold = c.bill("2")
    c.cashier.close(c.session_out, "700")
    safe = c.balance(c.safe)
    c.cancel(sold, who=None, by=c.manager)
    assert c.balance(c.safe) == safe - 200 and c.balance(c.drawer) == 0
    c.check()


def test_bills_are_found(c: Returns) -> None:
    first, _second = c.bill("1"), c.bill("2", customer_id=c.customer)
    number = first["invoice"]["invoice_number"]
    find = lambda term: [  # noqa: E731
        b["invoice_number"] for b in c.cashier.ok("GET", f"/pos/bills?search={term}")
    ]
    assert len(find("")) == 2 and find("")[1] == number
    assert find(number) == [number] and find(number[-3:]) == [number]
    assert number in find("walk") and find("%25") == [] and find("nobody") == []


# ------------------------------------------------------------------------ at the same time


def _scope(c: Returns) -> tuple[Any, Any]:
    return c.cashier.user_id, BranchScope.single(uuid.UUID(c.branch()))


def test_two_returns_of_the_same_goods(c: Returns, test_engine: Any) -> None:
    sold = c.bill("1")
    body = c.back(sold)
    user, scope = _scope(c)
    calls = []
    for n in (1, 2):
        payload = CounterReturnRequest.model_validate({
            **body, "reason": "Too small", "refunds": c.parts(("cash", "100")),
            "approval_id": c.allow(body),
        })
        calls.append(
            lambda db, p=payload, n=n: take_back(
                db, p, actor=db.get(User, user), scope=scope, idempotency_key=f"ret-{n}"
            )
        )
    c.db.close()
    first, second = overlap(test_engine, calls[0], calls[1])
    assert money(first.given_back) == 100
    assert getattr(second, "status_code", None) == 409, second
    c.check()


def test_credit_is_used_once(c: Returns, test_engine: Any) -> None:
    c.take(c.back(c.bill("1", customer_id=c.customer)), keep_credit="100")
    user, scope = _scope(c)
    payload = CheckoutRequest.model_validate(
        {**c.cart("1", customer_id=c.customer), "credit_amount": "100"}
    )
    c.db.close()

    def call(key: str) -> Any:
        return lambda db: checkout(
            db, payload, actor=db.get(User, user), scope=scope, idempotency_key=key
        )

    first, second = overlap(test_engine, call("a"), call("b"))
    assert money(first.credit_used) == 100
    assert getattr(second, "code", None) == "credit_changed", second
    c.check()


def test_exchange_while_another_sale_runs(c: Returns, test_engine: Any) -> None:
    """Both need the same products, accounts and numbers: one waits, none fails."""
    sold = c.bill("1")
    body = c.back(sold, new_bill={"lines": [
        {"item_id": c.cup, "quantity": "3"}, {"item_id": c.plate, "quantity": "1"},
    ]})
    user, scope = _scope(c)
    swap = CounterReturnRequest.model_validate({
        **body, "reason": "Too small", "payments": c.parts(("cash", "99.99")),
        "approval_id": c.allow(body),
    })
    sale = CheckoutRequest.model_validate(c.paid(
        {"lines": [{"item_id": c.plate, "quantity": "1"}, {"item_id": c.cup, "quantity": "3"}]},
        ("cash", "199.99"),
    ))
    c.db.close()

    def exchange(db: Any) -> Any:
        return take_back(db, swap, actor=db.get(User, user), scope=scope, idempotency_key="x")

    def sell(db: Any) -> Any:
        return checkout(db, sale, actor=db.get(User, user), scope=scope, idempotency_key="s")

    first, second = overlap(test_engine, exchange, sell)
    assert first.sale is not None and money(second.to_pay) == money("199.99"), second
    c.check()


def test_cancel_against_return(c: Returns, test_engine: Any) -> None:
    sold = c.bill("1")
    body = c.back(sold)
    user, scope = _scope(c)
    boss = c.manager.user_id
    back = CounterReturnRequest.model_validate({
        **body, "reason": "Too small", "refunds": c.parts(("cash", "100")),
        "approval_id": c.allow(body),
    })
    invoice = uuid.UUID(sold["invoice"]["id"])
    c.db.close()
    first, second = overlap(
        test_engine,
        lambda db: take_back(
            db, back, actor=db.get(User, user), scope=scope, idempotency_key="r"
        ),
        lambda db: cancel_bill(
            db, invoice, CancelBillRequest(reason="Wrong"), actor=db.get(User, boss),
            scope=scope, idempotency_key="c",
        ),
    )
    assert money(first.given_back) == 100
    assert getattr(second, "status_code", None) == 409, second
    c.check()
