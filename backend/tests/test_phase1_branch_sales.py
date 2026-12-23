"""Phase 1 part 2c: quotations, sales invoices, customer payments, sales returns and Quick Sale
are branch-aware (documents, stock and journals on the document branch, out-of-scope ids 404).
Customers stay shared; credit-limit exposure is company-wide."""

import uuid
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.enums import ItemType, RecipientType, ReturnCondition, UserRole
from app.domain.permissions import ROLE_PERMISSIONS
from app.main import app
from app.models.accounting import Account, JournalEntry
from app.models.branch import Branch
from app.models.catalogue import Location
from app.models.inventory import StockMovement
from app.models.sales import CustomerPayment, Quotation, SalesInvoice, SalesReturn
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import login_client, make_user


def _client(username: str) -> TestClient:
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    return tc


def _acc_id(db: Session, code: str) -> str:
    acc = db.scalar(select(Account).where(Account.code == code))
    assert acc is not None, code
    return str(acc.id)


def _png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (40, 30), (200, 120, 10)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def attachments_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(get_settings(), "attachments_dir_raw", str(tmp_path))
    return tmp_path


@pytest.fixture
def branch_poster(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the (non-group) inventory manager sales posting rights so branch checks, not
    missing permissions, decide the outcome of their requests."""
    perms = ROLE_PERMISSIONS[UserRole.INVENTORY_MANAGER] | {"sales:post"}
    monkeypatch.setitem(ROLE_PERMISSIONS, UserRole.INVENTORY_MANAGER, perms)


class World:
    """Head office (B1) + branch B2 with stock in both, a group admin and a B1-only manager."""

    def __init__(self, db: Session, *, credit_limit: str | None = None) -> None:
        bootstrap_accounting_defaults(db)
        db.commit()
        make_user(db, username="grp_admin", role=UserRole.ADMIN)
        mgr = make_user(db, username="b1_mgr", role=UserRole.INVENTORY_MANAGER)
        self.admin = _client("grp_admin")
        ho = db.scalar(select(Branch).where(Branch.is_head_office.is_(True)))
        assert ho is not None
        self.b1 = str(ho.id)
        resp = self.admin.post("/api/branches", json={"code": "B2", "name": "Branch B2"})
        assert resp.status_code == 201, resp.text
        self.b2 = resp.json()["id"]
        resp = self.admin.post(
            "/api/locations",
            json={"code": "B2WH", "name": "B2 Warehouse"},
            headers={"X-Branch-Id": self.b2},
        )
        assert resp.status_code == 201, resp.text
        self.b2_loc = resp.json()["id"]
        main = db.scalar(select(Location).where(Location.code == "MAIN"))
        assert main is not None and str(main.branch_id) == self.b1
        self.b1_loc = str(main.id)
        resp = self.admin.put(
            f"/api/branches/users/{mgr.id}",
            json={"branch_ids": [self.b1], "default_branch_id": self.b1},
        )
        assert resp.status_code == 200, resp.text
        self.mgr = _client("b1_mgr")

        vendor = self.admin.post(
            "/api/recipients",
            json={"recipient_type": RecipientType.VENDOR.value, "name": "Pan Supplier"},
        )
        assert vendor.status_code == 201, vendor.text
        self.vendor_id = vendor.json()["id"]
        cust_body: dict = {
            "recipient_type": RecipientType.CUSTOMER.value,
            "name": "Shared Customer",
            "payment_terms_days": 15,
        }
        if credit_limit is not None:
            cust_body["credit_limit"] = credit_limit
        cust = self.admin.post("/api/recipients", json=cust_body)
        assert cust.status_code == 201, cust.text
        self.cust_id = cust.json()["id"]
        item = self.admin.post(
            "/api/items",
            json={
                "sku": "POT-01",
                "name": "Cooking Pot",
                "item_type": ItemType.COMPONENT.value,
                "unit_of_measure": "pcs",
                "unit_cost": "10.00",
                "selling_price": "25.00",
            },
        )
        assert item.status_code == 201, item.text
        self.item_id = item.json()["id"]
        self.bank = _acc_id(db, "1010")
        # 20 pots @ 10 in each branch (PO receipt: Dr Inventory / Cr GRNI on that branch).
        self.stock(self.b1, self.b1_loc)
        self.stock(self.b2, self.b2_loc)

    @staticmethod
    def hdr(branch: str) -> dict[str, str]:
        return {"X-Branch-Id": branch}

    def stock(self, branch: str, location: str, qty: str = "20") -> None:
        po = self.admin.post(
            "/api/purchase-orders",
            headers=self.hdr(branch),
            json={
                "vendor_id": self.vendor_id,
                "destination_location_id": location,
                "submit_immediately": True,
                "items": [
                    {"item_id": self.item_id, "quantity_ordered": qty, "unit_cost": "10.00"}
                ],
            },
        )
        assert po.status_code == 201, po.text
        po_d = po.json()
        rcv = self.admin.post(
            f"/api/purchase-orders/{po_d['id']}/receive",
            headers=self.hdr(branch),
            json={"lines": [{"po_item_id": po_d["items"][0]["id"], "quantity_received": qty}]},
        )
        assert rcv.status_code == 200, rcv.text

    def lines(self, qty: str = "2", price: str = "25.00") -> list[dict]:
        return [{"item_id": self.item_id, "quantity": qty, "unit_price": price}]

    def invoice(
        self, branch: str, location: str | None = None, *, post: bool = True, qty: str = "2"
    ) -> dict:
        resp = self.admin.post(
            "/api/sales/invoices",
            headers=self.hdr(branch),
            json={
                "customer_id": self.cust_id,
                "location_id": location,
                "post_immediately": post,
                "lines": self.lines(qty),
            },
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    def payment_body(self, allocations: list[tuple[str, str]]) -> dict:
        return {
            "customer_id": self.cust_id,
            "deposit_account_id": self.bank,
            "payment_method": "bank_transfer",
            "allocations": [
                {"invoice_id": inv_id, "amount_applied": amt} for inv_id, amt in allocations
            ],
        }

    def return_body(self, invoice: dict, location: str | None) -> dict:
        return {
            "customer_id": self.cust_id,
            "sales_invoice_id": invoice["id"],
            "location_id": location,
            "reason": "Dented lid",
            "lines": [
                {
                    "sales_invoice_line_id": invoice["lines"][0]["id"],
                    "quantity": "1",
                    "condition": ReturnCondition.GOOD_CONDITION.value,
                }
            ],
        }

    def quick_sale_body(self, location: str | None) -> dict:
        return {
            "location_id": location,
            "payment_method": "cash",
            "amount_tendered": "100.00",
            "lines": self.lines("1"),
        }


def _assert_reconciled(admin: TestClient) -> None:
    hdr = {"X-Branch-Id": "all"}
    gl = admin.get("/api/accounting/reconcile", headers=hdr).json()
    assert gl["is_balanced"] is True, gl
    assert gl["accounts_reconciled"] is True, gl
    assert Decimal(gl["inventory_gl_variance"]) == Decimal("0"), gl
    ar = admin.get("/api/sales/reconcile", headers=hdr).json()
    assert ar["is_ar_reconciled"] is True, ar
    assert ar["is_sni_reconciled"] is True, ar
    inv = admin.get("/api/inventory/reconcile", headers=hdr).json()
    assert inv["is_reconciled"] is True, inv


def _assert_journals_on(db: Session, journal_ids: list[str | None], branch: str) -> None:
    db.expire_all()
    assert journal_ids
    for jid in journal_ids:
        assert jid is not None
        je = db.get(JournalEntry, uuid.UUID(jid))
        assert je is not None
        assert str(je.branch_id) == branch, je.entry_number
        assert je.lines and all(str(ln.branch_id) == branch for ln in je.lines), je.entry_number
        movements = db.scalars(
            select(StockMovement).where(StockMovement.journal_entry_id == je.id)
        ).all()
        assert all(str(mv.branch_id) == branch for mv in movements), je.entry_number


def _count(db: Session, model: type) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


def test_b2_sales_chain_on_b2_and_invisible_to_b1_user(
    client: TestClient,
    db_session: Session,
    branch_poster: None,
    attachments_dir: Path,
) -> None:
    _ = client
    w = World(db_session)
    b2 = w.hdr(w.b2)

    # --- Quotation on B2 -> converted (and posted) on B2.
    q = w.admin.post(
        "/api/sales/quotations",
        headers=b2,
        json={"customer_id": w.cust_id, "location_id": w.b2_loc, "lines": w.lines("4")},
    )
    assert q.status_code == 201, q.text
    q = q.json()
    assert q["branch_id"] == w.b2 and q["branch_code"] == "B2"
    # Converting from the wrong active branch fails (the quotation is not in that branch).
    wrong = w.admin.post(
        f"/api/sales/quotations/{q['id']}/convert-to-invoice",
        headers=w.hdr(w.b1),
        json={"post_immediately": True},
    )
    assert wrong.status_code == 404, wrong.text
    conv = w.admin.post(
        f"/api/sales/quotations/{q['id']}/convert-to-invoice",
        headers=b2,
        json={"post_immediately": True},
    )
    assert conv.status_code == 201, conv.text
    inv = conv.json()
    assert inv["branch_id"] == w.b2 and inv["branch_code"] == "B2"
    assert Decimal(inv["total_cogs"]) == Decimal("40.00")

    # --- Draft invoice on B2 (default location = B2's only warehouse), then posted.
    draft = w.invoice(w.b2, post=False)
    assert draft["location_id"] == w.b2_loc
    posted = w.admin.post(f"/api/sales/invoices/{draft['id']}/post", headers=b2, json={})
    assert posted.status_code == 200, posted.text

    pay = w.admin.post(
        "/api/sales/payments", headers=b2, json=w.payment_body([(inv["id"], "60.00")])
    )
    assert pay.status_code == 201, pay.text
    pay = pay.json()
    assert pay["branch_id"] == w.b2 and pay["branch_code"] == "B2"
    ret = w.admin.post("/api/sales/returns", headers=b2, json=w.return_body(inv, w.b2_loc))
    assert ret.status_code == 201, ret.text
    ret = ret.json()
    assert ret["branch_id"] == w.b2 and ret["branch_code"] == "B2"
    qs = w.admin.post("/api/sales/quick-sale", headers=b2, json=w.quick_sale_body(w.b2_loc))
    assert qs.status_code == 201, qs.text
    qs = qs.json()
    assert qs["invoice"]["branch_id"] == w.b2 and qs["payment"]["branch_id"] == w.b2
    assert qs["invoice"]["customer_name"] == "Walk-in Customer"  # shared walk-in customer

    # Headers in the DB, and every journal (header + lines, incl. COGS/Inventory) and stock
    # movement on B2.
    db_session.expire_all()
    for model, doc_id in (
        (Quotation, q["id"]),
        (SalesInvoice, inv["id"]),
        (SalesInvoice, draft["id"]),
        (CustomerPayment, pay["id"]),
        (SalesReturn, ret["id"]),
        (SalesInvoice, qs["invoice"]["id"]),
        (CustomerPayment, qs["payment"]["id"]),
    ):
        row = db_session.get(model, uuid.UUID(doc_id))
        assert row is not None and str(row.branch_id) == w.b2, model.__name__
    inv_je = db_session.get(JournalEntry, uuid.UUID(inv["journal_entry_id"]))
    assert inv_je is not None and any(ln.item_id is not None for ln in inv_je.lines)  # COGS
    _assert_journals_on(
        db_session,
        [
            inv["journal_entry_id"],
            posted.json()["journal_entry_id"],
            pay["journal_entry_id"],
            ret["journal_entry_id"],
            qs["invoice"]["journal_entry_id"],
            qs["payment"]["journal_entry_id"],
        ],
        w.b2,
    )
    b2_stock = w.admin.get("/api/inventory/balances", headers=b2).json()
    assert Decimal(b2_stock[0]["quantity_on_hand"]) == Decimal("20") - 4 - 2 + 1 - 1

    up = w.admin.post(
        f"/api/attachments/documents/sales_invoice/{inv['id']}",
        headers=b2,
        files={"file": ("invoice.png", _png(), "image/png")},
    )
    assert up.status_code == 201, up.text
    att = up.json()

    # --- The B1-only manager sees none of it: lists exclude, details and mutations are 404.
    m = w.mgr
    lists = {
        "/api/sales/quotations": q["id"],
        "/api/sales/invoices": inv["id"],
        "/api/sales/payments": pay["id"],
        "/api/sales/returns": ret["id"],
    }
    for url, doc_id in lists.items():
        resp = m.get(url)
        assert resp.status_code == 200, (url, resp.text)
        assert doc_id not in {r["id"] for r in resp.json()}, url
    assert qs["invoice"]["id"] not in {r["id"] for r in m.get("/api/sales/invoices").json()}
    for url in (
        f"/api/sales/quotations/{q['id']}",
        f"/api/sales/invoices/{inv['id']}",
        f"/api/sales/invoices/{qs['invoice']['id']}",
        f"/api/sales/payments/{pay['id']}",
        f"/api/sales/payments/{qs['payment']['id']}",
        f"/api/sales/returns/{ret['id']}",
    ):
        assert m.get(url).status_code == 404, url
    customers = m.get("/api/sales/customers").json()
    shared = next(c for c in customers if c["recipient"]["id"] == w.cust_id)
    assert Decimal(shared["open_ar_balance"]) == Decimal("0")  # B2 AR is not B1's

    reason = {"reason": "Not mine"}
    for url, body in (
        (f"/api/sales/quotations/{q['id']}/convert-to-invoice", {}),
        (f"/api/sales/invoices/{draft['id']}/post", {}),
        (f"/api/sales/invoices/{draft['id']}/reverse", reason),
        (f"/api/sales/payments/{pay['id']}/reverse", reason),
        (f"/api/sales/returns/{ret['id']}/reverse", reason),
        ("/api/sales/returns", w.return_body(inv, None)),
        ("/api/sales/payments", w.payment_body([(inv["id"], "1.00")])),
    ):
        resp = m.post(url, json=body)
        assert resp.status_code == 404, (url, resp.status_code, resp.text)
    assert m.patch(f"/api/sales/quotations/{q['id']}", json={"notes": "x"}).status_code == 404
    assert m.delete(f"/api/sales/quotations/{q['id']}").status_code == 404
    assert m.patch(f"/api/sales/invoices/{draft['id']}", json={"notes": "x"}).status_code == 404
    assert m.delete(f"/api/sales/invoices/{draft['id']}").status_code == 404
    # A B2 location is unknown to this user.
    resp = m.post("/api/sales/quick-sale", json=w.quick_sale_body(w.b2_loc))
    assert resp.status_code == 404, resp.text

    # Attachments of the B2 invoice: 404 to list, download, upload and delete.
    kind_url = f"/api/attachments/documents/sales_invoice/{inv['id']}"
    assert m.get(kind_url).status_code == 404
    assert m.get(att["file_url"]).status_code == 404
    assert m.delete(att["file_url"]).status_code == 404
    assert (
        m.post(kind_url, files={"file": ("x.png", _png(), "image/png")}).status_code == 404
    )
    folders = m.get("/api/attachments/folders").json()
    assert all(not month["clients"] for month in folders), folders
    assert w.admin.get(att["file_url"]).status_code == 200

    # Nothing changed on B2.
    still = w.admin.get(f"/api/sales/invoices/{inv['id']}", headers=b2).json()
    assert Decimal(still["amount_paid"]) == Decimal("60.00")
    _assert_reconciled(w.admin)


def test_all_branches_lists_both_and_rejects_writes(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    all_hdr = w.hdr("all")
    b1_inv = w.invoice(w.b1, w.b1_loc)
    b2_inv = w.invoice(w.b2, w.b2_loc)
    for branch, inv in ((w.b1, b1_inv), (w.b2, b2_inv)):
        resp = w.admin.post(
            "/api/sales/payments", headers=w.hdr(branch), json=w.payment_body([(inv["id"], "5")])
        )
        assert resp.status_code == 201, resp.text
        resp = w.admin.post(
            "/api/sales/returns", headers=w.hdr(branch), json=w.return_body(inv, None)
        )
        assert resp.status_code == 201, resp.text
        resp = w.admin.post(
            "/api/sales/quotations",
            headers=w.hdr(branch),
            json={"customer_id": w.cust_id, "lines": w.lines()},
        )
        assert resp.status_code == 201, resp.text

    for url in (
        "/api/sales/invoices",
        "/api/sales/quotations",
        "/api/sales/payments",
        "/api/sales/returns",
    ):
        rows = w.admin.get(url, headers=all_hdr).json()
        assert {r["branch_code"] for r in rows} == {"HO", "B2"}, url
        only_b1 = w.admin.get(url, headers=w.hdr(w.b1)).json()
        assert {r["branch_code"] for r in only_b1} == {"HO"}, url
    customers = w.admin.get("/api/sales/customers", headers=all_hdr).json()
    shared = next(c for c in customers if c["recipient"]["id"] == w.cust_id)
    # 2 x 50 invoiced, 2 x 5 paid, 2 x 25 returned
    assert Decimal(shared["open_ar_balance"]) == Decimal("40.00")

    quote = w.admin.get("/api/sales/quotations", headers=w.hdr(w.b1)).json()[0]
    writes = [
        ("/api/sales/quotations", {"customer_id": w.cust_id, "lines": w.lines()}),
        (
            "/api/sales/invoices",
            {"customer_id": w.cust_id, "location_id": w.b1_loc, "lines": w.lines()},
        ),
        ("/api/sales/payments", w.payment_body([(b1_inv["id"], "1.00")])),
        ("/api/sales/returns", w.return_body(b1_inv, None)),
        ("/api/sales/quick-sale", w.quick_sale_body(w.b1_loc)),
        (f"/api/sales/quotations/{quote['id']}/convert-to-invoice", {}),
        (f"/api/sales/invoices/{b1_inv['id']}/reverse", {"reason": "Wrong"}),
    ]
    for url, body in writes:
        resp = w.admin.post(url, headers=all_hdr, json=body)
        assert resp.status_code == 422, (url, resp.status_code, resp.text)
        assert "branch" in resp.json()["detail"].lower()
    _assert_reconciled(w.admin)


def test_cross_branch_references_are_rejected(
    client: TestClient, db_session: Session, branch_poster: None
) -> None:
    _ = client
    w = World(db_session)
    b1, b2 = w.hdr(w.b1), w.hdr(w.b2)
    b1_inv = w.invoice(w.b1, w.b1_loc)
    b2_inv = w.invoice(w.b2, w.b2_loc)

    # Invoice / quotation / Quick Sale from B1 using a B2 location: 422 (admin can access B2).
    resp = w.admin.post(
        "/api/sales/invoices",
        headers=b1,
        json={"customer_id": w.cust_id, "location_id": w.b2_loc, "lines": w.lines()},
    )
    assert resp.status_code == 422, resp.text
    assert "another branch than the active one" in resp.json()["detail"]
    resp = w.admin.post(
        "/api/sales/quotations",
        headers=b1,
        json={"customer_id": w.cust_id, "location_id": w.b2_loc, "lines": w.lines()},
    )
    assert resp.status_code == 422, resp.text
    n_inv, n_pay = _count(db_session, SalesInvoice), _count(db_session, CustomerPayment)
    resp = w.admin.post("/api/sales/quick-sale", headers=b1, json=w.quick_sale_body(w.b2_loc))
    assert resp.status_code == 422, resp.text
    assert (_count(db_session, SalesInvoice), _count(db_session, CustomerPayment)) == (
        n_inv,
        n_pay,
    )
    # The B1-only manager does not know the B2 location at all: 404.
    resp = w.mgr.post(
        "/api/sales/invoices",
        json={"customer_id": w.cust_id, "location_id": w.b2_loc, "lines": w.lines()},
    )
    assert resp.status_code == 404, resp.text

    # A payment mixing a B1 and a B2 invoice: 422 and nothing applied (rolled back).
    resp = w.admin.post(
        "/api/sales/payments",
        headers=b1,
        json=w.payment_body([(b1_inv["id"], "10.00"), (b2_inv["id"], "10.00")]),
    )
    assert resp.status_code == 422, resp.text
    assert "another branch" in resp.json()["detail"]
    assert _count(db_session, CustomerPayment) == n_pay
    for branch, inv in ((b1, b1_inv), (b2, b2_inv)):
        again = w.admin.get(f"/api/sales/invoices/{inv['id']}", headers=branch).json()
        assert Decimal(again["amount_paid"]) == Decimal("0")

    # Returns: B2 invoice from B1 -> 422; B2 return into a B1 location -> 422.
    resp = w.admin.post("/api/sales/returns", headers=b1, json=w.return_body(b2_inv, None))
    assert resp.status_code == 422, resp.text
    resp = w.admin.post("/api/sales/returns", headers=b2, json=w.return_body(b2_inv, w.b1_loc))
    assert resp.status_code == 422, resp.text
    assert "another branch than the active one" in resp.json()["detail"]
    assert _count(db_session, SalesReturn) == 0

    # Conversion keeps the quotation's branch; its location must stay in that branch.
    q = w.admin.post(
        "/api/sales/quotations", headers=b2, json={"customer_id": w.cust_id, "lines": w.lines()}
    ).json()
    assert q["location_id"] == w.b2_loc and q["branch_id"] == w.b2
    resp = w.admin.post(
        f"/api/sales/quotations/{q['id']}/convert-to-invoice",
        headers=b2,
        json={"location_id": w.b1_loc},
    )
    assert resp.status_code == 422, resp.text
    resp = w.admin.post(f"/api/sales/quotations/{q['id']}/convert-to-invoice", headers=b2, json={})
    assert resp.status_code == 201, resp.text
    assert resp.json()["branch_id"] == w.b2
    _assert_reconciled(w.admin)


def test_credit_limit_exposure_is_company_wide(
    client: TestClient, db_session: Session
) -> None:
    """One credit limit per (shared) customer across all branches: AR open in B2 counts when
    B1 posts."""
    _ = client
    w = World(db_session, credit_limit="150.00")
    w.invoice(w.b2, w.b2_loc, qty="4")  # 100 open AR on B2
    draft = w.invoice(w.b1, w.b1_loc, post=False, qty="3")  # 75 more on B1 -> 175 > 150
    resp = w.admin.post(f"/api/sales/invoices/{draft['id']}/post", headers=w.hdr(w.b1), json={})
    assert resp.status_code == 409, resp.text
    assert "exceeding credit limit" in resp.json()["detail"]
    resp = w.admin.post(
        f"/api/sales/invoices/{draft['id']}/post",
        headers=w.hdr(w.b1),
        json={
            "allow_credit_limit_override": True,
            "credit_limit_override_reason": "Known customer, approved by owner",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["credit_limit_overridden"] is True
    _assert_reconciled(w.admin)


def test_idempotent_replay_checks_scope_first(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    q = w.admin.post(
        "/api/sales/quotations",
        headers=w.hdr(w.b2),
        json={"customer_id": w.cust_id, "lines": w.lines()},
    ).json()
    key = {"Idempotency-Key": "conv-b2-1"}
    first = w.admin.post(
        f"/api/sales/quotations/{q['id']}/convert-to-invoice",
        headers={**w.hdr(w.b2), **key},
        json={},
    )
    assert first.status_code == 201, first.text
    # Replaying the same key from B1 must not return the B2 invoice.
    replay = w.admin.post(
        f"/api/sales/quotations/{q['id']}/convert-to-invoice",
        headers={**w.hdr(w.b1), **key},
        json={},
    )
    assert replay.status_code == 404, replay.text
    # Creates are keyed per branch: same key + payload from another branch is no replay.
    for url, body in (
        ("/api/sales/invoices", {"customer_id": w.cust_id, "lines": w.lines()}),
        ("/api/sales/quick-sale", w.quick_sale_body(None)),
    ):
        k = {"Idempotency-Key": f"{url}-b2"}
        r1 = w.admin.post(url, headers={**w.hdr(w.b2), **k}, json=body)
        assert r1.status_code == 201, r1.text
        r2 = w.admin.post(url, headers={**w.hdr(w.b1), **k}, json=body)
        assert r2.status_code in (409, 422), (url, r2.status_code, r2.text)
    _assert_reconciled(w.admin)
