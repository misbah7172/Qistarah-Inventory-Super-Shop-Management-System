"""Phase 44: bills on hold, customers at the counter, and the top of the receipt."""

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, text

from app.core.exceptions import AppError
from app.domain.branch_scope import BranchScope
from app.domain.pricing import business_today
from app.models.auth import User
from app.models.branch import Branch
from app.models.inventory import InventoryBalance
from app.models.pos import PosHeldBill
from app.models.settings import AuditLog
from app.models.shipment import Recipient
from app.services.held_bill_service import recall_bill
from tests.cash_till import Person, money, set_clock
from tests.conftest import set_role_permissions
from tests.test_concurrent_documents import overlap
from tests.test_document_posting_characterization import shop
from tests.test_pos_checkout import Counter
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixtures


@pytest.fixture()
def c(shop: Any, monkeypatch: pytest.MonkeyPatch) -> Counter:
    set_clock(monkeypatch, business_today(), "12:00")
    return Counter(shop)


def hold(who: Person, cart: dict[str, Any], **kw: Any) -> Any:
    return who.ok("POST", "/pos/holds", cart, **kw)


def waiting(who: Person, **kw: Any) -> list[int]:
    return [bill["number"] for bill in who.ok("GET", "/pos/holds", **kw)]


def test_hold_serve_another_and_take_it_back(c: Counter) -> None:
    before = c.db.scalars(select(InventoryBalance.quantity_reserved)).all()
    bill = hold(
        c.cashier,
        c.cart("3", customer_id=c.customer, label="  red bag ", bill_discount_percent="4"),
    )
    assert (bill["number"], bill["label"], bill["line_count"]) == (1, "red bag", 1)
    assert bill["customer_name"] and bill["held_by_name"] and len(bill["goods"]) == 1
    assert c.db.scalars(select(InventoryBalance.quantity_reserved)).all() == before

    c.sell(c.cart(), ("cash", "100"))
    back = c.cashier.ok("POST", f"/pos/holds/{bill['id']}/recall")
    assert back["customer"]["id"] == c.customer
    assert [i["id"] for i in back["items"]] == [c.plate]
    line = back["cart"]["lines"][0]
    assert money(line["quantity"]) == 3 and line["unit_price"] is None
    assert money(back["cart"]["bill_discount_percent"]) == 4
    assert waiting(c.cashier) == []
    c.sell(
        {"lines": [{"item_id": c.plate, "quantity": line["quantity"]}],
         "customer_id": back["customer"]["id"], "bill_discount_percent": "4"},
        ("cash", "288"),
    )
    c.check()


def test_prices_are_those_of_the_day_it_is_paid(c: Counter) -> None:
    bill = hold(c.cashier, c.cart())
    c.admin.ok("PATCH", f"/items/{c.plate}", {"selling_price": "120"})
    back = c.cashier.ok("POST", f"/pos/holds/{bill['id']}/recall")
    assert c.cashier.ok("POST", "/pos/price", {"lines": [
        {k: back["cart"]["lines"][0][k] for k in ("item_id", "quantity")}
    ]})["to_pay"] == "120.00"


def test_numbers_start_again_every_day(c: Counter, monkeypatch: pytest.MonkeyPatch) -> None:
    assert [hold(c.cashier, c.cart())["number"] for _ in range(2)] == [1, 2]
    set_clock(monkeypatch, business_today() + timedelta(days=1), "12:00")
    assert hold(c.cashier, c.cart())["number"] == 1
    assert sorted(waiting(c.cashier)) == [1, 1, 2]  # those of yesterday still wait


def test_only_one_person_gets_the_bill(c: Counter) -> None:
    bill = hold(c.cashier, c.cart())
    url = f"/pos/holds/{bill['id']}"
    first = c.cashier.ok("POST", f"{url}/recall", key="same")
    assert c.cashier.ok("POST", f"{url}/recall", key="same") == first  # a lost answer
    assert c.manager.fails(409, "POST", f"{url}/recall") == "bill_taken"
    assert c.manager.fails(409, "POST", f"{url}/recall", key="same")
    assert c.cashier.fails(409, "DELETE", url) == "bill_taken"


