"""Phase 47: originals and copies, who may print what, the paper, logos, the migration."""

import io
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.domain.branch_scope import BranchScope
from app.domain.pricing import business_today
from app.models.auth import User
from app.models.branch import Branch
from app.models.printing import DocumentPrint
from app.schemas.prints import PrintKind
from app.services.print_service import print_paper
from tests.cash_till import Person, money, set_clock
from tests.test_concurrent_documents import overlap
from tests.test_document_posting_characterization import shop
from tests.test_offers import ONE_FREE, Offers
from tests.test_prices import _alembic

__all__ = ["shop"]  # fixture
BEFORE = "e5a1c9f3d728"
EARLIER = "This is from an earlier day. Ask a manager to print it"


class Prints(Offers):
    def url(self, doc: Any) -> str:
        """Of a checkout, or of a return at the counter."""
        if "sales_return" in doc:
            return f"/prints/return/{doc['sales_return']['id']}"
        return f"/prints/bill/{doc['invoice']['id']}"

    def look(self, doc: Any, by: Person | None = None) -> Any:
        return (by or self.cashier).ok("GET", self.url(doc))

    def print(self, doc: Any, by: Person | None = None, paper: str = "receipt") -> Any:
        return (by or self.cashier).ok("POST", self.url(doc), {"paper": paper})

    def refund(self, bill: Any, amount: str = "100") -> Any:
        """One plate back, all of its money in cash."""
        return self.take(self.back(bill), refunds=self.parts(("cash", amount)))

    def rows(self) -> int:
        return int(self.db.scalar(text("SELECT count(*) FROM document_prints")) or 0)


@pytest.fixture()
def c(shop: Any, monkeypatch: pytest.MonkeyPatch) -> Prints:
    set_clock(monkeypatch, business_today(), "12:00")
    return Prints(shop)


def picture(size: tuple[int, int] = (900, 300)) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", size, (200, 30, 30, 120)).save(out, format="PNG")
    return out.getvalue()


def upload(person: Person, url: str, data: bytes) -> Any:
    return person.http.put(f"/api{url}", files={"file": ("logo.png", data, "image/png")})


# -------------------------------------------------------------------- originals and copies


def test_the_first_print_is_the_original(c: Prints) -> None:
    bill = c.bill()
    seen = c.look(bill)
    assert (seen["print_count"], seen["is_copy"], seen["printed_at"]) == (0, False, None)
    assert c.rows() == 0  # looking counts nothing
    first = c.print(bill)
    assert (first["print_count"], first["is_copy"]) == (1, False) and first["printed_at"]
    assert c.look(bill)["is_copy"] is True  # what the next one will be
    second = c.print(bill, c.manager, "a4")
    assert (second["print_count"], second["is_copy"]) == (2, True)
    assert [(p["number"], p["paper"], p["printed_by"]) for p in second["prints"]] == [
        (2, "a4", second["prints"][0]["printed_by"]),
        (1, "receipt", first["prints"][0]["printed_by"]),
    ]
    assert second["prints"][0]["printed_by"] != second["prints"][1]["printed_by"]
    c.cashier.fails(422, "POST", c.url(bill), {"paper": "unknown"})
    c.cashier.fails(422, "POST", c.url(bill), {"paper": "a4", "number": 1})
    assert c.rows() == 2
    c.check()


def test_two_prints_at_once_give_one_original(c: Prints, test_engine: Any) -> None:
    bill = c.bill()
    bill_id = uuid.UUID(bill["invoice"]["id"])
    branch = c.db.scalars(select(Branch.id).where(Branch.code == "HO")).one()

    def go(db: Any) -> Any:
        who = db.scalars(select(User).where(User.username == "rina")).one()
        return print_paper(
            db, PrintKind.BILL, bill_id, paper="receipt", actor=who,
            scope=BranchScope.single(branch),
        )

    c.db.close()
    first, second = overlap(test_engine, go, go)
    assert sorted([first.is_copy, second.is_copy]) == [False, True]
    assert sorted([first.print_count, second.print_count]) == [1, 2]


def test_the_database_keeps_one_original(c: Prints) -> None:
    bill_id = uuid.UUID(c.bill()["invoice"]["id"])
    c.db.add(DocumentPrint(sales_invoice_id=bill_id, number=1, paper="unknown"))
    c.db.commit()
    c.db.add(DocumentPrint(sales_invoice_id=bill_id, number=1, paper="unknown"))
    with pytest.raises(IntegrityError):
        c.db.commit()
    c.db.rollback()


