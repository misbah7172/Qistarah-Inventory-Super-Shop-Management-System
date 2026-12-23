"""Phase 2 ERP tests: PO Receiving GL, Bills, Payments, Expenses, Purchase Returns."""

import uuid
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import (
    ItemType,
    MovementType,
    RecipientType,
    SerialStatus,
    UserRole,
    VendorBillStatus,
)
from app.main import app
from app.models.accounting import Account
from app.models.catalogue import Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import SerialUnit
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import login_client, make_user


def _make_role_client(username: str) -> TestClient:
    """Create an isolated TestClient sharing the fixture DB override for concurrent roles."""
    tc = TestClient(app)
    hdrs = login_client(tc, username)
    tc.headers.update(hdrs)
    return tc


def _seed_item_and_vendor(
    admin_client: TestClient,
    db: Session,
    *,
    sku: str = "CMP-P2-01",
    is_serialized: bool = False,
) -> tuple[dict, dict, str]:
    bootstrap_accounting_defaults(db)
    db.commit()

    main_loc = db.scalar(select(Location).where(Location.code == "MAIN"))
    assert main_loc is not None

    v_resp = admin_client.post(
        "/api/recipients",
        json={
            "recipient_type": RecipientType.VENDOR.value,
            "name": f"Vendor-{sku}",
            "company_name": f"Vendor {sku} Corp",
            "payment_terms_days": 15,
            "tax_number": "TAX-8899",
        },
    )
    assert v_resp.status_code == 201, v_resp.text

    item_resp = admin_client.post(
        "/api/items",
        json={
            "sku": sku,
            "name": f"Item {sku}",
            "item_type": ItemType.COMPONENT.value,
            "unit_of_measure": "pcs",
            "is_serialized": is_serialized,
            "unit_cost": "10.00",
        },
    )
    assert item_resp.status_code == 201, item_resp.text
    return v_resp.json(), item_resp.json(), str(main_loc.id)


def _acc_id(db: Session, code: str) -> str:
    acc = db.scalar(select(Account).where(Account.code == code))
    assert acc is not None, f"Account {code} not seeded"
    return str(acc.id)


def _assert_all_reconciled(admin_client: TestClient) -> None:
    gl = admin_client.get("/api/accounting/reconcile")
    assert gl.status_code == 200, gl.text
    gl_data = gl.json()
    assert gl_data["is_balanced"] is True, gl_data
    assert gl_data["accounts_reconciled"] is True, gl_data
    assert Decimal(gl_data["inventory_gl_variance"]) == Decimal("0"), gl_data

    ap = admin_client.get("/api/payables/reconcile")
    assert ap.status_code == 200, ap.text
    ap_data = ap.json()
    assert ap_data["is_ap_reconciled"] is True, ap_data
    assert ap_data["is_grni_reconciled"] is True, ap_data


