"""Phase 4 ERP tests: Transfers (1210 In-Transit, Shortfall) & GL Stock Adjustments."""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.models.accounting import Account
from app.models.settings import AuditLog
from tests.conftest import login_client, make_user


def _assert_all_reconciled(
    client: TestClient, headers: dict[str, str]
) -> tuple[dict, dict, dict]:
    gl_rec = client.get("/api/accounting/reconcile", headers=headers)
    assert gl_rec.status_code == 200, gl_rec.text
    gl_data = gl_rec.json()
    assert gl_data["is_balanced"] is True, gl_data
    assert gl_data["accounts_reconciled"] is True, gl_data
    assert Decimal(gl_data["inventory_gl_variance"]) == Decimal("0"), gl_data

    inv_rec = client.get("/api/inventory/reconcile", headers=headers)
    assert inv_rec.status_code == 200, inv_rec.text
    inv_data = inv_rec.json()
    assert inv_data["is_reconciled"] is True, inv_data
    assert inv_data["discrepancies"] == []

    xfr_rec = client.get("/api/transfers/reconcile", headers=headers)
    assert xfr_rec.status_code == 200, xfr_rec.text
    xfr_data = xfr_rec.json()
    assert xfr_data["is_reconciled"] is True, xfr_data
    assert Decimal(xfr_data["gl_variance"]) == Decimal("0"), xfr_data
    assert xfr_data["quantity_discrepancies"] == []
    return gl_data, inv_data, xfr_data


def _setup_opening_stock(
    client: TestClient,
    headers: dict[str, str],
    *,
    main_code: str,
    branch_code: str,
    part_sku: str,
    main_qty: str,
    main_cost: str,
    branch_qty: str = "0",
    branch_cost: str = "0",
) -> None:
    """Seed balanced GL opening stock via CSV import."""
    lines = [
        "sku,warehouse_code,quantity,unit_cost,serial_numbers,notes",
        f"{part_sku},{main_code},{main_qty},{main_cost},,Opening {main_code}",
    ]
    if Decimal(branch_qty) > Decimal("0"):
        lines.append(
            f"{part_sku},{branch_code},{branch_qty},{branch_cost},,Opening {branch_code}"
        )
    csv_body = "\n".join(lines) + "\n"
    imp = client.post(
        "/api/setup/import/opening-stock",
        json={
            "csv_content": csv_body,
            "file_name": "opening.csv",
            "as_of_date": date.today().isoformat(),
        },
        headers=headers,
    )
    assert imp.status_code == 201, imp.text


