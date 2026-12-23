"""Custom module manufacturing, concurrency locking, idempotency, and BOM snapshot tests."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.domain.enums import ItemType, UserRole
from app.schemas.manufacturing import AssemblyExecuteRequest
from app.services.manufacturing_service import execute_assembly
from tests.conftest import login_client, make_user


def _setup_custom_module_scenario(
    client: TestClient, headers: dict[str, str]
) -> tuple[str, str, str, str]:
    esp32 = client.post(
        "/api/items",
        json={"sku": "COMP-ESP32", "name": "ESP32", "item_type": "component"},
        headers=headers,
    ).json()["id"]
    lora = client.post(
        "/api/items",
        json={"sku": "COMP-LORA", "name": "LoRa", "item_type": "component"},
        headers=headers,
    ).json()["id"]
    pcb = client.post(
        "/api/items",
        json={"sku": "COMP-PCB", "name": "LoRa PCB", "item_type": "component"},
        headers=headers,
    ).json()["id"]
    cmod = client.post(
        "/api/items",
        json={
            "sku": "CM-LORA-V1",
            "name": "Qistarah LoRa Module V1",
            "item_type": "custom_module",
            "is_serialized": True,
        },
        headers=headers,
    ).json()["id"]

    bom_resp = client.post(
        "/api/boms",
        json={
            "output_item_id": cmod,
            "lines": [
                {"child_item_id": esp32, "quantity_per_unit": "1"},
                {"child_item_id": lora, "quantity_per_unit": "1"},
                {"child_item_id": pcb, "quantity_per_unit": "1"},
            ],
        },
        headers=headers,
    )
    assert bom_resp.status_code == 201
    return esp32, lora, pcb, cmod


def test_manufacturing_preview_execute_idempotency_and_bom_snapshot(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="mgr_mfg", role=UserRole.INVENTORY_MANAGER)
    headers = login_client(client, "mgr_mfg")

    esp32, lora, pcb, cmod = _setup_custom_module_scenario(client, headers)

    # Receive 10 ESP32, 5 LoRa, 2 PCB (PCB will block building 3!)
    for item_id, qty in [(esp32, "10"), (lora, "5"), (pcb, "2")]:
        assert (
            client.post(
                "/api/inventory/receive",
                json={"item_id": item_id, "quantity": qty},
                headers=headers,
            ).status_code
            == 201
        )

    # Preview building 3 -> shows shortage on PCB and blocks execution
    prev_bad = client.post(
        "/api/manufacturing/preview",
        json={"output_item_id": cmod, "quantity": 3},
        headers=headers,
    )
    assert prev_bad.status_code == 200
    assert prev_bad.json()["can_execute"] is False
    assert len(prev_bad.json()["errors"]) == 1

    exec_bad = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": cmod, "quantity": 3},
        headers={**headers, "Idempotency-Key": "mfg-short-1"},
    )
    assert exec_bad.status_code == 409

    # Verify failed operation left ALL balances unchanged
    assert Decimal(client.get(f"/api/items/{esp32}").json()["total_available"]) == Decimal("10")
    assert Decimal(client.get(f"/api/items/{lora}").json()["total_available"]) == Decimal("5")
    assert Decimal(client.get(f"/api/items/{pcb}").json()["total_available"]) == Decimal("2")
    assert Decimal(client.get(f"/api/items/{cmod}").json()["total_available"]) == Decimal("0")

    # Receive 3 more PCBs (total 5) -> build 3 custom modules
    assert (
        client.post(
            "/api/inventory/receive",
            json={"item_id": pcb, "quantity": "3"},
            headers=headers,
        ).status_code
        == 201
    )

    prev_ok = client.post(
        "/api/manufacturing/preview",
        json={"output_item_id": cmod, "quantity": 3},
        headers=headers,
    )
    assert prev_ok.status_code == 200
    assert prev_ok.json()["can_execute"] is True

    exec_ok = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": cmod, "quantity": 3, "notes": "Batch 1"},
        headers={**headers, "Idempotency-Key": "mfg-batch-1"},
    )
    assert exec_ok.status_code == 201
    batch = exec_ok.json()
    assert len(batch["output_serials"]) == 3
    serial_nums = [s["serial_number"] for s in batch["output_serials"]]
    assert serial_nums == ["QST-CM-000001", "QST-CM-000002", "QST-CM-000003"]

    # Duplicate request with same Idempotency-Key returns same batch without double manufacture
    exec_dup = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": cmod, "quantity": 3, "notes": "Batch 1"},
        headers={**headers, "Idempotency-Key": "mfg-batch-1"},
    )
    assert exec_dup.status_code == 201
    assert exec_dup.json()["id"] == batch["id"]

    # Reusing key with different payload fails with 409
    exec_conflict = client.post(
        "/api/manufacturing/execute",
        json={"output_item_id": cmod, "quantity": 1, "notes": "Different"},
        headers={**headers, "Idempotency-Key": "mfg-batch-1"},
    )
    assert exec_conflict.status_code == 409

    # Verify exact balances: ESP32=7, LoRa=2, PCB=2, CustomMod=3
    assert Decimal(client.get(f"/api/items/{esp32}").json()["total_available"]) == Decimal("7")
    assert Decimal(client.get(f"/api/items/{lora}").json()["total_available"]) == Decimal("2")
    assert Decimal(client.get(f"/api/items/{pcb}").json()["total_available"]) == Decimal("2")
    assert Decimal(client.get(f"/api/items/{cmod}").json()["total_available"]) == Decimal("3")

    # Change BOM v2 to consume 2 ESP32 per module -> historical batch & embedded count remain 3!
    assert (
        client.post(
            "/api/boms",
            json={
                "output_item_id": cmod,
                "lines": [
                    {"child_item_id": esp32, "quantity_per_unit": "2"},
                    {"child_item_id": lora, "quantity_per_unit": "1"},
                    {"child_item_id": pcb, "quantity_per_unit": "1"},
                ],
            },
            headers=headers,
        ).status_code
        == 201
    )

    batch_after = client.get(f"/api/manufacturing/batches/{batch['id']}").json()
    esp_cons = next(c for c in batch_after["consumptions"] if c["consumed_item_id"] == esp32)
    assert Decimal(esp_cons["quantity_consumed"]) == Decimal("3")

    accounting = client.get("/api/boms/accounting/components").json()
    esp_acc = next(r for r in accounting if r["item_id"] == esp32)
    assert Decimal(esp_acc["loose_available"]) == Decimal("7")
    assert Decimal(esp_acc["embedded_in_custom_modules"]) == Decimal("3")
    assert Decimal(esp_acc["total_accounted"]) == Decimal("10")

    # Serial traceability lookup shows consumed components
    sn_detail = client.get("/api/serials/QST-CM-000001").json()
    assert sn_detail["batch_code"] == batch["batch_code"]
    assert {c["sku"] for c in sn_detail["child_tree"]} == {"COMP-ESP32", "COMP-LORA", "COMP-PCB"}

    # Reconciliation passes
    assert client.get("/api/inventory/reconcile").json()["is_reconciled"] is True


def test_concurrent_manufacturing_prevents_overselling(
    client: TestClient, db_session: Session, test_engine
) -> None:  # type: ignore[no-untyped-def]
    user = make_user(db_session, username="conc_op", role=UserRole.OPERATOR)
    admin = make_user(db_session, username="conc_mgr", role=UserRole.INVENTORY_MANAGER)
    headers = login_client(client, admin.username)

    esp32, lora, pcb, cmod = _setup_custom_module_scenario(client, headers)

    # Stock enough for ONLY 1 build of quantity=3 (3 of each component)
    for item_id in (esp32, lora, pcb):
        assert (
            client.post(
                "/api/inventory/receive",
                json={"item_id": item_id, "quantity": "3"},
                headers=headers,
            ).status_code
            == 201
        )

    import uuid

    cmod_uuid = uuid.UUID(cmod)
    SessionFactory = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

    def run_build(idx: int) -> str:
        with SessionFactory() as session:
            try:
                batch = execute_assembly(
                    session,
                    AssemblyExecuteRequest(output_item_id=cmod_uuid, quantity=3),
                    expected_item_type=ItemType.CUSTOM_MODULE,
                    actor_id=user.id,
                    idempotency_key=f"concurrent-{idx}",
                )
                return f"OK:{batch.batch_code}"
            except Exception as exc:
                session.rollback()
                return f"ERR:{exc.__class__.__name__}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run_build, [1, 2]))

    ok_count = sum(1 for o in outcomes if o.startswith("OK:"))
    err_count = sum(1 for o in outcomes if o.startswith("ERR:"))
    assert ok_count == 1, outcomes
    assert err_count == 1, outcomes

    assert Decimal(client.get(f"/api/items/{esp32}").json()["total_available"]) == Decimal("0")
    assert Decimal(client.get(f"/api/items/{cmod}").json()["total_available"]) == Decimal("3")
    assert client.get("/api/inventory/reconcile").json()["is_reconciled"] is True