def test_po_receiving_gl_idempotency_and_authorized_over_receive(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="p2_admin", role=UserRole.ADMIN)
    make_user(db_session, username="p2_mgr", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="p2_op", role=UserRole.OPERATOR)

    admin_c = _make_role_client("p2_admin")
    mgr_c = _make_role_client("p2_mgr")
    op_c = _make_role_client("p2_op")

    vendor, item, loc_id = _seed_item_and_vendor(
        admin_c, db_session, sku="CMP-PO-GL"
    )

    po_resp = admin_c.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor["id"],
            "destination_location_id": loc_id,
            "submit_immediately": True,
            "items": [{"item_id": item["id"], "quantity_ordered": "10", "unit_cost": "10.00"}],
        },
    )
    assert po_resp.status_code == 201, po_resp.text
    po = po_resp.json()
    po_item_id = po["items"][0]["id"]

    # Operator partially receives 6 units -> automatic GL Dr Inventory / Cr GRNI
    idem_headers = {"Idempotency-Key": "po-recv-6-unique"}
    rcv1 = op_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=idem_headers,
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "6"}]},
    )
    assert rcv1.status_code == 200, rcv1.text
    rcv1_data = rcv1.json()
    assert Decimal(rcv1_data["items"][0]["quantity_received"]) == Decimal("6")
    assert Decimal(rcv1_data["items"][0]["quantity_unbilled"]) == Decimal("6")
    assert rcv1_data["receipts"][0]["journal_entry_id"] is not None

    # Duplicate retry returns cached response without duplicate stock or GL entries
    rcv_dup = op_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=idem_headers,
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "6"}]},
    )
    assert rcv_dup.status_code == 200
    assert len(rcv_dup.json()["receipts"]) == 1

    # Conflicting payload with same key -> 409
    rcv_conflict = op_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        headers=idem_headers,
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "5"}]},
    )
    assert rcv_conflict.status_code == 409

    # Over-receive (6 more when 4 remaining):
    # - Without flag -> 409
    # - Operator with flag -> 403
    # - Manager with flag missing reason -> 422
    # - Manager with flag + reason -> 200 (rule 3.b)
    no_flag = mgr_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "6"}]},
    )
    assert no_flag.status_code == 409

    op_over = op_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "allow_over_receive": True,
            "over_receive_reason": "Extra units shipped",
            "lines": [{"po_item_id": po_item_id, "quantity_received": "6"}],
        },
    )
    assert op_over.status_code == 403

    mgr_no_reason = mgr_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "allow_over_receive": True,
            "lines": [{"po_item_id": po_item_id, "quantity_received": "6"}],
        },
    )
    assert mgr_no_reason.status_code == 422

    mgr_ok = mgr_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "allow_over_receive": True,
            "over_receive_reason": "Vendor included 2 bonus units approved",
            "lines": [{"po_item_id": po_item_id, "quantity_received": "6"}],
        },
    )
    assert mgr_ok.status_code == 200, mgr_ok.text
    over_data = mgr_ok.json()
    assert over_data["status"] == "received"
    assert Decimal(over_data["items"][0]["quantity_received"]) == Decimal("12")
    assert over_data["receipts"][0]["over_received_approved_by"] is not None

    _assert_all_reconciled(admin_c)


