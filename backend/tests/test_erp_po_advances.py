"""Vendor advances on purchase orders: posting, caps, auto-apply to bills, un-apply,
refund, reversal, permissions and subledger-to-GL reconciliation."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import ItemType, RecipientType, UserRole, VendorBillStatus
from app.main import app
from app.models.accounting import Account
from app.models.catalogue import Location
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import login_client, make_user

D = Decimal


def _client(username: str) -> TestClient:
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    return tc


def _setup(admin: TestClient, db: Session, sku: str) -> tuple[dict, dict, str]:
    bootstrap_accounting_defaults(db)
    db.commit()
    loc = db.scalar(select(Location).where(Location.code == "MAIN"))
    assert loc is not None
    vendor = admin.post(
        "/api/recipients",
        json={"recipient_type": RecipientType.VENDOR.value, "name": f"Vendor {sku}"},
    )
    assert vendor.status_code == 201, vendor.text
    item = admin.post(
        "/api/items",
        json={
            "sku": sku,
            "name": f"Item {sku}",
            "item_type": ItemType.COMPONENT.value,
            "unit_of_measure": "pcs",
            "unit_cost": "100.00",
        },
    )
    assert item.status_code == 201, item.text
    return vendor.json(), item.json(), str(loc.id)


def _create_po(
    c: TestClient,
    vendor: dict | None,
    item: dict,
    loc_id: str,
    *,
    qty: str = "10",
    cost: str = "100.00",
    submit: bool = True,
    advance: dict | None = None,
    headers: dict | None = None,
):  # type: ignore[no-untyped-def]
    body: dict = {
        "destination_location_id": loc_id,
        "submit_immediately": submit,
        "items": [{"item_id": item["id"], "quantity_ordered": qty, "unit_cost": cost}],
    }
    if vendor is not None:
        body["vendor_id"] = vendor["id"]
    else:
        body["supplier_name"] = "Walk-in Supplier"
    if advance is not None:
        body["advance"] = advance
    return c.post("/api/purchase-orders", json=body, headers=headers or {})


def _balance(db: Session, code: str) -> Decimal:
    db.expire_all()
    acc = db.scalar(select(Account).where(Account.code == code))
    assert acc is not None
    return D(acc.current_balance)


def _assert_reconciled(admin: TestClient) -> None:
    gl = admin.get("/api/accounting/reconcile").json()
    assert gl["is_balanced"] is True, gl
    assert gl["accounts_reconciled"] is True, gl
    ap = admin.get("/api/payables/reconcile").json()
    assert ap["is_ap_reconciled"] is True, ap
    assert ap["is_grni_reconciled"] is True, ap
    assert ap["is_advances_reconciled"] is True, ap


def _receive_and_bill(admin: TestClient, po: dict, *, apply: bool = True) -> dict:
    po = admin.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "lines": [
                {"po_item_id": po["items"][0]["id"], "quantity_received": po["items"][0][
                    "quantity_ordered"
                ]}
            ]
        },
    ).json()
    rl = po["receipts"][0]["lines"][0]
    bill = admin.post(
        "/api/payables/bills",
        json={
            "vendor_id": po["vendor_id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "apply_po_advances": apply,
            "lines": [
                {
                    "po_receipt_line_id": rl["id"],
                    "quantity": rl["quantity_received"],
                    "unit_price": rl["unit_cost"],
                }
            ],
        },
    )
    assert bill.status_code == 201, bill.text
    return bill.json()


def test_advance_with_new_po_auto_applies_to_bill_and_reconciles(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="adv_admin", role=UserRole.ADMIN)
    admin = _client("adv_admin")
    vendor, item, loc = _setup(admin, db_session, "ADV-01")

    resp = _create_po(
        admin, vendor, item, loc,
        advance={"amount": "300.00", "payment_method": "bank_transfer", "reference_number": "TT-1"},
    )
    assert resp.status_code == 201, resp.text
    po = resp.json()
    assert D(po["total_cost"]) == D("1000")
    assert D(po["advance_paid"]) == D("300")
    assert D(po["advance_available"]) == D("300")
    assert D(po["amount_due"]) == D("700")
    assert len(po["advances"]) == 1
    assert po["advances"][0]["advance_number"].startswith("QST-ADV-")
    assert _balance(db_session, "1450") == D("300")

    listed = next(p for p in admin.get("/api/purchase-orders").json() if p["id"] == po["id"])
    assert D(listed["amount_due"]) == D("700")
    vendors = admin.get("/api/payables/vendors").json()
    assert D(next(v for v in vendors if v["recipient"]["id"] == vendor["id"])[
        "open_advance_balance"
    ]) == D("300")
    _assert_reconciled(admin)

    bill = _receive_and_bill(admin, po)
    assert bill["status"] == VendorBillStatus.PARTIALLY_PAID.value
    assert D(bill["amount_paid"]) == D("300")
    assert D(bill["balance_due"]) == D("700")
    assert len(bill["advance_applications"]) == 1
    assert _balance(db_session, "1450") == D("0")

    po_after = admin.get(f"/api/purchase-orders/{po['id']}").json()
    assert D(po_after["advance_applied"]) == D("300")
    assert D(po_after["advance_available"]) == D("0")
    assert po_after["advances"][0]["status"] == "settled"
    # Applied advance is not counted twice: due is still the unpaid 700 on the bill.
    assert D(po_after["bills_settled"]) == D("300")
    assert D(po_after["amount_due"]) == D("700")

    pay = admin.post(
        "/api/payables/payments",
        json={
            "vendor_id": vendor["id"],
            "payment_method": "bank_transfer",
            "allocations": [{"bill_id": bill["id"], "amount_applied": "700.00"}],
        },
    )
    assert pay.status_code == 201, pay.text
    assert admin.get(f"/api/payables/bills/{bill['id']}").json()["status"] == "paid"
    # Bill payments count towards the PO's due; nothing is left to pre-pay.
    po_paid = admin.get(f"/api/purchase-orders/{po['id']}").json()
    assert D(po_paid["bills_settled"]) == D("1000")
    assert D(po_paid["amount_due"]) == D("0")
    extra = admin.post(f"/api/purchase-orders/{po['id']}/advances", json={"amount": "1.00"})
    assert extra.status_code == 409, extra.text
    _assert_reconciled(admin)


def test_advance_cap_permissions_idempotency_and_cancel_guard(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="cap_admin", role=UserRole.ADMIN)
    make_user(db_session, username="cap_mgr", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="cap_op", role=UserRole.OPERATOR)
    admin, mgr, op = _client("cap_admin"), _client("cap_mgr"), _client("cap_op")
    vendor, item, loc = _setup(admin, db_session, "ADV-02")
    adv = {"amount": "100.00"}

    # Draft PO or manual supplier cannot carry an advance; nothing is created.
    assert _create_po(admin, vendor, item, loc, submit=False, advance=adv).status_code == 422
    assert _create_po(admin, None, item, loc, advance=adv).status_code == 422
    assert admin.get("/api/purchase-orders").json() == []

    po = _create_po(admin, vendor, item, loc, qty="5").json()  # total 500
    url = f"/api/purchase-orders/{po['id']}/advances"

    # Inventory Manager may record advances; Operator may not.
    assert op.post(url, json={"amount": "50"}).status_code == 403
    first = mgr.post(url, json={"amount": "400"}, headers={"Idempotency-Key": "adv-cap-1"})
    assert first.status_code == 201, first.text
    again = mgr.post(url, json={"amount": "400"}, headers={"Idempotency-Key": "adv-cap-1"})
    assert again.status_code == 201
    assert again.json()["id"] == first.json()["id"]

    # Cap: only 100 left on a 500 order.
    over = mgr.post(url, json={"amount": "200"})
    assert over.status_code == 409, over.text
    second = mgr.post(url, json={"amount": "100"})
    assert second.status_code == 201, second.text
    detail = admin.get(f"/api/purchase-orders/{po['id']}").json()
    assert D(detail["advance_paid"]) == D("500")
    assert D(detail["amount_due"]) == D("0")
    assert len(detail["advances"]) == 2

    # 1450 is a control account: it cannot be used as a free offset.
    acc_1450 = db_session.scalar(select(Account).where(Account.code == "1450"))
    assert acc_1450 is not None
    bank_txn = admin.post(
        "/api/banking/transactions",
        json={
            "transaction_type": "withdrawal",
            "bank_account_id": str(
                db_session.scalar(select(Account.id).where(Account.code == "1000"))
            ),
            "offset_account_id": str(acc_1450.id),
            "amount": "10.00",
            "description": "should be blocked",
        },
    )
    assert bank_txn.status_code in (409, 422), bank_txn.text

    # Cannot cancel while advance is unused.
    cancel_url = f"/api/purchase-orders/{po['id']}/cancel"
    assert admin.post(cancel_url, json={"reason": "vendor out"}).status_code == 409

    # Reverse one (never used), refund the other.
    rev = admin.post(
        f"/api/vendor-advances/{first.json()['id']}/reverse", json={"reason": "wrong amount"}
    )
    assert rev.status_code == 200, rev.text
    assert rev.json()["status"] == "reversed"
    ref = mgr.post(f"/api/vendor-advances/{second.json()['id']}/refund", json={})
    assert ref.status_code == 200, ref.text
    assert D(ref.json()["amount_refunded"]) == D("100")
    refund_url = f"/api/vendor-advances/{second.json()['id']}/refund"
    assert mgr.post(refund_url, json={}).status_code == 409

    detail = admin.get(f"/api/purchase-orders/{po['id']}").json()
    assert D(detail["advance_paid"]) == D("100")
    assert D(detail["advance_available"]) == D("0")
    assert D(detail["amount_due"]) == D("500")
    assert _balance(db_session, "1450") == D("0")
    assert admin.post(cancel_url, json={"reason": "vendor out"}).status_code == 200
    _assert_reconciled(admin)


def test_unapply_manual_apply_and_bill_reversal_guard(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="un_admin", role=UserRole.ADMIN)
    admin = _client("un_admin")
    vendor, item, loc = _setup(admin, db_session, "ADV-03")

    po = _create_po(admin, vendor, item, loc, qty="2", advance={"amount": "200.00"}).json()
    adv_id = po["advances"][0]["id"]

    # Opt out of auto-apply: the advance stays available.
    bill = _receive_and_bill(admin, po, apply=False)
    assert bill["status"] == VendorBillStatus.POSTED.value
    assert bill["advance_applications"] == []

    applied = admin.post(f"/api/vendor-advances/{adv_id}/apply", json={"bill_id": bill["id"]})
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "settled"
    bill = admin.get(f"/api/payables/bills/{bill['id']}").json()
    assert bill["status"] == VendorBillStatus.PAID.value
    _assert_reconciled(admin)

    # Over-applying, reversing a used advance and reversing a bill paid by advance all fail.
    assert (
        admin.post(f"/api/vendor-advances/{adv_id}/apply", json={"bill_id": bill["id"]})
        .status_code
        == 409
    )
    assert (
        admin.post(f"/api/vendor-advances/{adv_id}/reverse", json={"reason": "x-x"}).status_code
        == 409
    )
    assert (
        admin.post(f"/api/payables/bills/{bill['id']}/reverse", json={"reason": "wrong"})
        .status_code
        == 409
    )

    app_id = bill["advance_applications"][0]["id"]
    un = admin.post(f"/api/vendor-advances/applications/{app_id}/reverse", json={})
    assert un.status_code == 200, un.text
    assert D(un.json()["amount_available"]) == D("200")
    assert (
        admin.post(f"/api/vendor-advances/applications/{app_id}/reverse", json={}).status_code
        == 409
    )
    bill = admin.get(f"/api/payables/bills/{bill['id']}").json()
    assert bill["status"] == VendorBillStatus.POSTED.value
    assert D(bill["balance_due"]) == D("200")
    assert bill["advance_applications"][0]["is_reversed"] is True
    _assert_reconciled(admin)

    # Now the bill and the advance can both be reversed cleanly.
    rb = admin.post(f"/api/payables/bills/{bill['id']}/reverse", json={"reason": "wrong bill"})
    assert rb.status_code == 200, rb.text
    ra = admin.post(f"/api/vendor-advances/{adv_id}/reverse", json={"reason": "duplicate"})
    assert ra.status_code == 200, ra.text
    assert _balance(db_session, "1450") == D("0")
    _assert_reconciled(admin)
