"""Phase 1 part 2b: purchasing, payables, vendor advances, expenses and purchase returns are
branch-aware (documents and journals on the document branch, out-of-scope ids are 404)."""

import uuid
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.enums import ItemType, RecipientType, UserRole
from app.domain.permissions import ROLE_PERMISSIONS
from app.main import app
from app.models.accounting import Account, JournalEntry
from app.models.branch import Branch
from app.models.catalogue import Location
from app.models.payables import Expense, PurchaseReturn, VendorBill, VendorPayment
from app.models.purchasing import PurchaseOrder, PurchaseOrderReceipt
from app.models.vendor_advances import VendorAdvance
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
    Image.new("RGB", (40, 30), (10, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def attachments_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(get_settings(), "attachments_dir_raw", str(tmp_path))
    return tmp_path


@pytest.fixture
def branch_poster(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the (non-group) inventory manager posting rights so branch checks, not missing
    permissions, decide the outcome of their requests."""
    perms = ROLE_PERMISSIONS[UserRole.INVENTORY_MANAGER] | {
        "payables:post",
        "expenses:write",
    }
    monkeypatch.setitem(ROLE_PERMISSIONS, UserRole.INVENTORY_MANAGER, perms)


class World:
    """Head office (B1) + branch B2 with a warehouse, a group admin and a B1-only manager."""

    def __init__(self, db: Session) -> None:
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
            json={
                "recipient_type": RecipientType.VENDOR.value,
                "name": "Shared Vendor",
                "payment_terms_days": 30,
            },
        )
        assert vendor.status_code == 201, vendor.text
        self.vendor_id = vendor.json()["id"]
        item = self.admin.post(
            "/api/items",
            json={
                "sku": "PAN-01",
                "name": "Frying Pan",
                "item_type": ItemType.COMPONENT.value,
                "unit_of_measure": "pcs",
                "unit_cost": "10.00",
            },
        )
        assert item.status_code == 201, item.text
        self.item_id = item.json()["id"]
        self.bank = _acc_id(db, "1010")
        self.op_exp = _acc_id(db, "6000")

    @staticmethod
    def hdr(branch: str) -> dict[str, str]:
        return {"X-Branch-Id": branch}

    def po(self, branch: str, location: str, qty: str = "10") -> dict:
        resp = self.admin.post(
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
        assert resp.status_code == 201, resp.text
        return resp.json()

    def receive(self, branch: str, po: dict, qty: str = "10") -> dict:
        resp = self.admin.post(
            f"/api/purchase-orders/{po['id']}/receive",
            headers=self.hdr(branch),
            json={"lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": qty}]},
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    def expense_bill(self, branch: str, amount: str = "100.00") -> dict:
        resp = self.admin.post(
            "/api/payables/bills",
            headers=self.hdr(branch),
            json={
                "vendor_id": self.vendor_id,
                "post_immediately": True,
                "lines": [
                    {
                        "account_id": self.op_exp,
                        "description": "Shop rent",
                        "quantity": "1",
                        "unit_price": amount,
                    }
                ],
            },
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    def expense_payload(self, location: str | None, amount: str = "25.00") -> dict:
        return {
            "payee_name": "City Power",
            "payment_account_id": self.bank,
            "notes": "Electricity",
            "lines": [
                {"account_id": self.op_exp, "location_id": location, "amount": amount}
            ],
        }


def _assert_reconciled(admin: TestClient) -> None:
    hdr = {"X-Branch-Id": "all"}
    gl = admin.get("/api/accounting/reconcile", headers=hdr).json()
    assert gl["is_balanced"] is True, gl
    assert gl["accounts_reconciled"] is True, gl
    assert Decimal(gl["inventory_gl_variance"]) == Decimal("0"), gl
    ap = admin.get("/api/payables/reconcile", headers=hdr).json()
    assert ap["is_ap_reconciled"] is True, ap
    assert ap["is_grni_reconciled"] is True, ap
    assert ap["is_advances_reconciled"] is True, ap
    inv = admin.get("/api/inventory/reconcile", headers=hdr).json()
    assert inv["is_reconciled"] is True, inv


def _assert_journals_on(db: Session, journal_ids: list[str], branch: str) -> None:
    db.expire_all()
    assert journal_ids
    for jid in journal_ids:
        je = db.get(JournalEntry, uuid.UUID(jid))
        assert je is not None
        assert str(je.branch_id) == branch, je.entry_number
        assert je.lines and all(str(ln.branch_id) == branch for ln in je.lines), je.entry_number


def test_b2_documents_carry_b2_and_are_invisible_to_b1_user(
    client: TestClient,
    db_session: Session,
    branch_poster: None,
    attachments_dir: Path,
) -> None:
    _ = client
    w = World(db_session)
    b2 = w.hdr(w.b2)

    # --- B2 document chain: PO -> receipt -> advance -> bill (auto-applies) -> payment
    po = w.po(w.b2, w.b2_loc)
    assert po["branch_id"] == w.b2 and po["branch_code"] == "B2"
    po = w.receive(w.b2, po)
    receipt = po["receipts"][0]
    assert receipt["branch_id"] == w.b2
    adv = w.admin.post(
        f"/api/purchase-orders/{po['id']}/advances",
        headers=b2,
        json={"amount": "30.00", "payment_account_id": w.bank},
    )
    assert adv.status_code == 201, adv.text
    adv = adv.json()
    assert adv["branch_id"] == w.b2
    bill = w.admin.post(
        "/api/payables/bills",
        headers=b2,
        json={
            "vendor_id": w.vendor_id,
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [
                {
                    "po_receipt_line_id": receipt["lines"][0]["id"],
                    "quantity": "10",
                    "unit_price": "10.00",
                }
            ],
        },
    )
    assert bill.status_code == 201, bill.text
    bill = bill.json()
    assert bill["branch_id"] == w.b2
    assert Decimal(bill["amount_paid"]) == Decimal("30.00")  # advance auto-applied
    pay = w.admin.post(
        "/api/payables/payments",
        headers=b2,
        json={
            "vendor_id": w.vendor_id,
            "payment_account_id": w.bank,
            "allocations": [{"bill_id": bill["id"], "amount_applied": "40.00"}],
        },
    )
    assert pay.status_code == 201, pay.text
    pay = pay.json()
    assert pay["branch_id"] == w.b2
    exp = w.admin.post("/api/expenses", headers=b2, json=w.expense_payload(w.b2_loc))
    assert exp.status_code == 201, exp.text
    exp = exp.json()
    assert exp["branch_id"] == w.b2
    ret = w.admin.post(
        "/api/payables/purchase-returns",
        headers=b2,
        json={
            "vendor_id": w.vendor_id,
            "purchase_order_id": po["id"],
            "vendor_bill_id": bill["id"],
            "reason": "Dented pans",
            "lines": [{"item_id": w.item_id, "quantity": "2"}],
        },
    )
    assert ret.status_code == 201, ret.text
    ret = ret.json()
    assert ret["branch_id"] == w.b2

    # Headers in the DB, and every journal (header + lines) on B2.
    db_session.expire_all()
    for model, doc_id in (
        (PurchaseOrder, po["id"]),
        (PurchaseOrderReceipt, receipt["id"]),
        (VendorAdvance, adv["id"]),
        (VendorBill, bill["id"]),
        (VendorPayment, pay["id"]),
        (Expense, exp["id"]),
        (PurchaseReturn, ret["id"]),
    ):
        row = db_session.get(model, uuid.UUID(doc_id))
        assert row is not None and str(row.branch_id) == w.b2, model.__name__
    advance = w.admin.get(f"/api/vendor-advances/{adv['id']}", headers=b2).json()
    _assert_journals_on(
        db_session,
        [
            receipt["journal_entry_id"],
            adv["journal_entry_id"],
            bill["journal_entry_id"],
            advance["applications"][0]["journal_entry_id"],
            pay["journal_entry_id"],
            exp["journal_entry_id"],
            ret["journal_entry_id"],
        ],
        w.b2,
    )

    # Attachments on the B2 bill and expense.
    att_ids = []
    for kind, doc_id in (("vendor_bill", bill["id"]), ("expense", exp["id"])):
        up = w.admin.post(
            f"/api/attachments/documents/{kind}/{doc_id}",
            headers=b2,
            files={"file": ("invoice.png", _png(), "image/png")},
        )
        assert up.status_code == 201, up.text
        att_ids.append((kind, doc_id, up.json()))

    # --- The B1-only manager sees none of it: lists exclude, details and mutations are 404.
    m = w.mgr
    lists = {
        "/api/purchase-orders": po["id"],
        "/api/payables/bills": bill["id"],
        "/api/payables/payments": pay["id"],
        "/api/vendor-advances": adv["id"],
        "/api/expenses": exp["id"],
        "/api/payables/purchase-returns": ret["id"],
    }
    for url, doc_id in lists.items():
        resp = m.get(url)
        assert resp.status_code == 200, (url, resp.text)
        assert doc_id not in {r["id"] for r in resp.json()}, url
    for url in (
        f"/api/purchase-orders/{po['id']}",
        f"/api/payables/bills/{bill['id']}",
        f"/api/payables/payments/{pay['id']}",
        f"/api/vendor-advances/{adv['id']}",
        f"/api/expenses/{exp['id']}",
        f"/api/payables/purchase-returns/{ret['id']}",
    ):
        assert m.get(url).status_code == 404, url
    vendors = m.get("/api/payables/vendors").json()
    shared = next(v for v in vendors if v["recipient"]["id"] == w.vendor_id)
    assert Decimal(shared["open_ap_balance"]) == Decimal("0")  # B2 AP is not B1's

    reason = {"reason": "Not mine"}
    mutations = [
        (
            f"/api/purchase-orders/{po['id']}/receive",
            {"lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": "1"}]},
        ),
        (f"/api/purchase-orders/{po['id']}/cancel", {"reason": "x"}),
        (f"/api/purchase-orders/{po['id']}/advances", {"amount": "1.00"}),
        (f"/api/payables/bills/{bill['id']}/post", {}),
        (f"/api/payables/bills/{bill['id']}/reverse", reason),
        (f"/api/payables/payments/{pay['id']}/reverse", reason),
        (f"/api/vendor-advances/{adv['id']}/refund", {}),
        (f"/api/vendor-advances/{adv['id']}/reverse", reason),
        (
            f"/api/vendor-advances/applications/{advance['applications'][0]['id']}/reverse",
            {},
        ),
        (f"/api/expenses/{exp['id']}/reverse", reason),
        (f"/api/payables/purchase-returns/{ret['id']}/reverse", reason),
    ]
    for url, body in mutations:
        resp = m.post(url, json=body)
        assert resp.status_code == 404, (url, resp.status_code, resp.text)
    resp = m.put(f"/api/expenses/{exp['id']}", json=w.expense_payload(None, "99.00"))
    assert resp.status_code == 404, resp.text
    # A payment from B1 allocating to the B2 bill: the bill is unknown to this user.
    resp = m.post(
        "/api/payables/payments",
        json={
            "vendor_id": w.vendor_id,
            "payment_account_id": w.bank,
            "allocations": [{"bill_id": bill["id"], "amount_applied": "1.00"}],
        },
    )
    assert resp.status_code == 404, resp.text

    # Attachments of the B2 bill / expense: 404 to list, download, upload and delete.
    for kind, doc_id, att in att_ids:
        assert m.get(f"/api/attachments/documents/{kind}/{doc_id}").status_code == 404
        assert m.get(att["file_url"]).status_code == 404
        assert m.delete(att["file_url"]).status_code == 404
        up = m.post(
            f"/api/attachments/documents/{kind}/{doc_id}",
            files={"file": ("x.png", _png(), "image/png")},
        )
        assert up.status_code == 404
    folders = m.get("/api/attachments/folders").json()
    assert all(not month["vendors"] for month in folders), folders
    # The group admin still opens the files without a branch header (as <img src> does).
    assert w.admin.get(att_ids[0][2]["file_url"]).status_code == 200

    # Nothing changed on B2.
    still = w.admin.get(f"/api/payables/bills/{bill['id']}", headers=b2).json()
    assert Decimal(still["amount_paid"]) == Decimal("70.00")
    _assert_reconciled(w.admin)


def test_all_branches_lists_both_and_rejects_writes(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    all_hdr = w.hdr("all")
    b1_bill = w.expense_bill(w.b1, "50.00")
    b2_bill = w.expense_bill(w.b2, "70.00")
    w.po(w.b1, w.b1_loc)
    w.po(w.b2, w.b2_loc)
    b2_exp = w.admin.post(
        "/api/expenses", headers=w.hdr(w.b2), json=w.expense_payload(w.b2_loc)
    )
    assert b2_exp.status_code == 201, b2_exp.text

    bills = w.admin.get("/api/payables/bills", headers=all_hdr).json()
    codes = {b["id"]: b["branch_code"] for b in bills}
    assert codes[b1_bill["id"]] == "HO" and codes[b2_bill["id"]] == "B2"
    pos = w.admin.get("/api/purchase-orders", headers=all_hdr).json()
    assert {p["branch_code"] for p in pos} == {"HO", "B2"}
    assert {e["branch_code"] for e in w.admin.get("/api/expenses", headers=all_hdr).json()} == {
        "B2"
    }
    # A single-branch view shows only that branch.
    only_b1 = w.admin.get("/api/payables/bills", headers=w.hdr(w.b1)).json()
    assert {b["id"] for b in only_b1} == {b1_bill["id"]}
    vendors = w.admin.get("/api/payables/vendors", headers=all_hdr).json()
    shared = next(v for v in vendors if v["recipient"]["id"] == w.vendor_id)
    assert Decimal(shared["open_ap_balance"]) == Decimal("120.00")

    # Writes under "All branches" are 422.
    po_body = {
        "vendor_id": w.vendor_id,
        "destination_location_id": w.b1_loc,
        "submit_immediately": True,
        "items": [{"item_id": w.item_id, "quantity_ordered": "1", "unit_cost": "1.00"}],
    }
    writes = [
        ("/api/purchase-orders", po_body),
        (
            "/api/payables/bills",
            {
                "vendor_id": w.vendor_id,
                "lines": [
                    {"account_id": w.op_exp, "description": "x", "quantity": "1",
                     "unit_price": "1.00"}
                ],
            },
        ),
        (
            "/api/payables/payments",
            {
                "vendor_id": w.vendor_id,
                "allocations": [{"bill_id": b1_bill["id"], "amount_applied": "1.00"}],
            },
        ),
        ("/api/expenses", w.expense_payload(None)),
        (
            "/api/payables/purchase-returns",
            {
                "vendor_id": w.vendor_id,
                "reason": "Broken",
                "lines": [{"item_id": w.item_id, "quantity": "1"}],
            },
        ),
        (f"/api/payables/bills/{b1_bill['id']}/reverse", {"reason": "Wrong"}),
    ]
    for url, body in writes:
        resp = w.admin.post(url, headers=all_hdr, json=body)
        assert resp.status_code == 422, (url, resp.status_code, resp.text)
        assert "branch" in resp.json()["detail"].lower()
    _assert_reconciled(w.admin)


def test_cross_branch_references_are_rejected(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    b1, b2 = w.hdr(w.b1), w.hdr(w.b2)
    po = w.po(w.b2, w.b2_loc)
    item_line = {"po_item_id": po["items"][0]["id"], "quantity_received": "4"}

    # PO receipt: the PO is invisible from B1 (404); from B2 into a B1 location is 422.
    resp = w.admin.post(
        f"/api/purchase-orders/{po['id']}/receive", headers=b1, json={"lines": [item_line]}
    )
    assert resp.status_code == 404, resp.text
    resp = w.admin.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=b2,
        json={"location_id": w.b1_loc, "lines": [item_line]},
    )
    assert resp.status_code == 422, resp.text
    # A B2 PO cannot point at a B1 destination either.
    resp = w.admin.post(
        "/api/purchase-orders",
        headers=b2,
        json={
            "vendor_id": w.vendor_id,
            "destination_location_id": w.b1_loc,
            "items": [{"item_id": w.item_id, "quantity_ordered": "1", "unit_cost": "1.00"}],
        },
    )
    assert resp.status_code == 422, resp.text
    po = w.receive(w.b2, po, "4")
    rl_id = po["receipts"][0]["lines"][0]["id"]

    # Advance on the B2 PO; a B1 bill may not reference that PO or its receipt.
    adv = w.admin.post(
        f"/api/purchase-orders/{po['id']}/advances",
        headers=b2,
        json={"amount": "20.00", "payment_account_id": w.bank},
    ).json()
    for body in (
        {"purchase_order_id": po["id"]},
        {},
    ):
        resp = w.admin.post(
            "/api/payables/bills",
            headers=b1,
            json={
                "vendor_id": w.vendor_id,
                "post_immediately": True,
                **body,
                "lines": [{"po_receipt_line_id": rl_id, "quantity": "4", "unit_price": "10.00"}],
            },
        )
        assert resp.status_code == 422, resp.text
    # Advances apply only to bills of their branch: a B1 bill is unknown under B2 (404),
    # and auto-apply on a B1 bill never touches the B2 advance.
    b1_bill = w.expense_bill(w.b1, "15.00")
    resp = w.admin.post(
        f"/api/vendor-advances/{adv['id']}/apply", headers=b2, json={"bill_id": b1_bill["id"]}
    )
    assert resp.status_code == 404, resp.text
    resp = w.admin.post(
        f"/api/vendor-advances/{adv['id']}/apply", headers=b1, json={"bill_id": b1_bill["id"]}
    )
    assert resp.status_code == 404, resp.text
    still = w.admin.get(f"/api/vendor-advances/{adv['id']}", headers=b2).json()
    assert Decimal(still["amount_applied"]) == Decimal("0")
    # The B2 bill for the receipt picks the advance up.
    b2_bill = w.admin.post(
        "/api/payables/bills",
        headers=b2,
        json={
            "vendor_id": w.vendor_id,
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [{"po_receipt_line_id": rl_id, "quantity": "4", "unit_price": "10.00"}],
        },
    )
    assert b2_bill.status_code == 201, b2_bill.text
    b2_bill = b2_bill.json()
    assert Decimal(b2_bill["amount_paid"]) == Decimal("20.00")

    # Payments: one payment cannot mix branches; another branch's bill is 422 for a user who
    # can access it.
    resp = w.admin.post(
        "/api/payables/payments",
        headers=b2,
        json={
            "vendor_id": w.vendor_id,
            "payment_account_id": w.bank,
            "allocations": [
                {"bill_id": b2_bill["id"], "amount_applied": "5.00"},
                {"bill_id": b1_bill["id"], "amount_applied": "5.00"},
            ],
        },
    )
    assert resp.status_code == 422, resp.text
    reloaded = w.admin.get(f"/api/payables/bills/{b2_bill['id']}", headers=b2).json()
    assert Decimal(reloaded["amount_paid"]) == Decimal("20.00")  # rolled back

    # Purchase return: the B2 bill from B1 is 422; a B1 location for a B2 return is 422.
    resp = w.admin.post(
        "/api/payables/purchase-returns",
        headers=b1,
        json={
            "vendor_id": w.vendor_id,
            "vendor_bill_id": b2_bill["id"],
            "reason": "Wrong size",
            "lines": [{"item_id": w.item_id, "quantity": "1"}],
        },
    )
    assert resp.status_code == 422, resp.text
    resp = w.admin.post(
        "/api/payables/purchase-returns",
        headers=b2,
        json={
            "vendor_id": w.vendor_id,
            "purchase_order_id": po["id"],
            "location_id": w.b1_loc,
            "reason": "Wrong size",
            "lines": [{"item_id": w.item_id, "quantity": "1"}],
        },
    )
    assert resp.status_code == 422, resp.text

    # Expense lines must use locations of the expense's branch.
    resp = w.admin.post("/api/expenses", headers=b2, json=w.expense_payload(w.b1_loc))
    assert resp.status_code == 422, resp.text
    _assert_reconciled(w.admin)


def test_expense_correction_keeps_branch(client: TestClient, db_session: Session) -> None:
    _ = client
    w = World(db_session)
    b2 = w.hdr(w.b2)
    exp = w.admin.post("/api/expenses", headers=b2, json=w.expense_payload(w.b2_loc)).json()
    assert exp["branch_id"] == w.b2

    # Editing from another branch (or "all") does not reach the expense.
    resp = w.admin.put(
        f"/api/expenses/{exp['id']}", headers=w.hdr(w.b1), json=w.expense_payload(None, "30")
    )
    assert resp.status_code == 404, resp.text
    resp = w.admin.put(
        f"/api/expenses/{exp['id']}", headers=w.hdr("all"), json=w.expense_payload(None, "30")
    )
    assert resp.status_code == 422, resp.text

    corrected = w.admin.put(
        f"/api/expenses/{exp['id']}",
        headers=b2,
        json={**w.expense_payload(w.b2_loc, "30.00"), "edit_reason": "Meter re-read"},
    )
    assert corrected.status_code == 200, corrected.text
    corrected = corrected.json()
    assert corrected["id"] != exp["id"]
    assert corrected["branch_id"] == w.b2
    original = w.admin.get(f"/api/expenses/{exp['id']}", headers=b2).json()
    assert original["status"] == "reversed"
    _assert_journals_on(
        db_session,
        [
            exp["journal_entry_id"],
            original["reversal_journal_entry_id"],
            corrected["journal_entry_id"],
        ],
        w.b2,
    )
    _assert_reconciled(w.admin)


def test_idempotent_replay_checks_scope_first(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    po = w.po(w.b2, w.b2_loc)
    body = {"lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": "2"}]}
    key = {"Idempotency-Key": "rcv-b2-1"}
    first = w.admin.post(
        f"/api/purchase-orders/{po['id']}/receive", headers={**w.hdr(w.b2), **key}, json=body
    )
    assert first.status_code == 200, first.text
    # Replaying the same key from B1 must not return the B2 PO.
    replay = w.admin.post(
        f"/api/purchase-orders/{po['id']}/receive", headers={**w.hdr(w.b1), **key}, json=body
    )
    assert replay.status_code == 404, replay.text
    # Expense create keyed per branch: the same key + payload from another branch is no replay.
    payload = w.expense_payload(None)
    ekey = {"Idempotency-Key": "exp-b2-1"}
    e1 = w.admin.post("/api/expenses", headers={**w.hdr(w.b2), **ekey}, json=payload)
    assert e1.status_code == 201, e1.text
    e2 = w.admin.post("/api/expenses", headers={**w.hdr(w.b1), **ekey}, json=payload)
    assert e2.status_code != 201 or e2.json()["id"] != e1.json()["id"]
    assert e2.status_code in (409, 422), e2.text
