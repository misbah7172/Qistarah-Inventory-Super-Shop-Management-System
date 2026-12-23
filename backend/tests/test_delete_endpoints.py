"""Deletion safety and audit behavior tests across items, barcodes, BOMs, and catalogue."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_delete_unreferenced_vs_referenced_entities(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="del_admin", role=UserRole.ADMIN)
    headers = login_client(client, "del_admin")

    # 1. Category & Location delete when unused, blocked on MAIN or when in use
    cat = client.post("/api/categories", json={"name": "Temp Cat"}, headers=headers).json()
    assert client.delete(f"/api/categories/{cat['id']}", headers=headers).status_code == 204

    cat2 = client.post("/api/categories", json={"name": "Used Cat"}, headers=headers).json()
    loc = client.post(
        "/api/locations",
        json={"code": "TMP-LOC", "name": "Temp Rack", "location_type": "rack"},
        headers=headers,
    ).json()

    locs = client.get("/api/locations").json()
    main_loc = next(entry for entry in locs if entry["code"] == "MAIN")
    assert client.delete(f"/api/locations/{main_loc['id']}", headers=headers).status_code == 422
    assert client.delete(f"/api/locations/{loc['id']}", headers=headers).status_code == 204

    # 2. Item + Barcode delete when unused
    temp_item = client.post(
        "/api/items",
        json={
            "sku": "TMP-ITEM-DEL",
            "name": "Unused Temp Item",
            "item_type": "component",
            "category_id": cat2["id"],
        },
        headers=headers,
    ).json()
    # Category in use cannot be deleted
    assert client.delete(f"/api/categories/{cat2['id']}", headers=headers).status_code == 409

    bc = client.post(
        f"/api/barcodes/items/{temp_item['id']}/generate", headers=headers
    ).json()
    assert client.delete(f"/api/barcodes/{bc['id']}", headers=headers).status_code == 204
    assert client.delete(f"/api/items/{temp_item['id']}", headers=headers).status_code == 204
    assert client.get(f"/api/items/{temp_item['id']}").status_code == 404
    # Now category is unused and can be deleted
    assert client.delete(f"/api/categories/{cat2['id']}", headers=headers).status_code == 204

    # 3. Item referenced by stock movement cannot be hard-deleted (409), only archived
    comp = client.post(
        "/api/items",
        json={"sku": "COMP-KEEP", "name": "Used Component", "item_type": "component"},
        headers=headers,
    ).json()
    assert (
        client.post(
            "/api/inventory/receive",
            json={"item_id": comp["id"], "quantity": "5"},
            headers=headers,
        ).status_code
        == 201
    )
    del_used_item = client.delete(f"/api/items/{comp['id']}", headers=headers)
    assert del_used_item.status_code == 409

    # 4. BOM delete works if unused, blocked once executed in a batch
    mod = client.post(
        "/api/items",
        json={"sku": "CM-BOMDEL", "name": "Mod For BOM Delete", "item_type": "custom_module"},
        headers=headers,
    ).json()
    bom_unused = client.post(
        "/api/boms",
        json={
            "output_item_id": mod["id"],
            "lines": [{"child_item_id": comp["id"], "quantity_per_unit": "1"}],
        },
        headers=headers,
    ).json()
    assert client.delete(f"/api/boms/{bom_unused['id']}", headers=headers).status_code == 204

    bom_used = client.post(
        "/api/boms",
        json={
            "output_item_id": mod["id"],
            "lines": [{"child_item_id": comp["id"], "quantity_per_unit": "1"}],
        },
        headers=headers,
    ).json()
    mfg_res = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": mod["id"], "quantity": 1},
        headers={**headers, "Idempotency-Key": "del-bom-batch-1"},
    )
    assert mfg_res.status_code == 201
    mod_serial = mfg_res.json()["output_serials"][0]["serial_number"]
    assert client.delete(f"/api/boms/{bom_used['id']}", headers=headers).status_code == 409

    # 5. Recipient + Address delete and Draft vs Prepared shipment delete
    rec = client.post(
        "/api/recipients",
        json={
            "recipient_type": "customer",
            "name": "Temp Customer",
            "initial_address": {
                "label": "HQ",
                "address_line": "123 Street",
                "city": "Dhaka",
                "country": "BD",
            },
        },
        headers=headers,
    ).json()
    addr_id = rec["addresses"][0]["id"]
    assert (
        client.delete(
            f"/api/recipients/{rec['id']}/addresses/{addr_id}", headers=headers
        ).status_code
        == 204
    )
    assert client.delete(f"/api/recipients/{rec['id']}", headers=headers).status_code == 204

    rec2 = client.post(
        "/api/recipients",
        json={
            "recipient_type": "customer",
            "name": "Active Customer",
            "initial_address": {
                "label": "HQ",
                "address_line": "456 Road",
                "city": "Dhaka",
                "country": "BD",
            },
        },
        headers=headers,
    ).json()
    draft_shp = client.post(
        "/api/shipments",
        json={
            "recipient_id": rec2["id"],
            "address_id": rec2["addresses"][0]["id"],
            "items": [{"item_id": mod["id"], "quantity": "1"}],
        },
        headers=headers,
    ).json()
    assert client.delete(f"/api/shipments/{draft_shp['id']}", headers=headers).status_code == 204

    prep_shp = client.post(
        "/api/shipments",
        json={
            "recipient_id": rec2["id"],
            "address_id": rec2["addresses"][0]["id"],
            "items": [
                {
                    "item_id": mod["id"],
                    "quantity": "1",
                    "serial_numbers": [mod_serial],
                }
            ],
        },
        headers=headers,
    ).json()
    assert (
        client.post(
            f"/api/shipments/{prep_shp['id']}/confirm",
            headers={**headers, "Idempotency-Key": "del-shp-confirm-1"},
        ).status_code
        == 200
    )
    assert client.delete(f"/api/shipments/{prep_shp['id']}", headers=headers).status_code == 409
    assert client.delete(f"/api/recipients/{rec2['id']}", headers=headers).status_code == 409


def test_delete_movement_and_admin_force_delete_item(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="fd_admin", role=UserRole.ADMIN)
    make_user(db_session, username="fd_mgr", role=UserRole.INVENTORY_MANAGER)
    admin_headers = login_client(client, "fd_admin")

    comp = client.post(
        "/api/items",
        json={"sku": "FD-COMP", "name": "Force Del Comp", "item_type": "component"},
        headers=admin_headers,
    ).json()
    mod = client.post(
        "/api/items",
        json={"sku": "FD-MOD", "name": "Force Del Mod", "item_type": "custom_module"},
        headers=admin_headers,
    ).json()
    client.post(
        f"/api/barcodes/items/{comp['id']}/generate",
        headers=admin_headers,
    )
    client.post(
        "/api/boms",
        json={
            "output_item_id": mod["id"],
            "lines": [{"child_item_id": comp["id"], "quantity_per_unit": "2"}],
        },
        headers=admin_headers,
    )

    mov_1 = client.post(
        "/api/inventory/receive",
        json={"item_id": comp["id"], "quantity": "10"},
        headers=admin_headers,
    ).json()
    mov_2 = client.post(
        "/api/inventory/receive",
        json={"item_id": comp["id"], "quantity": "4"},
        headers=admin_headers,
    ).json()

    # Delete standalone purchase_receive movement updates balance and stays reconciled
    assert client.delete(f"/api/movements/{mov_2['id']}", headers=admin_headers).status_code == 204
    reconcile_1 = client.get("/api/inventory/reconcile", headers=admin_headers).json()
    assert reconcile_1["is_reconciled"] is True

    # Execute manufacturing batch consuming 4 units of FD-COMP (leaving 6 on hand)
    batch_res = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": mod["id"], "quantity": 2},
        headers={**admin_headers, "Idempotency-Key": "fd-batch-1"},
    )
    assert batch_res.status_code == 201
    batch_id = batch_res.json()["id"]

    # Deleting mov_1 (+10) now fails (409) because only 6 remain on hand
    assert client.delete(f"/api/movements/{mov_1['id']}", headers=admin_headers).status_code == 409

    # Deleting an assembly_consumption movement directly is also blocked (409)
    comp_moves = client.get(
        f"/api/movements?item_id={comp['id']}", headers=admin_headers
    ).json()["items"]
    cons_move = next(m for m in comp_moves if m["movement_type"] == "assembly_consumption")
    assert (
        client.delete(
            f"/api/movements/{cons_move['id']}", headers=admin_headers
        ).status_code
        == 409
    )

    # Non-admin cannot force delete (403)
    mgr_headers = login_client(client, "fd_mgr")
    assert (
        client.delete(
            f"/api/items/{mod['id']}?force=true", headers=mgr_headers
        ).status_code
        == 403
    )
    admin_headers = login_client(client, "fd_admin")
    # Admin force delete blocked (409) while non-reversed batch still exists
    assert (
        client.delete(
            f"/api/items/{mod['id']}?force=true", headers=admin_headers
        ).status_code
        == 409
    )

    # Reverse batch first, then force delete both mod and comp cleanly
    rev_res = client.post(
        f"/api/manufacturing/batches/{batch_id}/reverse",
        json={"reason": "Clean up test batch"},
        headers=admin_headers,
    )
    assert rev_res.status_code == 200
    assert rev_res.json()["status"] == "reversed"

    assert (
        client.delete(
            f"/api/items/{mod['id']}?force=true", headers=admin_headers
        ).status_code
        == 204
    )
    assert client.get(f"/api/items/{mod['id']}", headers=admin_headers).status_code == 404

    assert (
        client.delete(
            f"/api/items/{comp['id']}?force=true", headers=admin_headers
        ).status_code
        == 204
    )
    assert client.get(f"/api/items/{comp['id']}", headers=admin_headers).status_code == 404

    reconcile_2 = client.get("/api/inventory/reconcile", headers=admin_headers).json()
    assert reconcile_2["is_reconciled"] is True
    assert reconcile_2["discrepancies"] == []

