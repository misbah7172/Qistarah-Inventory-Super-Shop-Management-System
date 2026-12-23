"""Phase 1 ERP tests: COA, double-entry ledger, period locks, opening CSV, and warehouse WAC."""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_chart_of_accounts_journals_reversals_periods_and_permissions(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="p1_admin", role=UserRole.ADMIN)
    make_user(db_session, username="p1_mgr", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="p1_op", role=UserRole.OPERATOR)

    # Operator blocked from accounting
    op_h = login_client(client, "p1_op")
    assert client.get("/api/accounting/accounts", headers=op_h).status_code == 403
    assert client.get("/api/accounting/reconcile", headers=op_h).status_code == 403
    client.post("/api/auth/logout", headers=op_h)

    # Manager can read COA/journals but cannot post or close periods or run opening import
    mgr_h = login_client(client, "p1_mgr")
    coa_mgr = client.get("/api/accounting/accounts", headers=mgr_h)
    assert coa_mgr.status_code == 200
    assert any(a["code"] == "1200" for a in coa_mgr.json())
    assert (
        client.post(
            "/api/accounting/accounts",
            json={
                "code": "6999",
                "name": "Fail Account",
                "account_type": "expense",
                "account_subtype": "operating_expense",
            },
            headers=mgr_h,
        ).status_code
        == 403
    )
    client.post("/api/auth/logout", headers=mgr_h)

    # Admin full accounting flow
    adm_h = login_client(client, "p1_admin")
    accounts = client.get("/api/accounting/accounts", headers=adm_h).json()
    by_code = {a["code"]: a for a in accounts}
    assert by_code["1200"]["account_subtype"] == "inventory"
    assert by_code["3000"]["account_subtype"] == "opening_balance_equity"

    # System account cannot be deactivated or deleted
    assert (
        client.delete(
            f"/api/accounting/accounts/{by_code['1200']['id']}", headers=adm_h
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/accounting/accounts/{by_code['1200']['id']}",
            json={"is_active": False},
            headers=adm_h,
        ).status_code
        == 409
    )

    # Custom account CRUD
    custom_exp = client.post(
        "/api/accounting/accounts",
        json={
            "code": "6050",
            "name": "Cloud Server Hosting",
            "account_type": "expense",
            "account_subtype": "operating_expense",
        },
        headers=adm_h,
    )
    assert custom_exp.status_code == 201
    exp_id = custom_exp.json()["id"]

    # Ensure fiscal year exists covering today's date
    today = date.today()
    fys = client.get("/api/accounting/fiscal-years", headers=adm_h).json()
    assert len(fys) >= 1
    current_period = next(
        p
        for fy in fys
        for p in fy["periods"]
        if date.fromisoformat(p["start_date"]) <= today <= date.fromisoformat(p["end_date"])
    )

    # Unbalanced journal entry rejected (422)
    unbal = client.post(
        "/api/accounting/journal-entries",
        json={
            "entry_date": today.isoformat(),
            "memo": "Unbalanced test",
            "post_immediately": True,
            "lines": [
                {"account_id": exp_id, "debit": "100.00", "credit": "0"},
                {"account_id": by_code["1010"]["id"], "debit": "0", "credit": "90.00"},
            ],
        },
        headers=adm_h,
    )
    assert unbal.status_code == 422

    # Balanced posted journal with Idempotency-Key (idempotent on retry)
    je_payload = {
        "entry_date": today.isoformat(),
        "memo": "Pay cloud server fee",
        "post_immediately": True,
        "lines": [
            {"account_id": exp_id, "debit": "150.00", "credit": "0"},
            {"account_id": by_code["1010"]["id"], "debit": "0", "credit": "150.00"},
        ],
    }
    je1 = client.post(
        "/api/accounting/journal-entries",
        json=je_payload,
        headers={**adm_h, "Idempotency-Key": "manual-je-1"},
    )
    assert je1.status_code == 201
    je1_id = je1.json()["id"]

    je_dup = client.post(
        "/api/accounting/journal-entries",
        json=je_payload,
        headers={**adm_h, "Idempotency-Key": "manual-je-1"},
    )
    assert je_dup.status_code == 201
    assert je_dup.json()["id"] == je1_id

    # Account with journal lines cannot be deleted (409)
    assert client.delete(f"/api/accounting/accounts/{exp_id}", headers=adm_h).status_code == 409
    # Posted JE cannot be deleted (409)
    assert (
        client.delete(
            f"/api/accounting/journal-entries/{je1_id}", headers=adm_h
        ).status_code
        == 409
    )

    # Check balances after posting
    refreshed = {
        a["code"]: Decimal(a["current_balance"])
        for a in client.get("/api/accounting/accounts", headers=adm_h).json()
    }
    assert refreshed["6050"] == Decimal("150.0000")
    assert refreshed["1010"] == Decimal("-150.0000")

    # Reverse posted JE
    rev = client.post(
        f"/api/accounting/journal-entries/{je1_id}/reverse",
        json={"reason": "Recorded in wrong bank account"},
        headers=adm_h,
    )
    assert rev.status_code == 201
    assert rev.json()["reversed_entry_id"] == je1_id

    # Reversing twice fails
    assert (
        client.post(
            f"/api/accounting/journal-entries/{je1_id}/reverse",
            json={"reason": "Second reverse"},
            headers=adm_h,
        ).status_code
        == 409
    )

    refreshed_after_rev = {
        a["code"]: Decimal(a["current_balance"])
        for a in client.get("/api/accounting/accounts", headers=adm_h).json()
    }
    assert refreshed_after_rev["6050"] == Decimal("0.0000")
    assert refreshed_after_rev["1010"] == Decimal("0.0000")

    # Close period -> posting inside closed period is rejected (409)
    closed = client.post(
        f"/api/accounting/periods/{current_period['id']}/close",
        json={"reason": "Month-end close"},
        headers=adm_h,
    )
    assert closed.status_code == 200
    assert (
        client.post(
            "/api/accounting/journal-entries",
            json={
                "entry_date": today.isoformat(),
                "memo": "Should fail in closed period",
                "post_immediately": True,
                "lines": [
                    {"account_id": exp_id, "debit": "25.00", "credit": "0"},
                    {"account_id": by_code["1010"]["id"], "debit": "0", "credit": "25.00"},
                ],
            },
            headers=adm_h,
        ).status_code
        == 409
    )

    # Reopen period -> succeeds again
    assert (
        client.post(
            f"/api/accounting/periods/{current_period['id']}/reopen",
            json={"reason": "Need audit adjustment"},
            headers=adm_h,
        ).status_code
        == 200
    )

    recon = client.get("/api/accounting/reconcile", headers=adm_h).json()
    assert recon["is_balanced"] is True
    assert recon["accounts_reconciled"] is True
    assert Decimal(recon["total_posted_debits"]) == Decimal(recon["total_posted_credits"])


