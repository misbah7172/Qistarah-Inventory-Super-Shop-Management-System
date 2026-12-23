"""Comprehensive shipment lifecycle, snapshot, barcode, return, permission, and genealogy tests."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def _build_shippable_inventory(
    client: TestClient, headers: dict[str, str]
) -> dict[str, str]:
    esp32 = client.post(
        "/api/items",
        json={"sku": "COMP-ESP32-SHP", "name": "ESP32", "item_type": "component"},
        headers=headers,
    ).json()["id"]
    cmod = client.post(
        "/api/items",
        json={
            "sku": "CM-SHP-V1",
            "name": "Custom Module V1",
            "item_type": "custom_module",
            "is_serialized": True,
        },
        headers=headers,
    ).json()["id"]
    device = client.post(
        "/api/items",
        json={
            "sku": "FD-SHP-V1",
            "name": "Finished Tracker V1",
            "item_type": "finished_device",
            "is_serialized": True,
        },
        headers=headers,
    ).json()["id"]
    non_ser_mod = client.post(
        "/api/items",
        json={
            "sku": "CM-BULK",
            "name": "Bulk Custom Module",
            "item_type": "custom_module",
            "is_serialized": False,
        },
        headers=headers,
    ).json()["id"]

    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": cmod,
                "lines": [{"child_item_id": esp32, "quantity_per_unit": "1"}],
            },
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": device,
                "lines": [{"child_item_id": cmod, "quantity_per_unit": "1"}],
            },
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/inventory/receive",
            json={"item_id": esp32, "quantity": "5"},
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/inventory/receive",
            json={"item_id": non_ser_mod, "quantity": "2"},
            headers=headers,
        ).status_code
        == 201
    )

    # Build 3 custom modules -> QST-CM-000001..000003
    cm_batch = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": cmod, "quantity": 3},
        headers={**headers, "Idempotency-Key": "shp-cm-1"},
    ).json()
    # Assemble 1 finished device consuming QST-CM-000001 -> QST-FD-000001
    fd_batch = client.post(
        "/api/assemblies/execute",
        json={
            "output_item_id": device,
            "quantity": 1,
            "consumed_serials": {cmod: ["QST-CM-000001"]},
        },
        headers={**headers, "Idempotency-Key": "shp-fd-1"},
    ).json()
    assert cm_batch["output_serials"][1]["serial_number"] == "QST-CM-000002"
    assert fd_batch["output_serials"][0]["serial_number"] == "QST-FD-000001"
    return {"esp32": esp32, "cmod": cmod, "device": device, "bulk_mod": non_ser_mod}


def test_full_shipment_lifecycle_snapshot_returns_and_permissions(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="mgr_shp", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="op_shp", role=UserRole.OPERATOR)
    make_user(db_session, username="view_shp", role=UserRole.VIEWER)

    mgr_headers = login_client(client, "mgr_shp")
    ids = _build_shippable_inventory(client, mgr_headers)

    # Create recipient with saved address
    rec = client.post(
        "/api/recipients",
        json={
            "recipient_type": "customer",
            "name": "Acme Telemetry",
            "company_name": "Acme Corp",
            "phone": "+8801700000000",
            "initial_address": {
                "label": "HQ",
                "address_line": "123 Sensor Road",
                "city": "Dhaka",
                "country": "Bangladesh",
            },
        },
        headers=mgr_headers,
    )
    assert rec.status_code == 201
    rec_id = rec.json()["id"]
    addr_id = rec.json()["addresses"][0]["id"]

    # Operator can scan & prepare a draft shipment, but cannot confirm or dispatch
    client.post("/api/auth/logout", headers=mgr_headers)
    op_headers = login_client(client, "op_shp")

    scan_ok = client.get("/api/shipments/scan/QST-FD-000001")
    assert scan_ok.status_code == 200
    assert scan_ok.json()["eligible_for_shipment"] is True

    # Duplicate serial in draft shipment rejected
    dup_draft = client.post(
        "/api/shipments",
        json={
            "recipient_id": rec_id,
            "address_id": addr_id,
            "items": [
                {
                    "item_id": ids["cmod"],
                    "quantity": "2",
                    "serial_numbers": ["QST-CM-000002", "QST-CM-000002"],
                }
            ],
        },
        headers=op_headers,
    )
    assert dup_draft.status_code == 409

    # Unavailable quantity (>2 bulk modules) rejected on confirm
    over_draft = client.post(
        "/api/shipments",
        json={
            "recipient_id": rec_id,
            "address_id": addr_id,
            "items": [{"item_id": ids["bulk_mod"], "quantity": "5"}],
        },
        headers=op_headers,
    ).json()

    # Valid multi-item shipment: 1 device + 1 custom module + 1 bulk_mod
    draft_resp = client.post(
        "/api/shipments",
        json={
            "recipient_id": rec_id,
            "address_id": addr_id,
            "courier_name": "DHL Express",
            "tracking_number": "DHL-998877",
            "items": [
                {
                    "item_id": ids["device"],
                    "quantity": "1",
                    "serial_numbers": ["QST-FD-000001"],
                },
                {
                    "item_id": ids["cmod"],
                    "quantity": "1",
                    "serial_numbers": ["QST-CM-000002"],
                },
                {"item_id": ids["bulk_mod"], "quantity": "1"},
            ],
        },
        headers=op_headers,
    )
    assert draft_resp.status_code == 201
    shipment = draft_resp.json()
    shipment_id = shipment["id"]
    shipment_code = shipment["shipment_code"]
    assert shipment_code.startswith("QST-SHP-")

    # Operator blocked from confirming shipment
    assert (
        client.post(
            f"/api/shipments/{shipment_id}/confirm",
            headers={**op_headers, "Idempotency-Key": "op-deny"},
        ).status_code
        == 403
    )

    # Manager confirms over_draft -> fails 409 with zero stock change
    client.post("/api/auth/logout", headers=op_headers)
    mgr_headers = login_client(client, "mgr_shp")
    assert (
        client.post(
            f"/api/shipments/{over_draft['id']}/confirm",
            headers={**mgr_headers, "Idempotency-Key": "over-1"},
        ).status_code
        == 409
    )

    # Confirm valid shipment atomically + verify duplicate confirmation blocked by idempotency
    conf1 = client.post(
        f"/api/shipments/{shipment_id}/confirm",
        headers={**mgr_headers, "Idempotency-Key": "shp-conf-1"},
    )
    assert conf1.status_code == 200
    assert conf1.json()["status"] == "prepared"

    conf_dup = client.post(
        f"/api/shipments/{shipment_id}/confirm",
        headers={**mgr_headers, "Idempotency-Key": "shp-conf-1"},
    )
    assert conf_dup.status_code == 200
    assert conf_dup.json()["id"] == shipment_id

    # Shipped items removed from available stock; loose ESP32 untouched (still 2)
    dev_avail = Decimal(client.get(f"/api/items/{ids['device']}").json()["total_available"])
    cm_avail = Decimal(client.get(f"/api/items/{ids['cmod']}").json()["total_available"])
    bulk_avail = Decimal(client.get(f"/api/items/{ids['bulk_mod']}").json()["total_available"])
    esp_avail = Decimal(client.get(f"/api/items/{ids['esp32']}").json()["total_available"])
    assert dev_avail == Decimal("0")
    assert cm_avail == Decimal("1")
    assert bulk_avail == Decimal("1")
    assert esp_avail == Decimal("2")

    # Later update recipient's saved address -> historical shipment snapshot MUST remain unchanged!
    assert (
        client.patch(
            f"/api/recipients/{rec_id}/addresses/{addr_id}",
            json={"address_line": "999 New Corporate Tower", "city": "Chattogram"},
            headers=mgr_headers,
        ).status_code
        == 200
    )
    snap_check = client.get(f"/api/shipments/{shipment_id}").json()
    assert snap_check["snap_address_line"] == "123 Sensor Road"
    assert snap_check["snap_city"] == "Dhaka"

    # Invalid arbitrary transition (prepared -> delivered directly) rejected
    bad_jump = client.post(
        f"/api/shipments/{shipment_id}/status",
        json={"status": "delivered"},
        headers=mgr_headers,
    )
    assert bad_jump.status_code == 422

    # Valid workflow: dispatch -> in_transit -> manual tracking -> delivered
    assert (
        client.post(
            f"/api/shipments/{shipment_id}/dispatch",
            json={"location": "Dhaka Hub", "description": "Handed to DHL"},
            headers=mgr_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/shipments/{shipment_id}/status",
            json={"status": "in_transit", "location": "Regional Sorting Facility"},
            headers=mgr_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/shipments/{shipment_id}/tracking",
            json={"location": "Banani Hub", "description": "Arrived at local hub"},
            headers=mgr_headers,
        ).status_code
        == 200
    )
    deliv = client.post(
        f"/api/shipments/{shipment_id}/status",
        json={"status": "delivered", "location": "Acme HQ Reception"},
        headers=mgr_headers,
    )
    assert deliv.status_code == 200
    assert len(deliv.json()["tracking_events"]) >= 5

    # Scanning shipment barcode resolves full shipment + label endpoint works
    scan_shp = client.get(f"/api/shipments/scan/{shipment_code}")
    assert scan_shp.status_code == 200
    assert scan_shp.json()["scan_kind"] == "shipment"
    assert scan_shp.json()["shipment"]["shipment_code"] == shipment_code

    bc_resolve = client.get(f"/api/barcodes/resolve/{shipment_code}")
    assert bc_resolve.status_code == 200
    assert bc_resolve.json()["entity_type"] == "shipment"

    label = client.get(f"/api/shipments/{shipment_id}/label")
    assert label.status_code == 200
    assert label.json()["shipment_barcode"] == shipment_code

    # Component genealogy & shipment history remain intact on QST-FD-000001
    fd_sn = client.get("/api/serials/QST-FD-000001").json()
    assert fd_sn["status"] == "delivered"
    assert fd_sn["child_tree"][0]["serial_number"] == "QST-CM-000001"
    assert fd_sn["shipment_history"][0]["shipment_code"] == shipment_code

    # Controlled return: QST-FD-000001 as defective, QST-CM-000002 as good_condition
    ret = client.post(
        f"/api/shipments/{shipment_id}/return",
        json={
            "reason": "Device failed field test; unused module returned",
            "items": [
                {
                    "item_id": ids["device"],
                    "serial_number": "QST-FD-000001",
                    "quantity": "1",
                    "condition": "defective",
                },
                {
                    "item_id": ids["cmod"],
                    "serial_number": "QST-CM-000002",
                    "quantity": "1",
                    "condition": "good_condition",
                },
            ],
        },
        headers=mgr_headers,
    )
    assert ret.status_code == 200

    # Returned items MUST NOT automatically become available stock!
    assert Decimal(client.get(f"/api/items/{ids['device']}").json()["total_available"]) == Decimal(
        "0"
    )
    assert Decimal(client.get(f"/api/items/{ids['cmod']}").json()["total_available"]) == Decimal(
        "1"
    )

    ret_items = ret.json()["returns"][0]["items"]
    defective_ri = next(ri for ri in ret_items if ri["serial_number"] == "QST-FD-000001")
    good_ri = next(ri for ri in ret_items if ri["serial_number"] == "QST-CM-000002")

    # Defective item CANNOT be released into available stock
    assert (
        client.post(
            f"/api/shipments/{shipment_id}/return-items/{defective_ri['id']}/release",
            json={"action": "release_to_stock"},
            headers=mgr_headers,
        ).status_code
        == 422
    )
    # Quarantine defective unit explicitly
    assert (
        client.post(
            f"/api/shipments/{shipment_id}/return-items/{defective_ri['id']}/release",
            json={"action": "quarantine_defect", "notes": "Sent to repair bench"},
            headers=mgr_headers,
        ).status_code
        == 200
    )
    # Release good_condition module -> returns to available stock & status in_stock
    assert (
        client.post(
            f"/api/shipments/{shipment_id}/return-items/{good_ri['id']}/release",
            json={"action": "release_to_stock", "notes": "Passed bench QC"},
            headers=mgr_headers,
        ).status_code
        == 200
    )
    assert Decimal(client.get(f"/api/items/{ids['cmod']}").json()["total_available"]) == Decimal(
        "2"
    )
    assert client.get("/api/serials/QST-CM-000002").json()["status"] == "in_stock"

    # Shipment reports & CSV export all work
    for rep_path in (
        "/api/reports/shipments/history",
        "/api/reports/shipments/by-vendor",
        "/api/reports/shipments/by-serial",
        "/api/reports/shipments/by-recipient",
        "/api/reports/shipments/returns",
    ):
        r = client.get(rep_path)
        assert r.status_code == 200
        assert len(r.json()) >= 1
        r_csv = client.get(f"{rep_path}?export=csv")
        assert r_csv.status_code == 200
        assert "text/csv" in r_csv.headers["content-type"]

    # Viewer is read-only
    client.post("/api/auth/logout", headers=mgr_headers)
    view_headers = login_client(client, "view_shp")
    assert client.get("/api/shipments").status_code == 200
    assert (
        client.post(
            "/api/shipments",
            json={"recipient_id": rec_id, "address_id": addr_id},
            headers=view_headers,
        ).status_code
        == 403
    )

    # Ledger reconciliation passes 100%
    assert client.get("/api/inventory/reconcile").json()["is_reconciled"] is True


def test_cancelling_prepared_shipment_restores_stock(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="mgr_cancel", role=UserRole.INVENTORY_MANAGER)
    headers = login_client(client, "mgr_cancel")
    ids = _build_shippable_inventory(client, headers)

    rec = client.post(
        "/api/recipients",
        json={
            "name": "Cancel Test Client",
            "initial_address": {
                "address_line": "10 Test Way",
                "city": "Dhaka",
                "country": "Bangladesh",
            },
        },
        headers=headers,
    ).json()

    sh = client.post(
        "/api/shipments",
        json={
            "recipient_id": rec["id"],
            "items": [
                {
                    "item_id": ids["cmod"],
                    "quantity": "1",
                    "serial_numbers": ["QST-CM-000003"],
                }
            ],
        },
        headers=headers,
    ).json()

    assert (
        client.post(
            f"/api/shipments/{sh['id']}/confirm",
            headers={**headers, "Idempotency-Key": "cancel-conf-1"},
        ).status_code
        == 200
    )
    assert Decimal(client.get(f"/api/items/{ids['cmod']}").json()["total_available"]) == Decimal(
        "1"
    )

    cancelled = client.post(
        f"/api/shipments/{sh['id']}/cancel",
        json={"reason": "Customer postponed order"},
        headers=headers,
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert Decimal(client.get(f"/api/items/{ids['cmod']}").json()["total_available"]) == Decimal(
        "2"
    )
    assert client.get("/api/serials/QST-CM-000003").json()["status"] == "in_stock"
    assert client.get("/api/inventory/reconcile").json()["is_reconciled"] is True