def test_two_counters_at_the_same_moment(c: Counter) -> None:
    bill_id = uuid.UUID(hold(c.cashier, c.cart())["id"])
    branch = uuid.UUID(c.branch())

    def take(db: Any, key: str) -> str:
        user = db.scalar(select(User).where(User.username == "mitu"))
        scope = BranchScope.single(branch)
        try:
            recall_bill(db, bill_id, actor=user, scope=scope, idempotency_key=key)
        except AppError as error:
            return str(getattr(error, "code", ""))
        return "got it"

    c.db.close()
    results = overlap(c.db.get_bind(), lambda db: take(db, "a"), lambda db: take(db, "b"))
    assert sorted(results) == ["bill_taken", "got it"]


def test_a_repeated_hold_is_saved_once(c: Counter) -> None:
    cart = c.cart()
    assert hold(c.cashier, cart, key="k") == hold(c.cashier, cart, key="k")
    assert waiting(c.cashier) == [1]


def test_a_removed_bill_leaves_a_trace(c: Counter) -> None:
    bill = hold(c.cashier, c.cart("2"))
    assert c.cashier.send("DELETE", f"/pos/holds/{bill['id']}").status_code == 204
    log = c.db.scalar(select(AuditLog).where(AuditLog.action == "pos.hold_discarded"))
    assert log is not None and money(log.details["cart"]["lines"][0]["quantity"]) == 2
    assert log.actor_id == c.cashier.user_id


def test_bills_stay_in_their_branch(c: Counter) -> None:
    bill = hold(c.cashier, c.cart())
    b2 = c.admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})["id"]
    assert waiting(c.admin, branch=b2) == []
    assert c.admin.send("POST", f"/pos/holds/{bill['id']}/recall", branch=b2).status_code == 404
    assert c.admin.send("DELETE", f"/pos/holds/{bill['id']}", branch=b2).status_code == 404
    assert waiting(c.admin, branch="all") == [1]
    # The colleague at the next counter may take it.
    c.manager.ok("POST", f"/pos/holds/{bill['id']}/recall")


def test_who_may_hold(c: Counter) -> None:
    bill = hold(c.cashier, c.cart())
    set_role_permissions(c.db, "cashier", remove={"pos:hold"})
    for method, url, body in (
        ("GET", "/pos/holds", None),
        ("POST", "/pos/holds", c.cart()),
        ("POST", f"/pos/holds/{bill['id']}/recall", None),
        ("DELETE", f"/pos/holds/{bill['id']}", None),
    ):
        assert c.cashier.send(method, url, body).status_code == 403
    keeper = Person(c, "store", "warehouse_keeper")
    assert keeper.send("GET", "/pos/customers?search=abc").status_code == 403
    assert keeper.send("POST", "/pos/customers", {"name": "A", "phone": "01711000000"}
                       ).status_code == 403


def test_what_cannot_be_held(c: Counter) -> None:
    assert c.cashier.send("POST", "/pos/holds", {"lines": []}).status_code == 422
    nobody = str(uuid.uuid4())
    line = {"item_id": nobody, "quantity": "1"}
    assert c.cashier.send("POST", "/pos/holds", {"lines": [line]}).status_code == 422
    assert c.cashier.send("POST", "/pos/holds", c.cart(customer_id=nobody)).status_code == 404


def test_a_cashier_sees_no_cost_on_a_recalled_bill(c: Counter) -> None:
    bill = hold(c.cashier, c.cart())
    item = c.cashier.ok("POST", f"/pos/holds/{bill['id']}/recall", key="x")["items"][0]
    assert item["total_stock_value"] is None and not [k for k in item if "cost" in k and item[k]]
    body = c.db.scalar(text("SELECT response_body FROM idempotency_keys WHERE scope='pos_recall'"))
    assert set(body) == {"bill"}


