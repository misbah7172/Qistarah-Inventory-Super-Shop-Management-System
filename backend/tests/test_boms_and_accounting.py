"""BOM versioning, cycle detection, factory composition, and loose-vs-embedded accounting tests."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def _create_item(
    client: TestClient,
    headers: dict[str, str],
    *,
    sku: str,
    name: str,
    item_type: str,
) -> str:
    resp = client.post(
        "/api/items",
        json={
            "sku": sku,
            "name": name,
            "item_type": item_type,
            "unit_of_measure": "pcs",
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


def test_bom_cycle_detection_and_versioning(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="mgr_bom", role=UserRole.INVENTORY_MANAGER)
    headers = login_client(client, "mgr_bom")

    comp = _create_item(client, headers, sku="COMP-R1", name="Resistor 10K", item_type="component")
    mod_a = _create_item(
        client, headers, sku="CM-A", name="Custom Module A", item_type="custom_module"
    )
    mod_b = _create_item(
        client, headers, sku="CM-B", name="Custom Module B", item_type="custom_module"
    )
    dev = _create_item(client, headers, sku="FD-1", name="Device 1", item_type="finished_device")

    # Direct self-reference rejected
    self_resp = client.post(
        "/api/boms",
        json={
            "output_item_id": mod_a,
            "lines": [{"child_item_id": mod_a, "quantity_per_unit": "1"}],
        },
        headers=headers,
    )
    assert self_resp.status_code == 422

    # Valid chain: mod_b uses comp; mod_a uses mod_b; dev uses mod_a
    r_b = client.post(
        "/api/boms",
        json={
            "output_item_id": mod_b,
            "lines": [{"child_item_id": comp, "quantity_per_unit": "2"}],
        },
        headers=headers,
    )
    assert r_b.status_code == 201
    r_a = client.post(
        "/api/boms",
        json={
            "output_item_id": mod_a,
            "lines": [{"child_item_id": mod_b, "quantity_per_unit": "1"}],
        },
        headers=headers,
    )
    assert r_a.status_code == 201
    r_d = client.post(
        "/api/boms",
        json={
            "output_item_id": dev,
            "lines": [{"child_item_id": mod_a, "quantity_per_unit": "1"}],
        },
        headers=headers,
    )
    assert r_d.status_code == 201

    # Indirect cycle: mod_b trying to require dev (mod_b -> dev -> mod_a -> mod_b) must fail
    cycle_resp = client.post(
        "/api/boms",
        json={
            "output_item_id": mod_b,
            "lines": [{"child_item_id": dev, "quantity_per_unit": "1"}],
        },
        headers=headers,
    )
    assert cycle_resp.status_code == 422

    # Custom module cannot contain a finished device even without cycle
    mod_c = _create_item(
        client, headers, sku="CM-C", name="Custom Module C", item_type="custom_module"
    )
    bad_child = client.post(
        "/api/boms",
        json={
            "output_item_id": mod_c,
            "lines": [{"child_item_id": dev, "quantity_per_unit": "1"}],
        },
        headers=headers,
    )
    assert bad_child.status_code == 422

    # Creating v2 of mod_b deactivates v1
    r_b_v2 = client.post(
        "/api/boms",
        json={
            "output_item_id": mod_b,
            "lines": [{"child_item_id": comp, "quantity_per_unit": "3"}],
            "notes": "Updated to 3 resistors",
        },
        headers=headers,
    )
    assert r_b_v2.status_code == 201
    assert r_b_v2.json()["version"] == 2
    assert r_b_v2.json()["is_active"] is True

    v1_detail = client.get(f"/api/boms/{r_b.json()['id']}").json()
    assert v1_detail["is_active"] is False

    # Nested BOM tree for dev reflects mod_a -> mod_b (v2: 3) -> comp
    tree = client.get(f"/api/boms/{r_d.json()['id']}/tree").json()
    assert tree["sku"] == "FD-1"
    assert tree["children"][0]["sku"] == "CM-A"
    assert tree["children"][0]["children"][0]["sku"] == "CM-B"
    leaf_qty = tree["children"][0]["children"][0]["children"][0]["cumulative_quantity"]
    assert Decimal(leaf_qty) == Decimal("3")


def test_core_prompt_loose_vs_embedded_example(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="mgr_acc", role=UserRole.INVENTORY_MANAGER)
    headers = login_client(client, "mgr_acc")

    esp32 = _create_item(client, headers, sku="COMP-ESP32", name="ESP32", item_type="component")
    lora = _create_item(client, headers, sku="COMP-LORA", name="LoRa", item_type="component")
    factory_mod = _create_item(
        client, headers, sku="FM-BOARD", name="Factory LoRa Board", item_type="factory_module"
    )
    custom_mod = _create_item(
        client, headers, sku="CM-LORA-V1", name="Qistarah LoRa Module V1", item_type="custom_module"
    )

    # Factory module informational composition: 1 ESP32
    fc_resp = client.put(
        f"/api/boms/factory-composition/{factory_mod}",
        json={"lines": [{"component_item_id": esp32, "quantity_per_module": "1"}]},
        headers=headers,
    )
    assert fc_resp.status_code == 200

    # Custom module BOM: 1 ESP32 + 1 LoRa
    bom_resp = client.post(
        "/api/boms",
        json={
            "output_item_id": custom_mod,
            "lines": [
                {"child_item_id": esp32, "quantity_per_unit": "1"},
                {"child_item_id": lora, "quantity_per_unit": "1"},
            ],
        },
        headers=headers,
    )
    assert bom_resp.status_code == 201

    # Post-manufacturing scenario balances:
    # 7 loose ESP32, 2 loose LoRa, 5 factory modules (informational only!), 3 custom modules
    for item_id, qty in [(esp32, "7"), (lora, "2"), (factory_mod, "5"), (custom_mod, "3")]:
        rec = client.post(
            "/api/inventory/receive",
            json={"item_id": item_id, "quantity": qty, "movement_type": "opening_balance"},
            headers=headers,
        )
        assert rec.status_code == 201

    # Confirm factory module receipt did NOT deduct loose ESP32 (still 7)
    esp_detail = client.get(f"/api/items/{esp32}").json()
    assert Decimal(esp_detail["total_available"]) == Decimal("7")

    accounting = client.get("/api/boms/accounting/components").json()
    by_sku = {row["sku"]: row for row in accounting}

    esp_acc = by_sku["COMP-ESP32"]
    assert Decimal(esp_acc["loose_available"]) == Decimal("7")
    assert Decimal(esp_acc["embedded_in_custom_modules"]) == Decimal("3")
    assert Decimal(esp_acc["informational_in_factory_modules"]) == Decimal("5")
    assert Decimal(esp_acc["total_accounted"]) == Decimal("15")

    lora_acc = by_sku["COMP-LORA"]
    assert Decimal(lora_acc["loose_available"]) == Decimal("2")
    assert Decimal(lora_acc["embedded_in_custom_modules"]) == Decimal("3")
    assert Decimal(lora_acc["informational_in_factory_modules"]) == Decimal("0")
    assert Decimal(lora_acc["total_accounted"]) == Decimal("5")


def test_create_module_and_machine_with_atomic_bom(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="bom_atomic_mgr", role=UserRole.INVENTORY_MANAGER)
    headers = login_client(client, "bom_atomic_mgr")

    comp_a = client.post(
        "/api/items",
        json={
            "sku": "ATOM-CMP-A",
            "name": "Atomic Part A",
            "item_type": "component",
            "unit_cost": "5.00",
        },
        headers=headers,
    ).json()["id"]
    comp_b = client.post(
        "/api/items",
        json={
            "sku": "ATOM-CMP-B",
            "name": "Atomic Part B",
            "item_type": "component",
            "unit_cost": "3.00",
        },
        headers=headers,
    ).json()["id"]

    # Standalone component cannot define bom_lines (422) and leaves no orphan item
    bad_comp = client.post(
        "/api/items",
        json={
            "sku": "ATOM-BAD-CMP",
            "name": "Bad Component",
            "item_type": "component",
            "bom_lines": [{"child_item_id": comp_a, "quantity_per_unit": "1"}],
        },
        headers=headers,
    )
    assert bad_comp.status_code == 422
    assert client.get("/api/items?search=ATOM-BAD-CMP").json()["total"] == 0

    # Factory module with informational composition created atomically
    fm_res = client.post(
        "/api/items",
        json={
            "sku": "ATOM-FM-1",
            "name": "Atomic Factory Mod",
            "item_type": "factory_module",
            "unit_cost": "10.00",
            "bom_lines": [{"child_item_id": comp_a, "quantity_per_unit": "2"}],
        },
        headers=headers,
    )
    assert fm_res.status_code == 201
    fm_id = fm_res.json()["id"]
    fc_lines = client.get(f"/api/boms/factory-composition/{fm_id}").json()
    assert len(fc_lines) == 1
    assert Decimal(fc_lines[0]["quantity_per_module"]) == Decimal("2")

    # Custom module created with BOM v1 atomically (2*5 + 1*3 = 13)
    cm_res = client.post(
        "/api/items",
        json={
            "sku": "ATOM-CM-1",
            "name": "Atomic Custom Mod",
            "item_type": "custom_module",
            "bom_notes": "Created with BOM",
            "bom_lines": [
                {"child_item_id": comp_a, "quantity_per_unit": "2"},
                {"child_item_id": comp_b, "quantity_per_unit": "1"},
            ],
        },
        headers=headers,
    )
    assert cm_res.status_code == 201
    cm_id = cm_res.json()["id"]
    cm_boms = client.get(f"/api/boms?output_item_id={cm_id}").json()
    assert len(cm_boms) == 1
    assert cm_boms[0]["is_active"] is True
    assert Decimal(cm_boms[0]["estimated_unit_cost"]) == Decimal("13.0000")

    # Finished machine created atomically with factory module + custom module + part
    mch_res = client.post(
        "/api/items",
        json={
            "sku": "ATOM-MCH-1",
            "name": "Atomic Finished Machine",
            "item_type": "finished_device",
            "bom_lines": [
                {"child_item_id": fm_id, "quantity_per_unit": "1"},
                {"child_item_id": cm_id, "quantity_per_unit": "1"},
                {"child_item_id": comp_b, "quantity_per_unit": "2"},
            ],
        },
        headers=headers,
    )
    assert mch_res.status_code == 201
    mch_id = mch_res.json()["id"]
    mch_boms = client.get(f"/api/boms?output_item_id={mch_id}").json()
    assert len(mch_boms) == 1
    assert len(mch_boms[0]["lines"]) == 3