def test_transfer_dispatch_in_transit_partial_receive_wac_and_shortfall_writeoff(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="adm_xfr", role=UserRole.ADMIN)
    make_user(db_session, username="op_xfr", role=UserRole.OPERATOR)
    adm_h = login_client(client, "adm_xfr")

    # Create item + second warehouse
    part = client.post(
        "/api/items",
        json={
            "sku": "XFR-SENS-01",
            "name": "Industrial Sensor",
            "item_type": "component",
            "unit_of_measure": "pcs",
        },
        headers=adm_h,
    ).json()
    branch = client.post(
        "/api/locations",
        json={"code": "WH-BRANCH", "name": "Branch Warehouse", "location_type": "warehouse"},
        headers=adm_h,
    ).json()
    locs = client.get("/api/locations", headers=adm_h).json()
    main_id = next(loc["id"] for loc in locs if loc["code"] == "MAIN")

    # Opening stock: 10 @ $10.00 at MAIN ($100) and 4 @ $20.00 at WH-BRANCH ($80)
    _setup_opening_stock(
        client,
        adm_h,
        main_code="MAIN",
        branch_code="WH-BRANCH",
        part_sku="XFR-SENS-01",
        main_qty="10",
        main_cost="10.00",
        branch_qty="4",
        branch_cost="20.00",
    )
    _assert_all_reconciled(client, adm_h)

    # Legacy instantaneous endpoint is permanently blocked (410 Gone)
    assert (
        client.post(
            "/api/inventory/transfer",
            json={
                "item_id": part["id"],
                "source_location_id": main_id,
                "dest_location_id": branch["id"],
                "quantity": "2",
            },
            headers=adm_h,
        ).status_code
        == 410
    )

    # 1. Create Draft transfer for 6 units MAIN -> WH-BRANCH (no stock or GL moved yet)
    draft_res = client.post(
        "/api/transfers",
        headers={**adm_h, "Idempotency-Key": "xfr-create-1"},
        json={
            "source_location_id": main_id,
            "dest_location_id": branch["id"],
            "notes": "Quarterly replenishment",
            "lines": [{"item_id": part["id"], "quantity": "6"}],
        },
    )
    assert draft_res.status_code == 201, draft_res.text
    draft = draft_res.json()
    assert draft["status"] == "draft"
    assert draft["transfer_number"].startswith("QST-XFR-")

    # Idempotent replay returns identical document
    draft_dup = client.post(
        "/api/transfers",
        headers={**adm_h, "Idempotency-Key": "xfr-create-1"},
        json={
            "source_location_id": main_id,
            "dest_location_id": branch["id"],
            "notes": "Quarterly replenishment",
            "lines": [{"item_id": part["id"], "quantity": "6"}],
        },
    )
    assert draft_dup.json()["id"] == draft["id"]

    # 2. Dispatch transfer -> MAIN loses 6 @ $10 ($60); 1210 In-Transit +$60; dest in_transit=6
    disp_res = client.post(
        f"/api/transfers/{draft['id']}/dispatch",
        headers={**adm_h, "Idempotency-Key": "xfr-disp-1"},
    )
    assert disp_res.status_code == 200, disp_res.text
    in_transit = disp_res.json()
    assert in_transit["status"] == "in_transit"
    assert Decimal(in_transit["total_dispatched_value"]) == Decimal("60.0000")
    assert in_transit["dispatch_journal_entry_id"] is not None
    tr_line_id = in_transit["lines"][0]["id"]

    bals = {
        b["location_code"]: b
        for b in client.get(f"/api/inventory/balances?item_id={part['id']}", headers=adm_h).json()
    }
    assert Decimal(bals["MAIN"]["quantity_on_hand"]) == Decimal("4.0000")
    assert Decimal(bals["MAIN"]["unit_cost"]) == Decimal("10.0000")
    assert Decimal(bals["WH-BRANCH"]["quantity_on_hand"]) == Decimal("4.0000")
    assert Decimal(bals["WH-BRANCH"]["quantity_in_transit"]) == Decimal("6.0000")

    gl_data, _, xfr_data = _assert_all_reconciled(client, adm_h)
    # $40 MAIN + $80 BRANCH
    assert Decimal(gl_data["inventory_gl_balance"]) == Decimal("120.0000")
    assert Decimal(xfr_data["in_transit_gl_balance"]) == Decimal("60.0000")

    # 3. Partial Receive of 4 out of 6 units at WH-BRANCH:
    # Dest had 4 @ $20 ($80) + 4 @ $10 ($40) = $120 / 8 = $15.0000 WAC!
    # Over-receiving 7 (> 6) must be blocked (409).
    assert (
        client.post(
            f"/api/transfers/{draft['id']}/receive",
            headers=adm_h,
            json={"lines": [{"transfer_line_id": tr_line_id, "quantity_received": "7"}]},
        ).status_code
        == 409
    )
    part_rcv = client.post(
        f"/api/transfers/{draft['id']}/receive",
        headers={**adm_h, "Idempotency-Key": "xfr-rcv-1"},
        json={
            "notes": "Carton 1 arrived; Carton 2 missing",
            "lines": [{"transfer_line_id": tr_line_id, "quantity_received": "4"}],
        },
    )
    assert part_rcv.status_code == 200, part_rcv.text
    after_rcv = part_rcv.json()
    assert after_rcv["status"] == "partially_received"
    assert Decimal(after_rcv["total_received_value"]) == Decimal("40.0000")
    assert Decimal(after_rcv["lines"][0]["quantity_remaining"]) == Decimal("2.0000")

    bals2 = {
        b["location_code"]: b
        for b in client.get(f"/api/inventory/balances?item_id={part['id']}", headers=adm_h).json()
    }
    assert Decimal(bals2["MAIN"]["unit_cost"]) == Decimal("10.0000")  # Source WAC preserved!
    assert Decimal(bals2["WH-BRANCH"]["quantity_on_hand"]) == Decimal("8.0000")
    assert Decimal(bals2["WH-BRANCH"]["unit_cost"]) == Decimal("15.0000")
    assert Decimal(bals2["WH-BRANCH"]["quantity_in_transit"]) == Decimal("2.0000")

    gl_data2, _, xfr_data2 = _assert_all_reconciled(client, adm_h)
    assert Decimal(gl_data2["inventory_gl_balance"]) == Decimal("160.0000")
    assert Decimal(xfr_data2["in_transit_gl_balance"]) == Decimal("20.0000")

    # Partially received transfer CANNOT be cancelled (409)
    assert (
        client.post(
            f"/api/transfers/{draft['id']}/cancel",
            json={"reason": "Too late"},
            headers=adm_h,
        ).status_code
        == 409
    )

    # 4. Operator cannot write off shortfall (requires stock:transfer_shortfall -> 403)
    client.post("/api/auth/logout", headers=adm_h)
    op_h = login_client(client, "op_xfr")
    assert (
        client.post(
            f"/api/transfers/{draft['id']}/close-shortfall",
            json={"reason": "Operator trying write-off"},
            headers=op_h,
        ).status_code
        == 403
    )
    client.post("/api/auth/logout", headers=op_h)

    # 5. Admin closes shortfall with mandatory reason -> Dr 5100 $20 / Cr 1210 $20 + audit log
    adm_h = login_client(client, "adm_xfr")
    sf_res = client.post(
        f"/api/transfers/{draft['id']}/close-shortfall",
        headers={**adm_h, "Idempotency-Key": "xfr-sf-1"},
        json={"reason": "Carrier lost 2 units in transit; claim filed"},
    )
    assert sf_res.status_code == 200, sf_res.text
    closed = sf_res.json()
    assert closed["status"] == "shortfall_closed"
    assert Decimal(closed["total_shortfall_value"]) == Decimal("20.0000")
    assert closed["shortfall_journal_entry_id"] is not None

    bals3 = {
        b["location_code"]: b
        for b in client.get(f"/api/inventory/balances?item_id={part['id']}", headers=adm_h).json()
    }
    assert Decimal(bals3["WH-BRANCH"]["quantity_in_transit"]) == Decimal("0.0000")
    assert Decimal(bals3["WH-BRANCH"]["quantity_on_hand"]) == Decimal("8.0000")

    gl_data3, _, xfr_data3 = _assert_all_reconciled(client, adm_h)
    assert Decimal(xfr_data3["in_transit_gl_balance"]) == Decimal("0.0000")
    assert Decimal(gl_data3["inventory_gl_balance"]) == Decimal("160.0000")

    adj_acc = db_session.scalar(select(Account).where(Account.code == "5100"))
    assert adj_acc is not None and adj_acc.current_balance == Decimal("20.0000")

    sf_audit = db_session.scalar(
        select(AuditLog).where(AuditLog.action == "stock_transfer.close_shortfall")
    )
    assert sf_audit is not None
    assert "Carrier lost 2 units" in sf_audit.details["reason"]


