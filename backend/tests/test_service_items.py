"""End-to-end tests for non-stock Service items (Domain, Software, Subscriptions)."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_service_item_lifecycle_po_and_shipment_non_stock(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="svc_admin", role=UserRole.ADMIN)
    headers = login_client(client, "svc_admin")

    # 1. Create domain & software services (forces non-serialized, stock_status='service')
    dom_resp = client.post(
        "/api/items",
        json={
            "sku": "SRV-DOM-01",
            "name": "Annual Domain Registration (.com)",
            "item_type": "service",
            "brand": "Cloudflare",
            "supplier": "Cloudflare Registrar",
            "part_number": "DOM-COM-1Y",
            "unit_of_measure": "year",
            "unit_cost": "10.50",
            "selling_price": "25.00",
            "is_serialized": True,
        },
        headers=headers,
    )
    assert dom_resp.status_code == 201, dom_resp.text
    dom = dom_resp.json()
    assert dom["item_type"] == "service"
    assert dom["is_serialized"] is False
    assert dom["unit_of_measure"] == "year"

    sw_resp = client.post(
        "/api/items",
        json={
            "sku": "SRV-SAAS-01",
            "name": "Software Monitoring Subscription",
            "item_type": "service",
            "unit_of_measure": "month",
            "unit_cost": "15.00",
            "selling_price": "49.00",
            "min_stock_threshold": "5",
        },
        headers=headers,
    )
    assert sw_resp.status_code == 201
    sw = sw_resp.json()

    # Listing shows stock_status='service' and excludes services from out_of_stock / low_stock
    svc_list = client.get("/api/items?item_type=service", headers=headers).json()
    assert svc_list["total"] == 2
    assert all(it["stock_status"] == "service" for it in svc_list["items"])

    oos_list = client.get("/api/items?stock_status=out_of_stock", headers=headers).json()
    assert all(it["id"] not in {dom["id"], sw["id"]} for it in oos_list["items"])

    low_report = client.get("/api/reports/low-stock", headers=headers).json()
    assert all(r["sku"] not in {"SRV-DOM-01", "SRV-SAAS-01"} for r in low_report)

    reorder_resp = client.get("/api/purchase-orders/reorder-suggestions", headers=headers)
    assert reorder_resp.status_code == 200
    assert all(r["sku"] not in {"SRV-DOM-01", "SRV-SAAS-01"} for r in reorder_resp.json())

    # 2. Physical warehouse actions and BOM definitions are rejected for services
    locs = client.get("/api/locations", headers=headers).json()
    main_loc_id = locs[0]["id"]

    recv_err = client.post(
        "/api/inventory/receive",
        json={
            "item_id": dom["id"],
            "location_id": main_loc_id,
            "quantity": "1",
            "movement_type": "opening_balance",
        },
        headers=headers,
    )
    assert recv_err.status_code == 422

    bom_err = client.post(
        "/api/boms",
        json={
            "output_item_id": dom["id"],
            "lines": [{"child_item_id": sw["id"], "quantity_per_unit": "1"}],
        },
        headers=headers,
    )
    assert bom_err.status_code == 422

    # 3. Purchasing a service on a PO tracks On Order and receives cleanly with zero shelf stock
    po_resp = client.post(
        "/api/purchase-orders",
        json={
            "supplier_name": "Cloudflare Registrar",
            "submit_immediately": True,
            "items": [
                {
                    "item_id": dom["id"],
                    "quantity_ordered": "2",
                    "unit_cost": "12.00",
                }
            ],
        },
        headers=headers,
    )
    assert po_resp.status_code == 201, po_resp.text
    po = po_resp.json()

    dom_detail_before = client.get(f"/api/items/{dom['id']}", headers=headers).json()
    assert dom_detail_before["total_on_order"] == "2.0000"

    po_recv = client.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "lines": [
                {
                    "po_item_id": po["items"][0]["id"],
                    "quantity_received": "2",
                    "unit_cost": "12.00",
                }
            ]
        },
        headers=headers,
    )
    assert po_recv.status_code == 200, po_recv.text
    po_after = po_recv.json()
    assert po_after["status"] == "received"
    assert po_after["receipts"][0]["lines"][0]["stock_movement_id"] is None

    dom_detail_after = client.get(f"/api/items/{dom['id']}", headers=headers).json()
    assert Decimal(dom_detail_after["total_on_hand"]) == Decimal("0")
    assert Decimal(dom_detail_after["unit_cost"]) == Decimal("12.0000")
    assert Decimal(dom_detail_after["total_on_order"]) == Decimal("0")

    # 4. Barcode scan + Shipment / Delivery workflow supports services with zero stock
    bc_resp = client.post(
        "/api/barcodes",
        json={
            "barcode_value": "SVC-DOM-2026",
            "symbology": "QR",
            "entity_type": "item",
            "item_id": dom["id"],
        },
        headers=headers,
    )
    assert bc_resp.status_code == 201

    scan_ship = client.get("/api/shipments/scan/SVC-DOM-2026", headers=headers)
    assert scan_ship.status_code == 200
    assert scan_ship.json()["eligible_for_shipment"] is True

    cust = client.post(
        "/api/recipients",
        json={
            "recipient_type": "customer",
            "name": "Acme Digital Client",
            "initial_address": {
                "label": "Office",
                "address_line": "100 Cloud Way",
                "city": "Dhaka",
                "country": "Bangladesh",
            },
        },
        headers=headers,
    ).json()

    ship_resp = client.post(
        "/api/shipments",
        json={
            "recipient_id": cust["id"],
            "items": [{"item_id": dom["id"], "quantity": "2", "unit_price": "25.00"}],
        },
        headers=headers,
    )
    assert ship_resp.status_code == 201, ship_resp.text
    ship_id = ship_resp.json()["id"]

    confirm_resp = client.post(f"/api/shipments/{ship_id}/confirm", headers=headers)
    assert confirm_resp.status_code == 200, confirm_resp.text
    assert confirm_resp.json()["status"] == "prepared"

    dispatch_resp = client.post(
        f"/api/shipments/{ship_id}/dispatch",
        json={"description": "Domain provisioned"},
        headers=headers,
    )
    assert dispatch_resp.status_code == 200

    deliver_resp = client.post(
        f"/api/shipments/{ship_id}/status",
        json={"status": "delivered"},
        headers=headers,
    )
    assert deliver_resp.status_code == 200

    ret_err = client.post(
        f"/api/shipments/{ship_id}/return",
        json={
            "reason": "Test service return",
            "items": [{"item_id": dom["id"], "quantity": "1", "condition": "good_condition"}],
        },
        headers=headers,
    )
    assert ret_err.status_code == 422

    cogs = client.get("/api/reports/shipments/cogs", headers=headers).json()
    svc_cogs = [r for r in cogs if r["item_sku"] == "SRV-DOM-01"]
    assert len(svc_cogs) == 1
    assert Decimal(svc_cogs[0]["total_revenue"]) == Decimal("50.0000")
    assert Decimal(svc_cogs[0]["total_cogs"]) == Decimal("24.0000")