def test_per_warehouse_wac_and_opening_csv_import_setup(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="setup_admin", role=UserRole.ADMIN)
    adm_h = login_client(client, "setup_admin")

    # 1. Create second warehouse WH-B1
    wh_b = client.post(
        "/api/locations",
        json={"code": "WH-B1", "name": "Branch Warehouse B1", "location_type": "warehouse"},
        headers=adm_h,
    )
    assert wh_b.status_code == 201
    wh_b_id = wh_b.json()["id"]
    locs = client.get("/api/locations", headers=adm_h).json()
    main_id = next(loc["id"] for loc in locs if loc["code"] == "MAIN")

    # 2. Import Products via CSV (idempotent)
    prod_csv = (
        "sku,name,item_type,category,brand,supplier,unit_of_measure,"
        "min_stock_threshold,unit_cost,selling_price,is_serialized\n"
        "IMP-PART-01,Brass Nozzle,component,Nozzles,E3D,Local Sup,pcs,5,10.00,15.00,false\n"
        "IMP-PRN-01,Cashino Printer,finished_device,Printers,Cashino,Cashino Direct,"
        "pcs,1,100.00,180.00,true\n"
    )
    imp_prod = client.post(
        "/api/setup/import/products",
        json={"csv_content": prod_csv, "file_name": "initial_products.csv"},
        headers={**adm_h, "Idempotency-Key": "imp-prod-1"},
    )
    assert imp_prod.status_code == 201, imp_prod.text
    assert imp_prod.json()["row_count"] == 2

    # Retrying with same Idempotency-Key returns cached batch cleanly
    imp_prod_retry = client.post(
        "/api/setup/import/products",
        json={"csv_content": prod_csv, "file_name": "initial_products.csv"},
        headers={**adm_h, "Idempotency-Key": "imp-prod-1"},
    )
    assert imp_prod_retry.status_code == 201
    assert imp_prod_retry.json()["id"] == imp_prod.json()["id"]

    # 3. Import Opening Stock across MAIN & WH-B1 with DIFFERENT warehouse costs
    today_str = date.today().isoformat()
    stock_csv = (
        "sku,warehouse_code,quantity,unit_cost,serial_numbers,notes\n"
        "IMP-PART-01,MAIN,10,10.00,,Opening MAIN lot @ $10\n"
        "IMP-PART-01,WH-B1,10,20.00,,Opening WH-B1 lot @ $20\n"
        "IMP-PRN-01,MAIN,2,100.00,SN-OPEN-101;SN-OPEN-102,Serialized opening stock\n"
    )
    imp_stk = client.post(
        "/api/setup/import/opening-stock",
        json={
            "csv_content": stock_csv,
            "file_name": "opening_stock.csv",
            "as_of_date": today_str,
        },
        headers={**adm_h, "Idempotency-Key": "imp-stk-1"},
    )
    assert imp_stk.status_code == 201, imp_stk.text
    # Total opening value = (10*10) + (10*20) + (2*100) = 100 + 200 + 200 = 500
    assert Decimal(imp_stk.json()["total_value"]) == Decimal("500.0000")
    assert imp_stk.json()["journal_entry_number"] is not None

    # Opening stock MUST NOT create any Purchase Orders!
    assert client.get("/api/purchase-orders", headers=adm_h).json() == []

    # Verify separate WAC per warehouse for IMP-PART-01: MAIN=$10, WH-B1=$20
    items = client.get("/api/items?search=IMP-PART-01", headers=adm_h).json()["items"]
    part_id = items[0]["id"]
    balances = client.get(f"/api/inventory/balances?item_id={part_id}", headers=adm_h).json()
    bal_by_wh = {b["location_code"]: b for b in balances}
    assert Decimal(bal_by_wh["MAIN"]["unit_cost"]) == Decimal("10.0000")
    assert Decimal(bal_by_wh["MAIN"]["stock_value"]) == Decimal("100.0000")
    assert Decimal(bal_by_wh["WH-B1"]["unit_cost"]) == Decimal("20.0000")
    assert Decimal(bal_by_wh["WH-B1"]["stock_value"]) == Decimal("200.0000")

    # Receive 10 more IMP-PART-01 into WH-B1 @ $30 -> WH-B1 WAC becomes (10*20 + 10*30)/20 = $25
    # while MAIN stays strictly $10!
    assert (
        client.post(
            "/api/inventory/receive",
            json={
                "item_id": part_id,
                "location_id": wh_b_id,
                "quantity": "10",
                "unit_cost": "30.00",
            },
            headers=adm_h,
        ).status_code
        == 201
    )
    balances_2 = client.get(f"/api/inventory/balances?item_id={part_id}", headers=adm_h).json()
    bal_by_wh_2 = {b["location_code"]: b for b in balances_2}
    assert Decimal(bal_by_wh_2["MAIN"]["unit_cost"]) == Decimal("10.0000")
    assert Decimal(bal_by_wh_2["WH-B1"]["unit_cost"]) == Decimal("25.0000")
    assert Decimal(bal_by_wh_2["WH-B1"]["stock_value"]) == Decimal("500.0000")

    # Transfer 4 from MAIN ($10) -> WH-B1 (20 @ $25) via Dispatch -> In-Transit -> Receive:
    # WH-B1 becomes (20*25 + 4*10) / 24 = 540 / 24 = $22.5000, MAIN has 6 @ $10 = $60
    tr_resp = client.post(
        "/api/transfers",
        json={
            "source_location_id": main_id,
            "dest_location_id": wh_b_id,
            "notes": "Rebalance branch stock",
            "dispatch_immediately": True,
            "lines": [{"item_id": part_id, "quantity": "4"}],
        },
        headers=adm_h,
    )
    assert tr_resp.status_code == 201
    tr_doc = tr_resp.json()
    tr_rcv = client.post(
        f"/api/transfers/{tr_doc['id']}/receive",
        json={
            "lines": [
                {
                    "transfer_line_id": tr_doc["lines"][0]["id"],
                    "quantity_received": "4",
                }
            ]
        },
        headers=adm_h,
    )
    assert tr_rcv.status_code == 200
    balances_3 = client.get(f"/api/inventory/balances?item_id={part_id}", headers=adm_h).json()
    bal_by_wh_3 = {b["location_code"]: b for b in balances_3}
    assert Decimal(bal_by_wh_3["MAIN"]["quantity_on_hand"]) == Decimal("6.0000")
    assert Decimal(bal_by_wh_3["MAIN"]["unit_cost"]) == Decimal("10.0000")
    assert Decimal(bal_by_wh_3["WH-B1"]["quantity_on_hand"]) == Decimal("24.0000")
    assert Decimal(bal_by_wh_3["WH-B1"]["unit_cost"]) == Decimal("22.5000")

    # Warehouse valuation report reflects per-warehouse WAC
    wh_val = client.get("/api/reports/warehouse-valuation", headers=adm_h).json()
    assert any(
        r["warehouse_code"] == "WH-B1"
        and r["sku"] == "IMP-PART-01"
        and Decimal(r["warehouse_unit_cost"]) == Decimal("22.5000")
        for r in wh_val
    )

    # Opening stock movements backed by GL journal cannot be deleted (409), nor force-deleted item
    part_moves = client.get(f"/api/movements?item_id={part_id}", headers=adm_h).json()["items"]
    open_move = next(m for m in part_moves if m["movement_type"] == "opening_balance")
    assert client.delete(f"/api/movements/{open_move['id']}", headers=adm_h).status_code == 409
    assert (
        client.delete(f"/api/items/{part_id}?force=true", headers=adm_h).status_code == 409
    )

    # 4. Import Opening Account Balances with auto_balance_opening_equity=True
    acct_imp = client.post(
        "/api/setup/import/opening-balances",
        json={
            "as_of_date": today_str,
            "auto_balance_opening_equity": True,
            "rows": [
                {"account_code": "1010", "debit": "25000.00", "credit": "0"},
                {"account_code": "1500", "debit": "5000.00", "credit": "0"},
                {"account_code": "3100", "debit": "0", "credit": "10000.00"},
            ],
        },
        headers={**adm_h, "Idempotency-Key": "imp-gl-1"},
    )
    assert acct_imp.status_code == 201, acct_imp.text

    # GL Reconciles (Debits == Credits, all account balances == ledger lines)
    gl_rec = client.get("/api/accounting/reconcile", headers=adm_h).json()
    assert gl_rec["is_balanced"] is True
    assert gl_rec["accounts_reconciled"] is True
    assert Decimal(gl_rec["total_posted_debits"]) == Decimal(gl_rec["total_posted_credits"])
    # Opening stock posted $500 into Inventory GL 1200
    assert Decimal(gl_rec["inventory_gl_balance"]) == Decimal("500.0000")

    inv_rec = client.get("/api/inventory/reconcile", headers=adm_h).json()
    assert inv_rec["is_reconciled"] is True
    assert inv_rec["discrepancies"] == []
