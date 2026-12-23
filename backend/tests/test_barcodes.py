"""Barcode generation, resolution, duplicate protection, and label reprint tests."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_barcode_resolution_duplicates_unknown_and_reprint(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="mgr_bc", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="op_bc", role=UserRole.OPERATOR)
    headers = login_client(client, "mgr_bc")

    comp_id = client.post(
        "/api/items",
        json={"sku": "COMP-CAP-10UF", "name": "10uF Capacitor", "item_type": "component"},
        headers=headers,
    ).json()["id"]

    # Register supplier barcode on component
    bc1 = client.post(
        "/api/barcodes",
        json={
            "barcode_value": "SUP-890123456",
            "symbology": "CODE128",
            "entity_type": "item",
            "item_id": comp_id,
        },
        headers=headers,
    )
    assert bc1.status_code == 201

    # Duplicate barcode value rejected across entire system
    dup = client.post(
        "/api/barcodes",
        json={
            "barcode_value": "SUP-890123456",
            "symbology": "CODE128",
            "entity_type": "item",
            "item_id": comp_id,
        },
        headers=headers,
    )
    assert dup.status_code == 409

    # Resolve item barcode
    res_item = client.get("/api/barcodes/resolve/SUP-890123456")
    assert res_item.status_code == 200
    assert res_item.json()["status"] == "matched"
    assert res_item.json()["entity_type"] == "item"
    assert res_item.json()["item"]["sku"] == "COMP-CAP-10UF"

    # Unknown barcode handled safely
    unknown = client.get("/api/barcodes/resolve/UNKNOWN-XYZ-999")
    assert unknown.status_code == 200
    assert unknown.json()["status"] == "unknown"
    assert unknown.json()["barcode_value"] == "UNKNOWN-XYZ-999"

    # Manufacture 1 custom module -> serial barcode auto-created & resolves to serial + genealogy
    cmod_id = client.post(
        "/api/items",
        json={"sku": "CM-TEST", "name": "Test Custom Module", "item_type": "custom_module"},
        headers=headers,
    ).json()["id"]
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": cmod_id,
                "lines": [{"child_item_id": comp_id, "quantity_per_unit": "2"}],
            },
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/inventory/receive",
            json={"item_id": comp_id, "quantity": "5"},
            headers=headers,
        ).status_code
        == 201
    )
    batch = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": cmod_id, "quantity": 1},
        headers={**headers, "Idempotency-Key": "bc-mfg-1"},
    ).json()
    serial_code = batch["output_serials"][0]["serial_number"]

    res_serial = client.get(f"/api/barcodes/resolve/{serial_code}")
    assert res_serial.status_code == 200
    assert res_serial.json()["status"] == "matched"
    assert res_serial.json()["entity_type"] == "serial_unit"
    assert res_serial.json()["serial"]["serial_number"] == serial_code
    assert res_serial.json()["serial"]["batch_code"] == batch["batch_code"]

    # Reprint logs audit event without creating a new serial
    serials_before = len(client.get("/api/serials").json())
    reprint = client.post(
        "/api/barcodes/reprint-log",
        json={"barcode_value": serial_code, "label_size": "50x30mm", "copies": 1},
        headers=headers,
    )
    assert reprint.status_code == 204
    assert len(client.get("/api/serials").json()) == serials_before

    # Operator cannot reprint if lacking labels:reprint permission
    client.post("/api/auth/logout", headers=headers)
    op_headers = login_client(client, "op_bc")
    assert (
        client.post(
            "/api/barcodes/reprint-log",
            json={"barcode_value": serial_code},
            headers=op_headers,
        ).status_code
        == 403
    )


def test_post_resolve_supports_urls_and_json_qr_payloads(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="qr_mgr", role=UserRole.INVENTORY_MANAGER)
    headers = login_client(client, "qr_mgr")

    # Unknown vendor URL containing slashes resolves cleanly via POST /barcodes/resolve
    url_code = "https://vendor.example.com/parts/ESP32-S3/N8R2"
    r_unknown = client.post("/api/barcodes/resolve", json={"code": url_code}, headers=headers)
    assert r_unknown.status_code == 200
    assert r_unknown.json()["status"] == "unknown"
    assert r_unknown.json()["barcode_value"] == url_code

    # Create item & link QR code
    item_id = client.post(
        "/api/items",
        json={
            "sku": "COMP-ESP32-S3",
            "name": "ESP32-S3-N8R2",
            "item_type": "component",
            "brand": "Espressif",
            "part_number": "ESP32-S3-WROOM-1",
        },
        headers=headers,
    ).json()["id"]

    # Generate item barcode includes full item details in qr_payload
    gen_resp = client.post(f"/api/barcodes/items/{item_id}/generate", headers=headers)
    assert gen_resp.status_code == 201
    qr_payload = gen_resp.json()["qr_payload"]
    assert qr_payload is not None
    assert "COMP-ESP32-S3" in qr_payload
    assert "Espressif" in qr_payload

    # Scanning generated qr_payload resolves back to the item immediately
    res_qr_payload = client.post(
        "/api/barcodes/resolve", json={"code": qr_payload}, headers=headers
    )
    assert res_qr_payload.status_code == 200
    assert res_qr_payload.json()["status"] == "matched"
    assert res_qr_payload.json()["item"]["brand"] == "Espressif"

    bc_resp = client.post(
        "/api/barcodes",
        json={
            "barcode_value": url_code,
            "symbology": "QR",
            "entity_type": "item",
            "item_id": item_id,
        },
        headers=headers,
    )
    assert bc_resp.status_code == 201

    r_matched_url = client.post(
        "/api/barcodes/resolve", json={"code": url_code}, headers=headers
    )
    assert r_matched_url.status_code == 200
    assert r_matched_url.json()["status"] == "matched"
    assert r_matched_url.json()["item"]["sku"] == "COMP-ESP32-S3"

    # JSON QR payload referencing existing SKU resolves directly
    r_json = client.post(
        "/api/barcodes/resolve",
        json={"code": '{"sku":"COMP-ESP32-S3","name":"ESP32-S3"}'},
        headers=headers,
    )
    assert r_json.status_code == 200
    assert r_json.json()["status"] == "matched"
    assert r_json.json()["item"]["id"] == item_id

    # Keyboard-wedge US-International dead-key mangled QR text (dropped quotes + 'ünit') resolves
    mangled = (
        "{barcode:"
        + gen_resp.json()["barcode_value"]
        + ",sku:COMP-ESP32-S3,name:ESP32-S3-N8R2,type:component,"
        + "ünit:pcs,brand:Espressif,part_number:ESP32-S3-WROOM-1}"
    )
    r_mangled = client.post("/api/barcodes/resolve", json={"code": mangled}, headers=headers)
    assert r_mangled.status_code == 200
    assert r_mangled.json()["status"] == "matched"
    assert r_mangled.json()["item"]["sku"] == "COMP-ESP32-S3"

    # Quote-free semicolon QR format resolves cleanly too
    r_kv = client.post(
        "/api/barcodes/resolve",
        json={"code": "sku=COMP-ESP32-S3;name=ESP32-S3-N8R2;unit=pcs"},
        headers=headers,
    )
    assert r_kv.status_code == 200
    assert r_kv.json()["status"] == "matched"
    assert r_kv.json()["item"]["id"] == item_id

    # Custom barcode IDs (including '=', query strings, and US-Intl accents) resolve directly
    custom_abc = client.post(
        "/api/barcodes",
        json={
            "barcode_value": "ABC001",
            "symbology": "QR",
            "entity_type": "item",
            "item_id": item_id,
        },
        headers=headers,
    )
    assert custom_abc.status_code == 201
    abc_payload = custom_abc.json()["qr_payload"]
    assert abc_payload.startswith("barcode=ABC001;")

    r_abc = client.post("/api/barcodes/resolve", json={"code": abc_payload}, headers=headers)
    assert r_abc.status_code == 200
    assert r_abc.json()["status"] == "matched"
    assert r_abc.json()["barcode_value"] == "ABC001"
    assert r_abc.json()["item"]["id"] == item_id

    r_abc_deadkey = client.post(
        "/api/barcodes/resolve",
        json={"code": '{barcode:ÄBC001",sku:UNMATCHED-SKU,ünit:pcs}'},
        headers=headers,
    )
    assert r_abc_deadkey.status_code == 200
    assert r_abc_deadkey.json()["status"] == "matched"
    assert r_abc_deadkey.json()["barcode_value"] == "ABC001"

    eq_code = "https://tag.qistarah.test?id=42&lot=A,1"
    custom_eq = client.post(
        "/api/barcodes",
        json={
            "barcode_value": eq_code,
            "symbology": "QR",
            "entity_type": "item",
            "item_id": item_id,
        },
        headers=headers,
    )
    assert custom_eq.status_code == 201
    eq_payload_no_sku = custom_eq.json()["qr_payload"].replace("sku=COMP-ESP32-S3", "sku=OTHER")
    r_eq = client.post("/api/barcodes/resolve", json={"code": eq_payload_no_sku}, headers=headers)
    assert r_eq.status_code == 200
    assert r_eq.json()["status"] == "matched"
    assert r_eq.json()["barcode_value"] == eq_code
    assert r_eq.json()["item"]["id"] == item_id


def test_arbitrary_string_item_codes_accepted_and_scannable(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="free_sku_admin", role=UserRole.ADMIN)
    headers = login_client(client, "free_sku_admin")

    # 1. Exact case reported by user: S/N:R22611030165 (and arbitrary printable strings)
    printer_resp = client.post(
        "/api/items",
        json={
            "sku": "S/N:R22611030165",
            "name": "Printer",
            "item_type": "component",
            "brand": "Cashino",
            "part_number": "EP-385C",
            "unit_of_measure": "pcs",
        },
        headers=headers,
    )
    assert printer_resp.status_code == 201, printer_resp.text
    printer = printer_resp.json()
    assert printer["sku"] == "S/N:R22611030165"

    # Arbitrary mixed-case SKU with spaces, #, parentheses, and slash
    fancy_resp = client.post(
        "/api/items",
        json={
            "sku": "Printer #1 / Rev-B (2026)",
            "name": "Custom Labeled Service",
            "item_type": "service",
            "unit_of_measure": "service",
        },
        headers=headers,
    )
    assert fancy_resp.status_code == 201, fancy_resp.text
    fancy = fancy_resp.json()
    assert fancy["sku"] == "Printer #1 / Rev-B (2026)"

    # Case-insensitive uniqueness still rejects colliding lowercase copy
    dup_resp = client.post(
        "/api/items",
        json={
            "sku": "s/n:r22611030165",
            "name": "Duplicate Printer",
            "item_type": "component",
        },
        headers=headers,
    )
    assert dup_resp.status_code == 409

    # Blank / control-character-only SKUs still return 422
    assert (
        client.post(
            "/api/items",
            json={"sku": "   ", "name": "Blank SKU", "item_type": "component"},
            headers=headers,
        ).status_code
        == 422
    )

    # Default barcode generation + POST/GET resolve + shipment scan handle slashes & colons
    gen = client.post(f"/api/barcodes/items/{printer['id']}/generate", headers=headers)
    assert gen.status_code == 201, gen.text
    qr_payload = gen.json()["qr_payload"]
    assert "sku=S/N:R22611030165" in qr_payload

    for candidate in ("S/N:R22611030165", qr_payload):
        res = client.post("/api/barcodes/resolve", json={"code": candidate}, headers=headers)
        assert res.status_code == 200
        assert res.json()["status"] == "matched"
        assert res.json()["item"]["id"] == printer["id"]

    res_fancy = client.post(
        "/api/barcodes/resolve",
        json={"code": "Printer #1 / Rev-B (2026)"},
        headers=headers,
    )
    assert res_fancy.status_code == 200
    assert res_fancy.json()["status"] == "matched"
    assert res_fancy.json()["item"]["id"] == fancy["id"]

    res_get = client.get("/api/barcodes/resolve/S/N:R22611030165", headers=headers)
    assert res_get.status_code == 200
    assert res_get.json()["status"] == "matched"
    assert res_get.json()["item"]["id"] == printer["id"]

    scan_ship_post = client.post(
        "/api/shipments/scan",
        json={"code": "Printer #1 / Rev-B (2026)"},
        headers=headers,
    )
    assert scan_ship_post.status_code == 200
    assert scan_ship_post.json()["eligible_for_shipment"] is True
    assert scan_ship_post.json()["item_id"] == fancy["id"]

    scan_ship_get = client.get(
        "/api/shipments/scan/Printer%20%231%20/%20Rev-B%20(2026)", headers=headers
    )
    assert scan_ship_get.status_code == 200
    assert scan_ship_get.json()["item_id"] == fancy["id"]