def test_serialized_transfer_shortfall_scraps_missing_and_cancel_in_transit_returns(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="adm_ser_xfr", role=UserRole.ADMIN)
    adm_h = login_client(client, "adm_ser_xfr")

    dev = client.post(
        "/api/items",
        json={
            "sku": "DEV-XFR-SER",
            "name": "Serialized Edge Gateway",
            "item_type": "finished_device",
            "unit_of_measure": "pcs",
            "unit_cost": "250.00",
            "is_serialized": True,
        },
        headers=adm_h,
    ).json()
    wh2 = client.post(
        "/api/locations",
        json={"code": "WH-WEST", "name": "West Depot", "location_type": "warehouse"},
        headers=adm_h,
    ).json()
    locs = client.get("/api/locations", headers=adm_h).json()
    main_id = next(loc["id"] for loc in locs if loc["code"] == "MAIN")

    # Opening stock 2 serialized units via opening CSV + create corresponding serial units or PO
    v = client.post(
        "/api/recipients",
        json={"recipient_type": "vendor", "name": "Gateway OEM"},
        headers=adm_h,
    ).json()
    po = client.post(
        "/api/purchase-orders",
        json={
            "vendor_id": v["id"],
            "destination_location_id": main_id,
            "submit_immediately": True,
            "items": [{"item_id": dev["id"], "quantity_ordered": "3", "unit_cost": "250.00"}],
        },
        headers=adm_h,
    ).json()
    client.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "lines": [
                {
                    "po_item_id": po["items"][0]["id"],
                    "quantity_received": "3",
                    "serial_numbers": ["GW-001", "GW-002", "GW-003"],
                }
            ]
        },
        headers=adm_h,
    )

    # Transfer #1: Dispatch GW-001 then cancel before receipt -> restored to MAIN & GL reversed
    t1 = client.post(
        "/api/transfers",
        json={
            "source_location_id": main_id,
            "dest_location_id": wh2["id"],
            "dispatch_immediately": True,
            "lines": [{"item_id": dev["id"], "quantity": "1", "serial_numbers": ["GW-001"]}],
        },
        headers=adm_h,
    ).json()
    assert t1["status"] == "in_transit"
    assert (
        client.get("/api/serials/lookup?serial_number=GW-001", headers=adm_h).json()["status"]
        == "in_transit"
    )
    t1_cancel = client.post(
        f"/api/transfers/{t1['id']}/cancel",
        json={"reason": "Truck returned before departure"},
        headers=adm_h,
    )
    assert t1_cancel.status_code == 200
    assert t1_cancel.json()["status"] == "cancelled"
    gw1 = client.get("/api/serials/lookup?serial_number=GW-001", headers=adm_h).json()
    assert gw1["status"] == "in_stock"
    assert gw1["location_code"] == "MAIN"
    _assert_all_reconciled(client, adm_h)

    # Transfer #2: Dispatch 2 units (GW-002, GW-003), receive GW-002, close shortfall on GW-003
    t2 = client.post(
        "/api/transfers",
        json={
            "source_location_id": main_id,
            "dest_location_id": wh2["id"],
            "dispatch_immediately": True,
            "lines": [
                {
                    "item_id": dev["id"],
                    "quantity": "2",
                    "serial_numbers": ["GW-002", "GW-003"],
                }
            ],
        },
        headers=adm_h,
    ).json()
    t2_line_id = t2["lines"][0]["id"]
    client.post(
        f"/api/transfers/{t2['id']}/receive",
        json={
            "lines": [
                {
                    "transfer_line_id": t2_line_id,
                    "quantity_received": "1",
                    "serial_numbers": ["GW-002"],
                }
            ]
        },
        headers=adm_h,
    )
    client.post(
        f"/api/transfers/{t2['id']}/close-shortfall",
        json={"reason": "GW-003 damaged in transit beyond repair"},
        headers=adm_h,
    )

    gw2 = client.get("/api/serials/lookup?serial_number=GW-002", headers=adm_h).json()
    gw3 = client.get("/api/serials/lookup?serial_number=GW-003", headers=adm_h).json()
    assert gw2["status"] == "in_stock" and gw2["location_code"] == "WH-WEST"
    assert gw3["status"] == "scrapped" and gw3["location_code"] is None

    _assert_all_reconciled(client, adm_h)
    adj_acc = db_session.scalar(select(Account).where(Account.code == "5100"))
    assert adj_acc is not None and adj_acc.current_balance == Decimal("250.0000")