# -------------------------------------------------------------------------- who may print


def test_cashier_prints_today_and_the_manager_any_day(
    c: Prints, monkeypatch: pytest.MonkeyPatch
) -> None:
    bill = c.bill()
    back = c.refund(bill)
    today = business_today()
    found = c.cashier.ok("GET", "/prints")
    assert {(f["kind"], f["number"]) for f in found} == {
        ("bill", bill["invoice"]["invoice_number"]),
        ("return", back["sales_return"]["return_number"]),
    }
    # After midnight, and as long as the drawer of that day is open, it is still today.
    set_clock(monkeypatch, today + timedelta(days=1), "03:00")
    c.print(bill)
    set_clock(monkeypatch, today + timedelta(days=1), "12:00")
    assert c.print(bill)["is_copy"] is True
    c.cashier.close(c.session_out, "600")
    for doc in (bill, back):
        assert c.cashier.fails(403, "GET", c.url(doc)) == EARLIER
        assert c.cashier.fails(403, "POST", c.url(doc), {"paper": "receipt"}) == EARLIER
    assert c.cashier.ok("GET", "/prints") == []
    assert len(c.manager.ok("GET", "/prints")) == 2
    assert c.print(bill, c.manager)["print_count"] == 3
    assert c.print(back, c.owner_login)["print_count"] == 1


def test_others_and_other_branches_cannot(c: Prints) -> None:
    bill = c.bill()
    viewer = Person(c, "vera", "viewer")
    viewer.fails(403, "GET", "/prints")
    viewer.fails(403, "GET", c.url(bill))
    viewer.fails(403, "POST", c.url(bill), {"paper": "a4"})
    made = c.admin.ok("POST", "/branches", {"code": "B2", "name": "Second"})
    for method, body in (("GET", None), ("POST", {"paper": "a4"})):
        c.admin.fails(404, method, c.url(bill), body, branch=made["id"])
    assert c.admin.ok("GET", "/prints", branch=made["id"]) == []
    assert len(c.admin.ok("GET", "/prints", branch="all")) == 1
    c.cashier.fails(404, "GET", f"/prints/return/{bill['invoice']['id']}")
    c.cashier.fails(422, "GET", f"/prints/order/{bill['invoice']['id']}")
    assert c.rows() == 0


def test_find_by_number_name_and_phone(c: Prints) -> None:
    one, _two = c.bill(), c.bill()
    number = one["invoice"]["invoice_number"]
    found = c.cashier.ok("GET", f"/prints?search={number[-6:]}")
    assert [f["number"] for f in found] == [number] and found[0]["print_count"] == 0
    c.print(one)
    assert c.cashier.ok("GET", f"/prints?search={number}")[0]["print_count"] == 1
    assert len(c.cashier.ok("GET", "/prints?search=walk-in")) == 2
    assert c.cashier.ok("GET", "/prints?search=%25") == []


def test_a_draft_is_not_printed(c: Prints) -> None:
    draft = c.admin.ok(
        "POST", "/sales/invoices",
        {"customer_id": c.customer,
         "lines": [{"item_id": c.plate, "quantity": "1", "description": "Plate, blue rim"}]},
    )
    c.db.execute(text("UPDATE inventory_items SET name_bn = 'থালা'"))
    c.db.commit()
    for method, body in (("GET", None), ("POST", {"paper": "a4"})):
        c.admin.fails(409, method, f"/prints/bill/{draft['id']}", body)
    assert c.admin.ok("GET", "/prints") == []
    posted = c.admin.ok("POST", f"/sales/invoices/{draft['id']}/post", {})
    paper = c.admin.ok("POST", f"/prints/bill/{posted['id']}", {"paper": "a4"})
    # Made in the office: no counter, and nothing was ever printed.
    assert paper["counter_code"] is None and paper["is_copy"] is False
    line = paper["bill"]["lines"][0]
    assert (line["name"], line["name_bn"]) == ("Plate, blue rim", None)
    assert money(paper["bill"]["due"]) == 100 and paper["customer_name"]


# ------------------------------------------------------------------------------- the paper