def test_vendor_bill_3way_match_retroactive_wac_reval_and_qty_override(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="bill_admin", role=UserRole.ADMIN)
    make_user(db_session, username="bill_mgr", role=UserRole.INVENTORY_MANAGER)
    admin_c = _make_role_client("bill_admin")
    mgr_c = _make_role_client("bill_mgr")

    vendor, item, main_loc_id = _seed_item_and_vendor(
        admin_c, db_session, sku="CMP-WAC-REV"
    )
    sub_loc = admin_c.post(
        "/api/locations",
        json={"code": "SUB-WH", "name": "Branch Warehouse"},
    )
    assert sub_loc.status_code == 201, sub_loc.text
    sub_loc_id = sub_loc.json()["id"]

    # Receive 10 units into MAIN @ $10.00 -> Dr Inventory $100 / Cr GRNI $100
    po = admin_c.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor["id"],
            "destination_location_id": main_loc_id,
            "submit_immediately": True,
            "items": [{"item_id": item["id"], "quantity_ordered": "10", "unit_cost": "10.00"}],
        },
    ).json()
    po_item_id = po["items"][0]["id"]
    po = admin_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "10"}]},
    ).json()
    rl_id = po["receipts"][0]["lines"][0]["id"]

    # Transfer 4 from MAIN -> SUB-WH (Dispatch -> In-Transit -> Receive), leaving 6 @ $10 in MAIN
    tr_resp = admin_c.post(
        "/api/transfers",
        json={
            "source_location_id": main_loc_id,
            "dest_location_id": sub_loc_id,
            "notes": "Move stock to branch before vendor bill arrives",
            "dispatch_immediately": True,
            "lines": [{"item_id": item["id"], "quantity": "4"}],
        },
    )
    assert tr_resp.status_code == 201, tr_resp.text
    tr_doc = tr_resp.json()
    tr_rcv = admin_c.post(
        f"/api/transfers/{tr_doc['id']}/receive",
        json={
            "lines": [
                {
                    "transfer_line_id": tr_doc["lines"][0]["id"],
                    "quantity_received": "4",
                }
            ]
        },
    )
    assert tr_rcv.status_code == 200, tr_rcv.text

    # Vendor Bill arrives for all 10 units @ $12.00 (+$2.00/unit variance = +$20 total)
    bill_resp = admin_c.post(
        "/api/payables/bills",
        headers={"Idempotency-Key": "bill-wac-1"},
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "vendor_invoice_number": "INV-9001",
            "post_immediately": True,
            "lines": [
                {
                    "po_receipt_line_id": rl_id,
                    "quantity": "10",
                    "unit_price": "12.00",
                }
            ],
        },
    )
    assert bill_resp.status_code == 201, bill_resp.text
    bill = bill_resp.json()
    assert bill["status"] == VendorBillStatus.POSTED.value
    assert bill["has_discrepancy"] is True
    ln = bill["lines"][0]
    assert ln["price_discrepancy"] is True
    assert ln["qty_discrepancy"] is False
    assert Decimal(ln["inventory_reval_amount"]) == Decimal("12.0000")
    assert Decimal(ln["ppv_amount"]) == Decimal("8.0000")

    main_bal = db_session.scalar(
        select(InventoryBalance).where(
            InventoryBalance.item_id == uuid.UUID(item["id"]),
            InventoryBalance.location_id == uuid.UUID(main_loc_id),
        )
    )
    sub_bal = db_session.scalar(
        select(InventoryBalance).where(
            InventoryBalance.item_id == uuid.UUID(item["id"]),
            InventoryBalance.location_id == uuid.UUID(sub_loc_id),
        )
    )
    assert main_bal is not None and main_bal.unit_cost == Decimal("12.0000")
    assert sub_bal is not None and sub_bal.unit_cost == Decimal("10.0000")

    _assert_all_reconciled(admin_c)

    # Reverse posted bill -> WAC in MAIN rolls back to $10.00, GRNI restored to $100
    rev_bill = admin_c.post(
        f"/api/payables/bills/{bill['id']}/reverse",
        json={"reason": "Incorrect vendor invoice price"},
    )
    assert rev_bill.status_code == 200, rev_bill.text
    assert rev_bill.json()["status"] == VendorBillStatus.REVERSED.value
    db_session.expire_all()
    main_bal_after = db_session.scalar(
        select(InventoryBalance).where(
            InventoryBalance.item_id == uuid.UUID(item["id"]),
            InventoryBalance.location_id == uuid.UUID(main_loc_id),
        )
    )
    assert main_bal_after is not None and main_bal_after.unit_cost == Decimal("10.0000")
    _assert_all_reconciled(admin_c)

    # Quantity discrepancy (Rule 2.b): Draft bill for 12 units against 10 received
    draft_resp = mgr_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": False,
            "lines": [{"po_receipt_line_id": rl_id, "quantity": "12", "unit_price": "10.00"}],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    draft_id = draft_resp.json()["id"]
    assert draft_resp.json()["lines"][0]["qty_discrepancy"] is True

    assert (
        mgr_c.patch(
            f"/api/payables/bills/{draft_id}",
            json={"notes": "Reviewed with warehouse"},
        ).status_code
        == 200
    )

    assert mgr_c.post(f"/api/payables/bills/{draft_id}/post", json={}).status_code == 403
    assert admin_c.post(f"/api/payables/bills/{draft_id}/post", json={}).status_code == 409

    post_ok = admin_c.post(
        f"/api/payables/bills/{draft_id}/post",
        json={
            "allow_discrepancy_override": True,
            "discrepancy_override_reason": "Vendor billed 2 in-transit units ahead of truck",
        },
    )
    assert post_ok.status_code == 200, post_ok.text
    posted = post_ok.json()
    assert Decimal(posted["lines"][0]["matched_receipt_qty"]) == Decimal("10")
    assert Decimal(posted["lines"][0]["unreceived_excess_qty"]) == Decimal("2")

    assert (
        admin_c.patch(f"/api/payables/bills/{draft_id}", json={"notes": "hack"}).status_code == 409
    )
    assert admin_c.delete(f"/api/payables/bills/{draft_id}").status_code == 409

    _assert_all_reconciled(admin_c)


