"""Purchase order lifecycle, On Order tracking, partial receiving, and reorder tests."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_purchase_order_lifecycle_on_order_receiving_and_reorder(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="po_admin", role=UserRole.ADMIN)
    make_user(db_session, username="po_op", role=UserRole.OPERATOR)
    make_user(db_session, username="po_viewer", role=UserRole.VIEWER)

    admin_headers = login_client(client, "po_admin")

    # 1. Create vendor + component with low-stock threshold
    vendor = client.post(
        "/api/recipients",
        json={
            "recipient_type": "vendor",
            "name": "DigiKey Rep",
            "company_name": "DigiKey Electronics",
            "initial_address": {
                "label": "Warehouse",
                "address_line": "701 Brooks Ave S",
                "city": "Thief River Falls",
                "country": "US",
            },
        },
        headers=admin_headers,
    ).json()

    comp = client.post(
        "/api/items",
        json={
            "sku": "PO-ESP32-WROOM",
            "name": "ESP32-WROOM-32E",
            "item_type": "component",
            "supplier": "DigiKey Electronics",
            "min_stock_threshold": "10",
            "unit_cost": "4.00",
        },
        headers=admin_headers,
    ).json()

    # Low stock reorder suggestion appears because available(0) + on_order(0) <= 10
    suggestions = client.get("/api/purchase-orders/reorder-suggestions").json()
    assert len(suggestions) == 1
    assert suggestions[0]["sku"] == "PO-ESP32-WROOM"
    assert Decimal(suggestions[0]["suggested_order_qty"]) == Decimal("20")

    # 2. Draft PO does NOT increment total_on_order until submitted
    draft_po = client.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor["id"],
            "submit_immediately": False,
            "items": [
                {
                    "item_id": comp["id"],
                    "quantity_ordered": "15",
                    "unit_cost": "4.00",
                }
            ],
        },
        headers=admin_headers,
    ).json()
    assert draft_po["status"] == "draft"
    assert Decimal(client.get(f"/api/items/{comp['id']}").json()["total_on_order"]) == Decimal("0")

    # Submit PO -> ordered -> total_on_order becomes 15, reorder list clears
    submitted_po = client.post(
        f"/api/purchase-orders/{draft_po['id']}/submit",
        headers=admin_headers,
    ).json()
    assert submitted_po["status"] == "ordered"
    assert Decimal(client.get(f"/api/items/{comp['id']}").json()["total_on_order"]) == Decimal(
        "15"
    )
    assert client.get("/api/purchase-orders/reorder-suggestions").json() == []

    # Open PO reports contain the ordered item, and deleting ordered PO is blocked
    open_po_rows = client.get("/api/reports/open-po-items").json()
    assert len(open_po_rows) == 1
    assert Decimal(open_po_rows[0]["on_order_qty"]) == Decimal("15")
    assert (
        client.delete(f"/api/purchase-orders/{draft_po['id']}", headers=admin_headers).status_code
        == 409
    )
    # Item cannot be force-deleted while active ordered PO references it
    assert (
        client.delete(f"/api/items/{comp['id']}?force=true", headers=admin_headers).status_code
        == 409
    )

    # 3. Partial Receive: 6 units @ actual $6.00 (weighted-avg updates to $6.00)
    po_item_id = submitted_po["items"][0]["id"]
    partial_res = client.post(
        f"/api/purchase-orders/{draft_po['id']}/receive",
        json={
            "supplier_invoice_ref": "INV-1001",
            "lines": [
                {
                    "po_item_id": po_item_id,
                    "quantity_received": "6",
                    "unit_cost": "6.00",
                }
            ],
        },
        headers=admin_headers,
    )
    assert partial_res.status_code == 200
    partial_po = partial_res.json()
    assert partial_po["status"] == "partially_received"
    assert len(partial_po["receipts"]) == 1

    comp_mid = client.get(f"/api/items/{comp['id']}").json()
    assert Decimal(comp_mid["total_available"]) == Decimal("6")
    assert Decimal(comp_mid["total_on_order"]) == Decimal("9")
    assert Decimal(comp_mid["unit_cost"]) == Decimal("6.0000")

    # Over-receiving remaining quantity fails cleanly (409)
    over_res = client.post(
        f"/api/purchase-orders/{draft_po['id']}/receive",
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "10"}]},
        headers=admin_headers,
    )
    assert over_res.status_code == 409

    # 4. Operator can receive remaining 9 units @ $4.00 -> WAC = (6*6 + 9*4)/15 = $4.80
    op_headers = login_client(client, "po_op")
    # Operator cannot create or cancel POs (403)
    assert (
        client.post(
            "/api/purchase-orders",
            json={
                "supplier_name": "Blocked Vendor",
                "items": [{"item_id": comp["id"], "quantity_ordered": "1", "unit_cost": "1"}],
            },
            headers=op_headers,
        ).status_code
        == 403
    )

    final_res = client.post(
        f"/api/purchase-orders/{draft_po['id']}/receive",
        json={
            "supplier_invoice_ref": "INV-1002",
            "lines": [
                {
                    "po_item_id": po_item_id,
                    "quantity_received": "9",
                    "unit_cost": "4.00",
                }
            ],
        },
        headers=op_headers,
    )
    # Phase 1 part 3b: a cost override on receipt needs costs:read (the operator lacks it).
    assert final_res.status_code == 403, final_res.text
    op_view = client.get(f"/api/purchase-orders/{draft_po['id']}").json()
    assert op_view["items"][0]["unit_cost"] is None
    po_admin_headers = login_client(client, "po_admin")
    final_res = client.post(
        f"/api/purchase-orders/{draft_po['id']}/receive",
        json={
            "supplier_invoice_ref": "INV-1002",
            "lines": [
                {
                    "po_item_id": po_item_id,
                    "quantity_received": "9",
                    "unit_cost": "4.00",
                }
            ],
        },
        headers=po_admin_headers,
    )
    assert final_res.status_code == 200
    assert final_res.json()["status"] == "received"

    comp_end = client.get(f"/api/items/{comp['id']}").json()
    assert Decimal(comp_end["total_available"]) == Decimal("15")
    assert Decimal(comp_end["total_on_order"]) == Decimal("0")
    assert Decimal(comp_end["unit_cost"]) == Decimal("4.8000")

    # 5. Viewer can read POs & reports, cannot receive
    login_client(client, "po_viewer")
    assert client.get("/api/purchase-orders").status_code == 200
    assert client.get("/api/reports/purchase-orders?export=csv").status_code == 200

    # 6. Admin can create a draft PO and delete it, plus cancel an ordered PO
    admin_headers = login_client(client, "po_admin")
    cancel_po = client.post(
        "/api/purchase-orders",
        json={
            "supplier_name": "Mouser",
            "submit_immediately": True,
            "items": [{"item_id": comp["id"], "quantity_ordered": "5", "unit_cost": "5.00"}],
        },
        headers=admin_headers,
    ).json()
    assert Decimal(client.get(f"/api/items/{comp['id']}").json()["total_on_order"]) == Decimal("5")

    cancelled = client.post(
        f"/api/purchase-orders/{cancel_po['id']}/cancel",
        json={"reason": "Vendor out of stock"},
        headers=admin_headers,
    ).json()
    assert cancelled["status"] == "cancelled"
    assert Decimal(client.get(f"/api/items/{comp['id']}").json()["total_on_order"]) == Decimal("0")

    del_draft = client.post(
        "/api/purchase-orders",
        json={
            "supplier_name": "Temp Draft Supplier",
            "items": [{"item_id": comp["id"], "quantity_ordered": "2", "unit_cost": "3.00"}],
        },
        headers=admin_headers,
    ).json()
    assert (
        client.delete(f"/api/purchase-orders/{del_draft['id']}", headers=admin_headers).status_code
        == 204
    )

    reconcile = client.get("/api/inventory/reconcile", headers=admin_headers).json()
    assert reconcile["is_reconciled"] is True