def test_a_deleted_customer_does_not_block_the_bill(c: Counter) -> None:
    made = c.cashier.ok("POST", "/pos/customers", {"name": "Rahim", "phone": "01711-223344"})
    bill = hold(c.cashier, c.cart(customer_id=made["id"]))
    c.db.execute(text("DELETE FROM recipients WHERE id = :id"), {"id": made["id"]})
    c.db.commit()
    assert c.cashier.ok("POST", f"/pos/holds/{bill['id']}/recall")["customer"] is None


# --------------------------------------------------------------------------------- customers


def test_find_by_phone_however_it_is_written(c: Counter) -> None:
    add = {"name": "Rahim Store", "phone": "+880 1711-223344"}
    made = c.cashier.ok("POST", "/pos/customers", add)
    saved = c.db.get(Recipient, uuid.UUID(made["id"]))
    assert saved is not None and saved.credit_limit is None and saved.price_tier_id is None
    for typed in ("01711223344", "223344", "1711 22", "০১৭১১২২৩৩৪৪", "rahim", "+8801711"):
        found = c.cashier.ok("GET", f"/pos/customers?search={typed.replace('+', '%2B')}")
        assert [r["id"] for r in found] == [made["id"]], typed
    for typed in ("Walk-in", "%25%25", "99887766"):
        assert c.cashier.ok("GET", f"/pos/customers?search={typed}") == []
    assert c.cashier.send("GET", "/pos/customers?search=r").status_code == 422


def test_one_customer_per_phone_number(c: Counter) -> None:
    c.cashier.ok("POST", "/pos/customers", {"name": "Rahim", "phone": "01711223344"})
    again = {"name": "Rahim 2", "phone": "8801711-223344"}
    assert c.cashier.fails(409, "POST", "/pos/customers", again) == "phone_known"
    assert "Rahim already has" in c.message
    for bad in (
        {"name": "A", "phone": "12"},
        {"name": " ", "phone": "01711223355"},
        {"name": "walk-in customer", "phone": "01711223355"},
        {"name": "A", "phone": "01711223355", "credit_limit": "5000"},
    ):
        assert c.cashier.send("POST", "/pos/customers", bad).status_code == 422, bad


# ----------------------------------------------------------------------------------- receipt


def test_the_receipt_names_the_shop_and_the_cashier(c: Counter) -> None:
    branch = c.db.scalar(select(Branch).where(Branch.code == "HO"))
    assert branch is not None
    branch.address, branch.phone, branch.vat_bin = "12 Mirpur Road", "01700000000", "0012"
    c.db.commit()
    sold = c.sell(c.cart(), ("cash", "100"))
    head = c.cashier.ok("GET", f"/prints/bill/{sold['invoice']['id']}")
    assert (head["address"], head["phone"], head["vat_bin"]) == (
        "12 Mirpur Road", "01700000000", "0012",
    )
    assert head["counter_code"] == "C1" and head["served_by"] and head["made_at"]


# --------------------------------------------------------------------------------- migration


def test_there_and_back(c: Counter) -> None:
    hold(c.cashier, c.cart())
    grants = text(
        "SELECT r.code FROM role_permissions p JOIN roles r ON r.id = p.role_id "
        "WHERE p.permission = 'pos:hold' ORDER BY 1"
    )
    before = c.db.scalars(grants).all()
    assert {"cashier", "branch_manager"} <= set(before)
    c.db.close()
    with pytest.raises(RuntimeError, match="1 bills are on hold"):
        _alembic("downgrade", "c4a8d2f6b317")
    try:
        _alembic("downgrade", "c4a8d2f6b317", drop_holds="yes")
        c.db.execute(text(
            "DELETE FROM role_permissions p USING roles r WHERE r.id = p.role_id "
            "AND p.permission = 'pos:hold' AND r.code IN ('cashier', 'branch_manager')"
        ))
        c.db.commit()
        c.db.close()
        _alembic("upgrade", "head")
        assert c.db.scalars(grants).all() == before
        c.db.close()
        _alembic("downgrade", "c4a8d2f6b317")
        assert not {"cashier", "branch_manager"} & set(c.db.scalars(grants).all())
    finally:
        c.db.close()
        _alembic("upgrade", "head")
    assert c.db.scalars(grants).all() == before
    assert c.db.scalar(select(PosHeldBill.id)) is None
