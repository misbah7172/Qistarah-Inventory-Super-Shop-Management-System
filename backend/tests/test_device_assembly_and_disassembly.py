"""Finished device assembly, nested genealogy, disassembly, and batch reversal tests."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def _make_item(
    client: TestClient,
    headers: dict[str, str],
    sku: str,
    name: str,
    item_type: str,
    is_serialized: bool = False,
) -> str:
    r = client.post(
        "/api/items",
        json={
            "sku": sku,
            "name": name,
            "item_type": item_type,
            "unit_of_measure": "pcs",
            "is_serialized": is_serialized,
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_finished_device_assembly_genealogy_and_disassembly(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin_p5", role=UserRole.ADMIN)
    headers = login_client(client, "admin_p5")

    esp32 = _make_item(client, headers, "COMP-ESP32", "ESP32", "component")
    lora = _make_item(client, headers, "COMP-LORA", "LoRa", "component")
    battery = _make_item(client, headers, "COMP-BAT", "LiPo Battery", "component")
    fmod = _make_item(client, headers, "FM-GPS", "Factory GPS Module", "factory_module")
    cmod = _make_item(client, headers, "CM-LORA", "Custom LoRa Module", "custom_module", True)
    device = _make_item(
        client, headers, "FD-TRACKER", "Qistarah Tracker V1", "finished_device", True
    )

    # Informational composition on factory GPS module (1 ESP32 inside)
    assert (
        client.put(
            f"/api/boms/factory-composition/{fmod}",
            json={"lines": [{"component_item_id": esp32, "quantity_per_module": "1"}]},
            headers=headers,
        ).status_code
        == 200
    )

    # Custom module BOM: 1 ESP32 + 1 LoRa
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": cmod,
                "lines": [
                    {"child_item_id": esp32, "quantity_per_unit": "1"},
                    {"child_item_id": lora, "quantity_per_unit": "1"},
                ],
            },
            headers=headers,
        ).status_code
        == 201
    )

    # Finished device BOM: 1 Battery + 1 Factory GPS + 1 Custom LoRa Module
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": device,
                "lines": [
                    {"child_item_id": battery, "quantity_per_unit": "1"},
                    {"child_item_id": fmod, "quantity_per_unit": "1"},
                    {"child_item_id": cmod, "quantity_per_unit": "1"},
                ],
            },
            headers=headers,
        ).status_code
        == 201
    )

    # Receive initial stock: 5 ESP32, 5 LoRa, 4 Battery, 3 Factory GPS
    for iid, qty in [(esp32, "5"), (lora, "5"), (battery, "4"), (fmod, "3")]:
        assert (
            client.post(
                "/api/inventory/receive",
                json={"item_id": iid, "quantity": qty},
                headers=headers,
            ).status_code
            == 201
        )

    # Manufacture 2 custom modules -> QST-CM-000001, QST-CM-000002
    mfg_batch = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": cmod, "quantity": 2},
        headers={**headers, "Idempotency-Key": "p5-cm-1"},
    )
    assert mfg_batch.status_code == 201
    cm_batch_id = mfg_batch.json()["id"]

    # Assemble 1 finished device picking QST-CM-000002 explicitly
    dev_batch = client.post(
        "/api/assemblies/execute",
        json={
            "output_item_id": device,
            "quantity": 1,
            "consumed_serials": {cmod: ["QST-CM-000002"]},
        },
        headers={**headers, "Idempotency-Key": "p5-fd-1"},
    )
    assert dev_batch.status_code == 201
    assert dev_batch.json()["output_serials"][0]["serial_number"] == "QST-FD-000001"

    # Cannot reverse cm_batch because QST-CM-000002 is now consumed in QST-FD-000001!
    rev_blocked = client.post(
        f"/api/manufacturing/batches/{cm_batch_id}/reverse",
        json={"reason": "Should fail while consumed"},
        headers=headers,
    )
    assert rev_blocked.status_code == 409

    # Check multi-level genealogy on QST-FD-000001
    fd_sn = client.get("/api/serials/QST-FD-000001").json()
    cm_child = next(c for c in fd_sn["child_tree"] if c["serial_number"] == "QST-CM-000002")
    assert {gc["sku"] for gc in cm_child["children"]} == {"COMP-ESP32", "COMP-LORA"}

    # Check bidirectional link on QST-CM-000002
    cm_sn = client.get("/api/serials/QST-CM-000002").json()
    assert cm_sn["status"] == "consumed_in_assembly"
    assert cm_sn["parent_serials"] == ["QST-FD-000001"]

    # Check embedded accounting (no double counting!):
    # Loose ESP32 = 3; 1 in standalone QST-CM-000001; 1 in QST-FD-000001; 2 in Factory GPS
    accounting = client.get("/api/boms/accounting/components").json()
    esp_acc = next(r for r in accounting if r["item_id"] == esp32)
    assert Decimal(esp_acc["loose_available"]) == Decimal("3")
    assert Decimal(esp_acc["embedded_in_custom_modules"]) == Decimal("1")
    assert Decimal(esp_acc["embedded_in_finished_devices"]) == Decimal("1")
    assert Decimal(esp_acc["informational_in_factory_modules"]) == Decimal("2")
    assert Decimal(esp_acc["total_accounted"]) == Decimal("7")

    # Disassemble 1 Factory GPS module: recover 1 ESP32 as damaged (not available loose!)
    dis_fm = client.post(
        "/api/disassembly",
        json={
            "source_item_id": fmod,
            "quantity": "1",
            "reason": "Inspecting faulty GPS board",
            "recoveries": [
                {
                    "recovered_item_id": esp32,
                    "quantity": "1",
                    "condition": "damaged",
                    "notes": "Lifted pad",
                }
            ],
        },
        headers=headers,
    )
    assert dis_fm.status_code == 201
    esp_after_damaged = client.get(f"/api/items/{esp32}").json()
    assert Decimal(esp_after_damaged["total_available"]) == Decimal("3")
    assert Decimal(esp_after_damaged["total_quarantined"]) == Decimal("1")

    # Disassemble QST-FD-000001: recover battery & QST-CM-000002 as usable intact serial
    dis_fd = client.post(
        "/api/disassembly",
        json={
            "source_item_id": device,
            "source_serial_number": "QST-FD-000001",
            "quantity": "1",
            "reason": "Reclaiming module for rework",
            "recoveries": [
                {"recovered_item_id": battery, "quantity": "1", "condition": "usable"},
                {
                    "recovered_item_id": cmod,
                    "recovered_serial_number": "QST-CM-000002",
                    "quantity": "1",
                    "condition": "usable",
                },
            ],
        },
        headers=headers,
    )
    assert dis_fd.status_code == 201
    assert Decimal(client.get(f"/api/items/{device}").json()["total_available"]) == Decimal("0")
    assert Decimal(client.get(f"/api/items/{cmod}").json()["total_available"]) == Decimal("2")
    assert client.get("/api/serials/QST-CM-000002").json()["status"] == "in_stock"
    assert client.get("/api/serials/QST-FD-000001").json()["status"] == "disassembled"

    # Mark QST-CM-000001 defective -> available custom modules drops from 2 to 1
    defect_resp = client.post(
        "/api/serials/QST-CM-000001/defect",
        json={"status": "damaged", "reason": "Failed RF power test"},
        headers=headers,
    )
    assert defect_resp.status_code == 200
    assert Decimal(client.get(f"/api/items/{cmod}").json()["total_available"]) == Decimal("1")

    # Reconciliation holds cleanly
    assert client.get("/api/inventory/reconcile").json()["is_reconciled"] is True


def test_full_machine_batch_with_multiple_modules_and_components(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin_machine", role=UserRole.ADMIN)
    headers = login_client(client, "admin_machine")

    reg = _make_item(client, headers, "M-REG", "Voltage Regulator", "component")
    cap = _make_item(client, headers, "M-CAP", "Capacitor", "component")
    mcu = _make_item(client, headers, "M-MCU", "Main MCU", "component")
    res = _make_item(client, headers, "M-RES", "Precision Resistor", "component")
    screw = _make_item(client, headers, "M-SCREW", "Chassis Screw", "component")

    f_cell = _make_item(client, headers, "M-FM-CELL", "Factory Cellular Board", "factory_module")
    cm_pwr = _make_item(client, headers, "M-CM-PWR", "Power Module", "custom_module", True)
    cm_ctrl = _make_item(client, headers, "M-CM-CTRL", "Controller Module", "custom_module", True)
    cm_aux = _make_item(client, headers, "M-CM-AUX", "Aux Sensor Module", "custom_module", False)
    machine = _make_item(
        client, headers, "M-FD-FULL", "Full Industrial Machine", "finished_device", True
    )

    # Reject fractional quantity for serialized child in BOM
    bad_bom = client.post(
        "/api/boms",
        json={
            "output_item_id": machine,
            "lines": [{"child_item_id": cm_pwr, "quantity_per_unit": "0.5"}],
        },
        headers=headers,
    )
    assert bad_bom.status_code == 422

    # Module BOMs (each with multiple components)
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": cm_pwr,
                "lines": [
                    {"child_item_id": reg, "quantity_per_unit": "2"},
                    {"child_item_id": cap, "quantity_per_unit": "3"},
                ],
            },
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": cm_ctrl,
                "lines": [
                    {"child_item_id": mcu, "quantity_per_unit": "1"},
                    {"child_item_id": res, "quantity_per_unit": "2"},
                ],
            },
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": cm_aux,
                "lines": [
                    {"child_item_id": res, "quantity_per_unit": "3"},
                    {"child_item_id": cap, "quantity_per_unit": "1"},
                ],
            },
            headers=headers,
        ).status_code
        == 201
    )

    # Full machine BOM: 2x CM-PWR + 1x CM-CTRL + 1x CM-AUX + 1x FM-CELL + 4x SCREW + 1x MCU
    machine_bom = client.post(
        "/api/boms",
        json={
            "output_item_id": machine,
            "lines": [
                {"child_item_id": cm_pwr, "quantity_per_unit": "2"},
                {"child_item_id": cm_ctrl, "quantity_per_unit": "1"},
                {"child_item_id": cm_aux, "quantity_per_unit": "1"},
                {"child_item_id": f_cell, "quantity_per_unit": "1"},
                {"child_item_id": screw, "quantity_per_unit": "4"},
                {"child_item_id": mcu, "quantity_per_unit": "1"},
            ],
        },
        headers=headers,
    )
    assert machine_bom.status_code == 201

    # Receive components & factory modules
    for iid, qty in [
        (reg, "10"),
        (cap, "20"),
        (mcu, "5"),
        (res, "15"),
        (screw, "12"),
        (f_cell, "3"),
    ]:
        assert (
            client.post(
                "/api/inventory/receive",
                json={"item_id": iid, "quantity": qty},
                headers=headers,
            ).status_code
            == 201
        )

    # Manufacture 4 Power Modules, 2 Controller Modules, 2 non-serialized Aux Modules
    assert (
        client.post(
            "/api/manufacturing/execute",
            json={"output_item_id": cm_pwr, "quantity": 4},
            headers={**headers, "Idempotency-Key": "m-pwr-1"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/manufacturing/execute",
            json={"output_item_id": cm_ctrl, "quantity": 2},
            headers={**headers, "Idempotency-Key": "m-ctrl-1"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/manufacturing/execute",
            json={"output_item_id": cm_aux, "quantity": 2},
            headers={**headers, "Idempotency-Key": "m-aux-1"},
        ).status_code
        == 201
    )

    # Build 2 full machines in one batch (auto-picks 4 PWR + 2 CTRL across 2 machines)
    prev = client.post(
        "/api/assemblies/preview",
        json={"output_item_id": machine, "quantity": 2},
        headers=headers,
    )
    assert prev.status_code == 200
    assert prev.json()["can_execute"] is True

    asm = client.post(
        "/api/assemblies/execute",
        json={"output_item_id": machine, "quantity": 2},
        headers={**headers, "Idempotency-Key": "m-fd-1"},
    )
    assert asm.status_code == 201, asm.text
    out_serials = [s["serial_number"] for s in asm.json()["output_serials"]]
    assert len(out_serials) == 2

    # Every machine serial owns 2 Power + 1 Controller + 1 Aux + Factory + Direct Components
    for sn in out_serials:
        detail = client.get(f"/api/serials/{sn}").json()
        children = detail["child_tree"]
        pwr_nodes = [c for c in children if c["sku"] == "M-CM-PWR"]
        ctrl_nodes = [c for c in children if c["sku"] == "M-CM-CTRL"]
        aux_nodes = [c for c in children if c["sku"] == "M-CM-AUX"]
        assert len(pwr_nodes) == 2
        assert len(ctrl_nodes) == 1
        assert len(aux_nodes) == 1
        assert {gc["sku"] for gc in pwr_nodes[0]["children"]} == {"M-REG", "M-CAP"}
        assert {gc["sku"] for gc in ctrl_nodes[0]["children"]} == {"M-MCU", "M-RES"}
        assert {gc["sku"] for gc in aux_nodes[0]["children"]} == {"M-RES", "M-CAP"}
        assert {c["sku"] for c in children if not c["serial_number"]} == {
            "M-CM-AUX",
            "M-FM-CELL",
            "M-SCREW",
            "M-MCU",
        }

    # Ensure each machine got distinct serialized Power & Controller module units
    d0_children = {
        c["serial_number"]
        for c in client.get(f"/api/serials/{out_serials[0]}").json()["child_tree"]
        if c["serial_number"]
    }
    d1_children = {
        c["serial_number"]
        for c in client.get(f"/api/serials/{out_serials[1]}").json()["child_tree"]
        if c["serial_number"]
    }
    assert len(d0_children) == 3
    assert len(d1_children) == 3
    assert d0_children.isdisjoint(d1_children)

    # Embedded accounting: 2 machines consumed 4 MCUs total (2 in CM-CTRL + 2 direct)
    accounting = client.get("/api/boms/accounting/components").json()
    mcu_acc = next(r for r in accounting if r["item_id"] == mcu)
    assert Decimal(mcu_acc["loose_available"]) == Decimal("1")
    assert Decimal(mcu_acc["embedded_in_finished_devices"]) == Decimal("4")
    assert Decimal(mcu_acc["total_accounted"]) == Decimal("5")

    assert client.get("/api/inventory/reconcile").json()["is_reconciled"] is True