def test_partial_multi_bill_payments_reconciliation_and_reversal(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="pay_admin", role=UserRole.ADMIN)
    admin_c = _make_role_client("pay_admin")

    vendor, _item, _loc = _seed_item_and_vendor(
        admin_c, db_session, sku="CMP-PAY"
    )
    exp_acc_id = _acc_id(db_session, "6000")
    bank_acc_id = _acc_id(db_session, "1010")

    b1 = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "post_immediately": True,
            "lines": [
                {
                    "account_id": exp_acc_id,
                    "description": "Cloud Server Hosting",
                    "quantity": "1",
                    "unit_price": "100.00",
                }
            ],
        },
    ).json()
    b2 = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "post_immediately": True,
            "lines": [
                {
                    "account_id": exp_acc_id,
                    "description": "Support Retainer",
                    "quantity": "1",
                    "unit_price": "60.00",
                }
            ],
        },
    ).json()

    p1 = admin_c.post(
        "/api/payables/payments",
        headers={"Idempotency-Key": "vp-1"},
        json={
            "vendor_id": vendor["id"],
            "payment_account_id": bank_acc_id,
            "payment_method": "bank_transfer",
            "allocations": [{"bill_id": b1["id"], "amount_applied": "70.00"}],
        },
    )
    assert p1.status_code == 201, p1.text
    b1_mid = admin_c.get(f"/api/payables/bills/{b1['id']}").json()
    assert b1_mid["status"] == VendorBillStatus.PARTIALLY_PAID.value
    assert Decimal(b1_mid["balance_due"]) == Decimal("30.0000")

    assert (
        admin_c.post(
            f"/api/payables/bills/{b1['id']}/reverse",
            json={"reason": "Should be blocked"},
        ).status_code
        == 409
    )

    p2 = admin_c.post(
        "/api/payables/payments",
        json={
            "vendor_id": vendor["id"],
            "payment_account_id": bank_acc_id,
            "payment_method": "cheque",
            "reference_number": "CHQ-401",
            "allocations": [
                {"bill_id": b1["id"], "amount_applied": "30.00"},
                {"bill_id": b2["id"], "amount_applied": "60.00"},
            ],
        },
    )
    assert p2.status_code == 201, p2.text
    p2_id = p2.json()["id"]

    v_summary = admin_c.get("/api/payables/vendors").json()
    assert Decimal(v_summary[0]["open_ap_balance"]) == Decimal("0")
    _assert_all_reconciled(admin_c)

    rev_p2 = admin_c.post(
        f"/api/payables/payments/{p2_id}/reverse",
        json={"reason": "Cheque bounced"},
    )
    assert rev_p2.status_code == 200, rev_p2.text
    b1_after = admin_c.get(f"/api/payables/bills/{b1['id']}").json()
    b2_after = admin_c.get(f"/api/payables/bills/{b2['id']}").json()
    assert b1_after["status"] == VendorBillStatus.PARTIALLY_PAID.value
    assert Decimal(b1_after["balance_due"]) == Decimal("30.0000")
    assert b2_after["status"] == VendorBillStatus.POSTED.value
    assert Decimal(b2_after["balance_due"]) == Decimal("60.0000")
    _assert_all_reconciled(admin_c)