def adds_up(bill: Any) -> None:
    lines = sum(money(line["amount"]) for line in bill["lines"])
    assert lines - money(bill["bill_discount"]) == money(bill["total"])
    paid = sum(money(p["amount"]) for p in bill["payments"])
    rest = money(bill["total"]) - paid - money(bill["credit_used"]) - money(bill["taken_off"])
    assert rest == money(bill["due"])


def test_paper_of_a_counter_bill(c: Prints) -> None:
    c.offer(ONE_FREE, name_bn="একটি কিনলে একটি ফ্রি")
    sold = c.sell(
        {"lines": [{"item_id": c.plate, "quantity": "2"}, {"item_id": c.cup, "quantity": "1"}],
         "bill_discount_amount": "3.33"},
        ("cash", "130"), cash_tendered="500",
    )
    paper = c.print(sold)
    bill = paper["bill"]
    adds_up(bill)
    assert money(bill["total"]) == 130 and money(bill["offer_discount"]) == 100
    plate = bill["lines"][0]
    assert not plate["name"].startswith("PLATE -")
    assert money(plate["amount"]) == 100 and money(plate["discount"]) == 0
    assert plate["offer_name_bn"] == "একটি কিনলে একটি ফ্রি"
    # Also on a copy of later.
    assert (money(bill["cash_tendered"]), money(bill["change"])) == (500, 370)
    assert paper["counter_code"] == "C1" and paper["customer_name"] is None
    assert paper["goods_back"] is None and "60.0000" not in str(paper)
    assert "cost" not in str(paper) and "cogs" not in str(paper)


def test_due_bill_shows_what_was_paid_since(c: Prints) -> None:
    c.wallet()
    cart = c.cart("3", customer_id=c.customer, due_amount="200")
    sold = c.sell(cart, ("cash", "100"), approval_id=c.ask(cart)["id"])
    before = c.print(sold)["bill"]
    adds_up(before)
    assert money(before["due"]) == 200
    c.admin.ok(
        "POST", "/sales/payments",
        {"customer_id": c.customer, "payment_mode_id": c.mode("bkash"), "reference_number": "T9",
         "allocations": [{"invoice_id": sold["invoice"]["id"], "amount_applied": "50"}]},
    )
    c.take(c.back(sold))
    after = c.print(sold)["bill"]
    adds_up(after)
    assert money(after["due"]) == 50 and money(after["taken_off"]) == 100
    assert [money(p["amount"]) for p in after["payments"]] == [100, 50]
    assert [money(g["amount"]) for g in after["goods_back"]] == [100]


def test_paper_of_a_return_and_of_an_exchange(c: Prints) -> None:
    bill = c.sell(c.cart("2", customer_id=c.customer), ("cash", "200"))
    back = c.take(
        c.back(bill, qty="1"), refunds=c.parts(("cash", "40")), keep_credit="60"
    )
    part = c.print(back)["goods_back"]
    assert part["of_bill"] == bill["invoice"]["invoice_number"]
    assert money(part["total"]) == 100 and money(part["kept_credit"]) == 60
    assert [money(r["amount"]) for r in part["refunds"]] == [40]

    new = {"lines": [{"item_id": c.cup, "quantity": "1"}]}
    swap = c.take(c.back(bill, new_bill=new), refunds=c.parts(("cash", "66.67")))
    paper = c.print(swap)
    adds_up(paper["bill"])
    assert money(paper["bill"]["credit_used"]) == Decimal("33.33")
    assert money(paper["goods_back"]["kept_credit"]) == 0 and not paper["is_copy"]
    # The new bill was on that paper.
    assert c.print(swap["sale"])["is_copy"] is True
    assert c.print(swap)["is_copy"] is True


def test_a_cancelled_bill_says_so(c: Prints) -> None:
    bill = c.bill()
    c.print(bill)
    c.cancel(bill)
    paper = c.print(bill)
    assert paper["is_cancelled"] and paper["is_copy"]
    assert paper["bill"]["payments"] == [] and money(paper["bill"]["due"]) == 0
    assert c.cashier.ok("GET", "/prints")[0]["is_cancelled"] is True
    c.check()


# ---------------------------------------------------------------------- language and logos