def test_stock_adjustment_gl_default_5100_override_6000_and_reversal(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="adm_gl1", role=UserRole.ADMIN)
    make_user(db_session, username="adm_gl2", role=UserRole.ADMIN)
    make_user(db_session, username="mgr_gl", role=UserRole.INVENTORY_MANAGER)

    adm1_h = login_client(client, "adm_gl1")
    comp = client.post(
        "/api/items",
        json={
            "sku": "ADJ-GL-01",
            "name": "Copper Heat Sink",
            "item_type": "component",
            "unit_of_measure": "pcs",
        },
        headers=adm1_h,
    ).json()
    _setup_opening_stock(
        client,
        adm1_h,
        main_code="MAIN",
        branch_code="MAIN",
        part_sku="ADJ-GL-01",
        main_qty="20",
        main_cost="15.00",
    )
    client.post("/api/auth/logout", headers=adm1_h)

    mgr_h = login_client(client, "mgr_gl")
    accs = client.get("/api/accounting/accounts", headers=mgr_h).json()
    inv_control_id = next(a["id"] for a in accs if a["code"] == "1200")
    opex_6000_id = next(a["id"] for a in accs if a["code"] == "6000")

    # Control account (1200) CANNOT be selected as adjustment offset GL account
    bad_ctrl = client.post(
        "/api/inventory/adjustments",
        json={
            "reason_category": "shrinkage",
            "reason_notes": "Should reject control account",
            "offset_account_id": inv_control_id,
            "lines": [{"item_id": comp["id"], "counted_qty": "18"}],
        },
        headers=mgr_h,
    )
    assert bad_ctrl.status_code == 422

    # Submit internal_use adjustment of -2 units ($30) selecting 6000 Operating Expenses
    adj_req = client.post(
        "/api/inventory/adjustments",
        headers={**mgr_h, "Idempotency-Key": "adj-gl-create-1"},
        json={
            "reason_category": "internal_use",
            "reason_notes": "Consumed 2 heat sinks for internal R&D test bench",
            "offset_account_id": opex_6000_id,
            "lines": [{"item_id": comp["id"], "counted_qty": "18"}],
        },
    )
    assert adj_req.status_code == 201, adj_req.text
    adj = adj_req.json()
    assert adj["offset_account_code"] == "6000"
    assert adj["journal_entry_id"] is None

    # Default shrinkage adjustment of -1 unit ($15) without offset_account_id -> defaults to 5100
    adj_def = client.post(
        "/api/inventory/adjustments",
        json={
            "reason_category": "shrinkage",
            "reason_notes": "Monthly count missing 1 unit",
            "lines": [{"item_id": comp["id"], "counted_qty": "17"}],
        },
        headers=mgr_h,
    ).json()
    assert adj_def["offset_account_code"] == "5100"
    client.post("/api/auth/logout", headers=mgr_h)

    # Admin #1 approves ONLY internal_use (20->18 => -2) -> Dr 6000 $30 / Cr 1200 $30
    adm1_h = login_client(client, "adm_gl1")
    app1 = client.post(
        f"/api/inventory/adjustments/{adj['id']}/approve",
        headers={**adm1_h, "Idempotency-Key": "adj-gl-app-1"},
        json={"decision_notes": "Approved R&D bench usage"},
    )
    assert app1.status_code == 200, app1.text
    approved1 = app1.json()
    assert approved1["journal_entry_id"] is not None
    assert approved1["offset_account_code"] == "6000"

    opex = db_session.scalar(select(Account).where(Account.code == "6000"))
    inv = db_session.scalar(select(Account).where(Account.code == "1200"))
    assert opex is not None and opex.current_balance == Decimal("30.0000")
    assert inv is not None and inv.current_balance == Decimal("270.0000")  # 18 * $15
    _assert_all_reconciled(client, adm1_h)

    # Reverse approved internal_use adjustment -> restores qty to 20 ($300) and reverses 6000 JE
    rev1 = client.post(
        f"/api/inventory/adjustments/{adj['id']}/reverse",
        headers={**adm1_h, "Idempotency-Key": "adj-gl-rev-1"},
        json={"reason": "R&D bench returned unopened units"},
    )
    assert rev1.status_code == 200, rev1.text
    reversed_doc = rev1.json()
    assert reversed_doc["status"] == "reversed"
    assert reversed_doc["reversal_journal_entry_id"] is not None

    db_session.expire_all()
    opex2 = db_session.scalar(select(Account).where(Account.code == "6000"))
    inv2 = db_session.scalar(select(Account).where(Account.code == "1200"))
    assert opex2 is not None and opex2.current_balance == Decimal("0.0000")
    assert inv2 is not None and inv2.current_balance == Decimal("300.0000")
    _assert_all_reconciled(client, adm1_h)

    # The direct admin adjust endpoint was removed: every adjustment is maker-checker.
    direct = client.post(
        "/api/inventory/adjust",
        json={
            "item_id": comp["id"],
            "direction": "increase",
            "quantity": "1",
            "reason": "Direct admin bonus unit test",
        },
        headers=adm1_h,
    )
    assert direct.status_code == 404
    _assert_all_reconciled(client, adm1_h)