def test_quickbooks_expenses_control_guard_and_reversal(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="exp_admin", role=UserRole.ADMIN)
    make_user(db_session, username="exp_mgr", role=UserRole.INVENTORY_MANAGER)
    admin_c = _make_role_client("exp_admin")
    mgr_c = _make_role_client("exp_mgr")

    vendor, _item, loc_id = _seed_item_and_vendor(
        admin_c, db_session, sku="CMP-EXP"
    )
    bank_id = _acc_id(db_session, "1010")
    op_exp_id = _acc_id(db_session, "6000")
    bank_chg_id = _acc_id(db_session, "6100")
    inv_ctrl_id = _acc_id(db_session, "1200")

    bad = admin_c.post(
        "/api/expenses",
        json={
            "vendor_id": vendor["id"],
            "payment_account_id": bank_id,
            "lines": [
                {"account_id": inv_ctrl_id, "description": "Direct inv bypass", "amount": "50.00"}
            ],
        },
    )
    assert bad.status_code == 422

    assert (
        mgr_c.post(
            "/api/expenses",
            json={
                "payee_name": "City Power",
                "payment_account_id": bank_id,
                "lines": [{"account_id": op_exp_id, "description": "Electricity", "amount": "50"}],
            },
        ).status_code
        == 403
    )

    exp = admin_c.post(
        "/api/expenses",
        headers={"Idempotency-Key": "exp-1"},
        json={
            "vendor_id": vendor["id"],
            "payment_account_id": bank_id,
            "payment_method": "card",
            "reference_number": "VISA-778",
            "lines": [
                {
                    "account_id": op_exp_id,
                    "location_id": loc_id,
                    "description": "Office Utilities",
                    "amount": "150.00",
                },
                {
                    "account_id": bank_chg_id,
                    "description": "Card Processing Fee",
                    "amount": "15.00",
                },
            ],
        },
    )
    assert exp.status_code == 201, exp.text
    exp_data = exp.json()
    assert Decimal(exp_data["total_amount"]) == Decimal("165.0000")

    rev = admin_c.post(
        f"/api/expenses/{exp_data['id']}/reverse",
        json={"reason": "Duplicate card charge refunded"},
    )
    assert rev.status_code == 200, rev.text
    assert rev.json()["status"] == "reversed"
    _assert_all_reconciled(admin_c)


