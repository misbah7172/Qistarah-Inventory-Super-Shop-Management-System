"""Tests for maker-checker stock adjustments, unit quick-add, and item suggestions."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_quick_add_units_and_item_suggestions(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="adm_u", role=UserRole.ADMIN)
    make_user(db_session, username="mgr_u", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="op_u", role=UserRole.OPERATOR)

    op_h = login_client(client, "op_u")
    assert (
        client.post("/api/settings/units", json={"unit": "box"}, headers=op_h).status_code
        == 403
    )
    client.post("/api/auth/logout", headers=op_h)

    # Inventory manager can quick-add units inline for item creation
    mgr_h = login_client(client, "mgr_u")
    res_add = client.post("/api/settings/units", json={"unit": "Box"}, headers=mgr_h)
    assert res_add.status_code == 200
    assert "box" in res_add.json()["allowed_units"]

    # Adding vendor + item feeds /items/suggestions
    v_res = client.post(
        "/api/recipients",
        json={
            "recipient_type": "vendor",
            "name": "Hasan Supply",
            "company_name": "Alpha Vendors Ltd",
        },
        headers=mgr_h,
    )
    assert v_res.status_code == 201

    it_res = client.post(
        "/api/items",
        json={
            "sku": "COMP-BOX-01",
            "name": "Enclosure Kit",
            "item_type": "component",
            "brand": "QistarahMech",
            "supplier": "Direct Factory",
            "unit_of_measure": "box",
        },
        headers=mgr_h,
    )
    assert it_res.status_code == 201

    sugg = client.get("/api/items/suggestions", headers=mgr_h)
    assert sugg.status_code == 200
    assert "QistarahMech" in sugg.json()["brands"]
    assert "Direct Factory" in sugg.json()["suppliers"]
    assert "Alpha Vendors Ltd" in sugg.json()["suppliers"]
    client.post("/api/auth/logout", headers=mgr_h)

    # Only Admin can remove unused units; core 'pcs' and used 'box' cannot be removed
    adm_h = login_client(client, "adm_u")
    assert (
        client.post("/api/settings/units", json={"unit": "pallet"}, headers=adm_h).status_code
        == 200
    )
    assert client.delete("/api/settings/units/pcs", headers=adm_h).status_code == 422
    assert client.delete("/api/settings/units/box", headers=adm_h).status_code == 409
    del_ok = client.delete("/api/settings/units/pallet", headers=adm_h)
    assert del_ok.status_code == 200
    assert "pallet" not in del_ok.json()["allowed_units"]


def test_maker_checker_stock_adjustment_workflow(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="adm_check1", role=UserRole.ADMIN)
    make_user(db_session, username="mgr_maker", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="op_blocked", role=UserRole.OPERATOR)

    adm_h = login_client(client, "adm_check1")

    # Create non-serialized + serialized items and receive stock
    comp = client.post(
        "/api/items",
        json={
            "sku": "COMP-MC-01",
            "name": "Copper Gasket",
            "item_type": "component",
            "unit_of_measure": "pcs",
            "unit_cost": "5.00",
        },
        headers=adm_h,
    ).json()
    prn = client.post(
        "/api/items",
        json={
            "sku": "PRN-MC-01",
            "name": "Thermal Printer",
            "item_type": "component",
            "unit_of_measure": "pcs",
            "unit_cost": "100.00",
            "is_serialized": True,
        },
        headers=adm_h,
    ).json()

    client.post(
        "/api/inventory/receive",
        json={"item_id": comp["id"], "quantity": "10", "unit_cost": "5.00"},
        headers=adm_h,
    )
    client.post(
        "/api/inventory/receive",
        json={
            "item_id": prn["id"],
            "quantity": "2",
            "unit_cost": "100.00",
            "serial_numbers": ["SN-PRN-A1", "SN-PRN-A2"],
        },
        headers=adm_h,
    )
    client.post("/api/auth/logout", headers=adm_h)

    # Operator cannot access adjustment requests at all
    op_h = login_client(client, "op_blocked")
    assert client.get("/api/inventory/adjustments", headers=op_h).status_code == 403
    assert (
        client.post(
            "/api/inventory/adjustments",
            json={
                "reason_category": "cycle_count",
                "reason_notes": "Attempted by operator",
                "lines": [{"item_id": comp["id"], "counted_qty": "8"}],
            },
            headers=op_h,
        ).status_code
        == 403
    )
    client.post("/api/auth/logout", headers=op_h)

    # Inventory Manager submits a multi-line count request (pending)
    mgr_h = login_client(client, "mgr_maker")
    req_res = client.post(
        "/api/inventory/adjustments",
        json={
            "reason_category": "damaged",
            "reason_notes": "Shelf count found 8 gaskets and 1 cracked printer SN-PRN-A1",
            "lines": [
                {"item_id": comp["id"], "counted_qty": "8"},
                {
                    "item_id": prn["id"],
                    "counted_qty": "1",
                    "direction": "defect_scrap",
                    "serial_numbers": ["SN-PRN-A1"],
                },
            ],
        },
        headers=mgr_h,
    )
    assert req_res.status_code == 201, req_res.text
    adj = req_res.json()
    assert adj["status"] == "pending"
    assert adj["reference_code"].startswith("QST-ADJ-")
    assert adj["total_cost_impact"] == "-110.0000"

    # Stock balances MUST NOT change while request is still pending!
    assert (
        client.get(f"/api/items/{comp['id']}", headers=mgr_h).json()["total_on_hand"]
        == "10.0000"
    )
    assert client.get(f"/api/items/{prn['id']}", headers=mgr_h).json()["total_on_hand"] == "2.0000"

    # Manager cannot self-approve or reject
    assert (
        client.post(f"/api/inventory/adjustments/{adj['id']}/approve", headers=mgr_h).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/inventory/adjustments/{adj['id']}/reject",
            json={"decision_notes": "Self reject"},
            headers=mgr_h,
        ).status_code
        == 403
    )

    # Also test rejection + cancel by manager
    rej_req = client.post(
        "/api/inventory/adjustments",
        json={
            "reason_category": "cycle_count",
            "reason_notes": "Bonus found piece test",
            "lines": [{"item_id": comp["id"], "counted_qty": "11"}],
        },
        headers=mgr_h,
    ).json()
    cancel_req = client.post(
        "/api/inventory/adjustments",
        json={
            "reason_category": "cycle_count",
            "reason_notes": "Withdrawn request test",
            "lines": [{"item_id": comp["id"], "counted_qty": "12"}],
        },
        headers=mgr_h,
    ).json()
    assert (
        client.post(
            f"/api/inventory/adjustments/{cancel_req['id']}/cancel", headers=mgr_h
        ).json()["status"]
        == "cancelled"
    )
    client.post("/api/auth/logout", headers=mgr_h)

    # Admin approves main request and rejects second request
    adm_h = login_client(client, "adm_check1")
    rej_done = client.post(
        f"/api/inventory/adjustments/{rej_req['id']}/reject",
        json={"decision_notes": "Recount needed"},
        headers=adm_h,
    )
    assert rej_done.status_code == 200
    assert rej_done.json()["status"] == "rejected"

    app_done = client.post(
        f"/api/inventory/adjustments/{adj['id']}/approve",
        json={"decision_notes": "Verified broken unit and count variance"},
        headers=adm_h,
    )
    assert app_done.status_code == 200, app_done.text
    approved = app_done.json()
    assert approved["status"] == "approved"
    assert approved["approved_by_username"] == "adm_check1"
    assert all(line["movement_id"] is not None for line in approved["lines"])

    # Balances & serial state updated atomically
    assert client.get(f"/api/items/{comp['id']}", headers=adm_h).json()["total_on_hand"] == "8.0000"
    assert client.get(f"/api/items/{prn['id']}", headers=adm_h).json()["total_on_hand"] == "1.0000"

    serials = client.get(f"/api/serials?item_id={prn['id']}", headers=adm_h).json()
    by_sn = {s["serial_number"]: s for s in serials}
    assert by_sn["SN-PRN-A1"]["status"] == "damaged"
    assert by_sn["SN-PRN-A2"]["status"] == "in_stock"

    # Movements linked to an approved adjustment cannot be hard-deleted (409)
    comp_mov_id = next(
        ln["movement_id"] for ln in approved["lines"] if ln["item_id"] == comp["id"]
    )
    assert client.delete(f"/api/movements/{comp_mov_id}", headers=adm_h).status_code == 409

    # Two-admin separation of duties: creating a second Admin blocks self-approval
    make_user(db_session, username="adm_check2", role=UserRole.ADMIN)
    own_req = client.post(
        "/api/inventory/adjustments",
        json={
            "reason_category": "found_stock",
            "reason_notes": "Found extra copper gasket on bottom shelf",
            "lines": [{"item_id": comp["id"], "counted_qty": "9"}],
        },
        headers=adm_h,
    ).json()
    assert (
        client.post(
            f"/api/inventory/adjustments/{own_req['id']}/approve", headers=adm_h
        ).status_code
        == 403
    )
    client.post("/api/auth/logout", headers=adm_h)

    adm2_h = login_client(client, "adm_check2")
    assert (
        client.post(
            f"/api/inventory/adjustments/{own_req['id']}/approve", headers=adm2_h
        ).status_code
        == 200
    )
    assert (
        client.get(f"/api/items/{comp['id']}", headers=adm2_h).json()["total_on_hand"]
        == "9.0000"
    )

    rec = client.get("/api/inventory/reconcile", headers=adm2_h).json()
    assert rec["is_reconciled"] is True
    assert rec["discrepancies"] == []