def test_language_and_names(c: Prints) -> None:
    bill = c.bill()
    assert c.look(bill)["language"] == "en"
    body = {"print_language": "both", "company_name_bn": " কিস্তারা "}
    c.cashier.fails(403, "PATCH", "/settings", body)
    c.admin.fails(422, "PATCH", "/settings", {"print_language": "fr"})
    c.admin.ok("PATCH", "/settings", body)
    paper = c.look(bill)
    assert (paper["language"], paper["company_name_bn"]) == ("both", "কিস্তারা")
    c.admin.ok("PATCH", "/settings", {"company_name": "Shop"})
    assert c.look(bill)["company_name_bn"] == "কিস্তারা"
    c.admin.ok("PATCH", "/settings", {"company_name_bn": None})
    assert c.look(bill)["company_name_bn"] is None


def test_a_branch_logo_wins_over_the_one_of_the_shop(c: Prints) -> None:
    bill = c.bill()
    branch = bill["invoice"]["branch_id"]
    for url in ("/settings/logo", f"/branches/{branch}/logo"):
        assert upload(c.cashier, url, picture()).status_code == 403
        assert upload(c.manager, url, picture()).status_code == 403
        c.manager.fails(403, "DELETE", url)
        assert upload(c.owner_login, url, b"").status_code == 422
        assert upload(c.owner_login, url, b"<svg onload=alert(1)>").status_code == 422
    assert c.look(bill)["logo_id"] is None
    company = upload(c.owner_login, "/settings/logo", picture()).json()["logo_id"]
    assert company and c.look(bill)["logo_id"] == company
    own = upload(c.owner_login, f"/branches/{branch}/logo", picture((50, 80))).json()["logo_id"]
    assert own != company and c.look(bill)["logo_id"] == own
    res = c.cashier.http.get(f"/api/logos/{company}")
    assert res.status_code == 200 and res.headers["content-type"] == "image/webp"
    with Image.open(io.BytesIO(res.content)) as img:
        assert img.size == (600, 200)
    c.cashier.fails(404, "GET", f"/logos/{uuid.uuid4()}")
    c.cashier.fails(422, "GET", "/logos/..%5Csecret")
    c.owner_login.ok("DELETE", f"/branches/{branch}/logo")
    assert c.look(bill)["logo_id"] == company
    c.owner_login.ok("DELETE", "/settings/logo")
    assert c.look(bill)["logo_id"] is None
    assert upload(c.owner_login, f"/branches/{uuid.uuid4()}/logo", picture()).status_code == 404


# ------------------------------------------------------------------------------- migration


def test_there_and_back(c: Prints) -> None:
    grants = text(
        "SELECT r.code FROM role_permissions p JOIN roles r ON r.id = p.role_id "
        "WHERE p.permission = 'sales:print' ORDER BY 1"
    )
    everyone = ["branch_manager", "owner_admin", "super_admin"]
    assert list(c.db.scalars(grants)) == everyone
    bill = c.bill()
    back = c.refund(bill)
    office = c.admin.ok(
        "POST", "/sales/invoices",
        {"customer_id": c.customer, "lines": [{"item_id": c.plate, "quantity": "1"}],
         "post_immediately": True},
    )
    c.db.close()
    try:
        _alembic("downgrade", BEFORE)
        # As on a real phase-46 database; the tests have no audit row of the seeded grant.
        c.db.execute(
            text(
                "DELETE FROM role_permissions p USING roles r WHERE r.id = p.role_id "
                "AND r.code = 'branch_manager' AND p.permission = 'sales:print'"
            )
        )
        c.db.commit()
        _alembic("upgrade", "head")
        assert list(c.db.scalars(grants)) == everyone
        c.db.close()
        _alembic("downgrade", BEFORE)
        assert list(c.db.scalars(grants)) == everyone[1:]
    finally:
        c.db.close()
        _alembic("upgrade", "head")
    # Receipts of before may have been printed: a copy. Office invoices could not be printed.
    for doc in (bill, back):
        seen = c.look(doc)
        assert seen["counter_code"] == "C1" and seen["prints"][0]["paper"] == "unknown"
        assert c.print(doc)["is_copy"] is True
    url = f"/prints/bill/{office['id']}"
    assert c.admin.ok("POST", url, {"paper": "a4"})["is_copy"] is False
    c.check()
    c.db.close()
    with pytest.raises(RuntimeError, match="3 prints are counted"):
        _alembic("downgrade", BEFORE)