def test_purchase_return_serialized_bill_credit_and_unbilled_grni_with_reversal(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="ret_admin", role=UserRole.ADMIN)
    make_user(db_session, username="ret_mgr", role=UserRole.INVENTORY_MANAGER)
    admin_c = _make_role_client("ret_admin")
    mgr_c = _make_role_client("ret_mgr")

    vendor, ser_item, loc_id = _seed_item_and_vendor(
        admin_c, db_session, sku="SER-RET-01", is_serialized=True
    )

    po = admin_c.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor["id"],
            "destination_location_id": loc_id,
            "submit_immediately": True,
            "items": [{"item_id": ser_item["id"], "quantity_ordered": "3", "unit_cost": "50.00"}],
        },
    ).json()
    po_item_id = po["items"][0]["id"]
    po = admin_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "lines": [
                {
                    "po_item_id": po_item_id,
                    "quantity_received": "3",
                    "serial_numbers": ["SN-P2-101", "SN-P2-102", "SN-P2-103"],
                }
            ]
        },
    ).json()
    rl_id = po["receipts"][0]["lines"][0]["id"]

    bill = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [{"po_receipt_line_id": rl_id, "quantity": "3", "unit_price": "50.00"}],
        },
    ).json()

    ret = mgr_c.post(
        "/api/payables/purchase-returns",
        headers={"Idempotency-Key": "pret-1"},
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "vendor_bill_id": bill["id"],
            "location_id": loc_id,
            "reason": "2 defective boards on arrival",
            "lines": [
                {
                    "item_id": ser_item["id"],
                    "po_receipt_line_id": rl_id,
                    "quantity": "2",
                    "return_unit_cost": "50.00",
                    "serial_numbers": ["SN-P2-101", "SN-P2-102"],
                }
            ],
        },
    )
    assert ret.status_code == 201, ret.text
    ret_data = ret.json()
    assert Decimal(ret_data["total_amount"]) == Decimal("100.0000")

    bill_after = admin_c.get(f"/api/payables/bills/{bill['id']}").json()
    assert Decimal(bill_after["amount_credited"]) == Decimal("100.0000")
    assert Decimal(bill_after["balance_due"]) == Decimal("50.0000")

    for sn in ("SN-P2-101", "SN-P2-102"):
        su = db_session.scalar(select(SerialUnit).where(SerialUnit.serial_number == sn))
        assert su is not None and su.status == SerialStatus.RETURNED_TO_VENDOR.value

    neg_payload = {
        "vendor_id": vendor["id"],
        "location_id": loc_id,
        "reason": "Over-return blocked",
        "lines": [
            {
                "item_id": ser_item["id"],
                "quantity": "2",
                "serial_numbers": ["SN-P2-103", "SN-P2-999"],
            }
        ],
    }
    # Unreferenced vendor credits change AP directly: inventory managers are refused.
    neg_mgr = mgr_c.post("/api/payables/purchase-returns", json=neg_payload)
    assert neg_mgr.status_code == 403
    neg = admin_c.post("/api/payables/purchase-returns", json=neg_payload)
    assert neg.status_code in (404, 409, 422)

    _, plain_item, _ = _seed_item_and_vendor(
        admin_c, db_session, sku="PLN-NEG-01", is_serialized=False
    )
    neg_plain = admin_c.post(
        "/api/payables/purchase-returns",
        json={
            "vendor_id": vendor["id"],
            "location_id": loc_id,
            "reason": "No stock on hand to return",
            "lines": [{"item_id": plain_item["id"], "quantity": "1"}],
        },
    )
    assert neg_plain.status_code == 409

    mv = db_session.scalar(
        select(StockMovement).where(
            StockMovement.movement_type == MovementType.PURCHASE_RETURN_OUT.value
        )
    )
    assert mv is not None
    raw_rev = admin_c.post(
        f"/api/movements/{mv.id}/reverse",
        json={"reason": "Attempt raw bypass"},
    )
    assert raw_rev.status_code == 422

    # Unbilled PO Return clears GRNI cleanly
    po2 = admin_c.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor["id"],
            "destination_location_id": loc_id,
            "submit_immediately": True,
            "items": [{"item_id": ser_item["id"], "quantity_ordered": "2", "unit_cost": "50.00"}],
        },
    ).json()
    po2 = admin_c.post(
        f"/api/purchase-orders/{po2['id']}/receive",
        json={
            "lines": [
                {
                    "po_item_id": po2["items"][0]["id"],
                    "quantity_received": "2",
                    "serial_numbers": ["SN-P2-201", "SN-P2-202"],
                }
            ]
        },
    ).json()
    rl2_id = po2["receipts"][0]["lines"][0]["id"]
    ret_unbilled = mgr_c.post(
        "/api/payables/purchase-returns",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po2["id"],
            "location_id": loc_id,
            "reason": "Return 1 unbilled unit",
            "lines": [
                {
                    "item_id": ser_item["id"],
                    "po_receipt_line_id": rl2_id,
                    "quantity": "1",
                    "serial_numbers": ["SN-P2-201"],
                }
            ],
        },
    )
    assert ret_unbilled.status_code == 201, ret_unbilled.text
    assert ret_unbilled.json()["lines"][0]["credit_target"] == "grni"

    _assert_all_reconciled(admin_c)

    # Reversing an AP-credit return restores AP: requires payables:post.
    rev_ret_mgr = mgr_c.post(
        f"/api/payables/purchase-returns/{ret_data['id']}/reverse",
        json={"reason": "Vendor repaired and returned units under warranty"},
    )
    assert rev_ret_mgr.status_code == 403
    rev_ret = admin_c.post(
        f"/api/payables/purchase-returns/{ret_data['id']}/reverse",
        json={"reason": "Vendor repaired and returned units under warranty"},
    )
    assert rev_ret.status_code == 200, rev_ret.text
    assert rev_ret.json()["status"] == "reversed"

    db_session.expire_all()
    for sn in ("SN-P2-101", "SN-P2-102"):
        su = db_session.scalar(select(SerialUnit).where(SerialUnit.serial_number == sn))
        assert su is not None and su.status == SerialStatus.IN_STOCK.value
    bill_restored = admin_c.get(f"/api/payables/bills/{bill['id']}").json()
    assert Decimal(bill_restored["balance_due"]) == Decimal("150.0000")

    del_vendor = admin_c.delete(f"/api/recipients/{vendor['id']}")
    assert del_vendor.status_code == 409

    _assert_all_reconciled(admin_c)
