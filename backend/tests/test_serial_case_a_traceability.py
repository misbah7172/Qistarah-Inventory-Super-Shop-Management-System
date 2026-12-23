"""End-to-end Case A serialized receiving, unattached-only assembly, and traceability tests."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_case_a_serialized_receiving_po_assembly_and_parent_traceability(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="case_a_admin", role=UserRole.ADMIN)
    headers = login_client(client, "case_a_admin")

    # 1. Create ONE serialized Printer component, ONE Factory Module, ONE Custom Module, ONE Machine
    printer = client.post(
        "/api/items",
        json={
            "sku": "EP-385C",
            "name": "Cashino Thermal Printer",
            "item_type": "component",
            "brand": "Cashino",
            "part_number": "EP-385C",
            "unit_of_measure": "pcs",
            "unit_cost": "100.00",
            "is_serialized": True,
        },
        headers=headers,
    ).json()

    fmod = client.post(
        "/api/items",
        json={
            "sku": "FM-PSU-24V",
            "name": "24V Factory Power Supply",
            "item_type": "factory_module",
            "unit_of_measure": "pcs",
            "unit_cost": "30.00",
            "is_serialized": True,
        },
        headers=headers,
    ).json()

    cmod = client.post(
        "/api/items",
        json={
            "sku": "CM-PRINT-KIT",
            "name": "Custom Printer Assembly Module",
            "item_type": "custom_module",
            "unit_of_measure": "pcs",
            "is_serialized": True,
            "bom_lines": [{"child_item_id": printer["id"], "quantity_per_unit": "1"}],
        },
        headers=headers,
    ).json()

    machine = client.post(
        "/api/items",
        json={
            "sku": "MCH-KIOSK-V1",
            "name": "Qistarah Kiosk Machine V1",
            "item_type": "finished_device",
            "unit_of_measure": "pcs",
            "is_serialized": True,
            "bom_lines": [
                {"child_item_id": cmod["id"], "quantity_per_unit": "1"},
                {"child_item_id": printer["id"], "quantity_per_unit": "1"},
                {"child_item_id": fmod["id"], "quantity_per_unit": "1"},
            ],
        },
        headers=headers,
    ).json()

    # Non-serialized item rejects serial_numbers
    non_ser = client.post(
        "/api/items",
        json={
            "sku": "CBL-USB-A",
            "name": "USB Cable",
            "item_type": "component",
            "is_serialized": False,
        },
        headers=headers,
    ).json()
    assert (
        client.post(
            "/api/inventory/receive",
            json={
                "item_id": non_ser["id"],
                "quantity": "1",
                "serial_numbers": ["BAD-SN-1"],
            },
            headers=headers,
        ).status_code
        == 422
    )

    # Mismatched serial count rejected with 422
    assert (
        client.post(
            "/api/inventory/receive",
            json={
                "item_id": printer["id"],
                "quantity": "2",
                "serial_numbers": ["S/N:R22611030165"],
            },
            headers=headers,
        ).status_code
        == 422
    )

    # 2. Receive 2 units of EP-385C with scanned supplier serial numbers
    recv_printers = client.post(
        "/api/inventory/receive",
        json={
            "item_id": printer["id"],
            "quantity": "2",
            "unit_cost": "100.00",
            "serial_numbers": ["S/N:R22611030165", "S/N:R22611030166"],
        },
        headers=headers,
    )
    assert recv_printers.status_code == 201, recv_printers.text
    printers_move_id = recv_printers.json()["id"]

    # Duplicate supplier serial rejected across system (409)
    dup_recv = client.post(
        "/api/inventory/receive",
        json={
            "item_id": printer["id"],
            "quantity": "1",
            "serial_numbers": ["s/n:r22611030165"],
        },
        headers=headers,
    )
    assert dup_recv.status_code == 409

    # Receive 1 unit of EP-385C via PO Receipt with supplier serial S/N:R22611030167
    po = client.post(
        "/api/purchase-orders",
        json={
            "supplier_name": "Cashino Direct",
            "submit_immediately": True,
            "items": [
                {
                    "item_id": printer["id"],
                    "quantity_ordered": "1",
                    "unit_cost": "105.00",
                }
            ],
        },
        headers=headers,
    ).json()
    assert po["items"][0]["is_serialized"] is True

    po_recv = client.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "lines": [
                {
                    "po_item_id": po["items"][0]["id"],
                    "quantity_received": "1",
                    "unit_cost": "105.00",
                    "serial_numbers": ["S/N:R22611030167"],
                }
            ]
        },
        headers=headers,
    )
    assert po_recv.status_code == 200, po_recv.text

    # Receive 1 Factory Module WITHOUT manual serials -> auto-generates QST-FM-000001
    recv_fm = client.post(
        "/api/inventory/receive",
        json={"item_id": fmod["id"], "quantity": "1", "unit_cost": "30.00"},
        headers=headers,
    )
    assert recv_fm.status_code == 201, recv_fm.text
    fm_serials = client.get(
        f"/api/serials?item_id={fmod['id']}", headers=headers
    ).json()
    assert len(fm_serials) == 1
    assert fm_serials[0]["serial_number"].startswith("QST-FM-")
    fm_sn = fm_serials[0]["serial_number"]

    # 3. Transfer S/N:R22611030167 to new location & back -> verify SerialUnit follows location
    loc2 = client.post(
        "/api/locations",
        json={"code": "WH-SPARE", "name": "Spare Shelf", "location_type": "shelf"},
        headers=headers,
    ).json()
    locs = client.get("/api/locations", headers=headers).json()
    main_loc = next(loc for loc in locs if loc["code"] == "MAIN")

    tr_out = client.post(
        "/api/transfers",
        json={
            "source_location_id": main_loc["id"],
            "dest_location_id": loc2["id"],
            "dispatch_immediately": True,
            "lines": [
                {
                    "item_id": printer["id"],
                    "quantity": "1",
                    "serial_numbers": ["S/N:R22611030167"],
                }
            ],
        },
        headers=headers,
    )
    assert tr_out.status_code == 201
    tr_out_doc = tr_out.json()
    assert (
        client.post(
            f"/api/transfers/{tr_out_doc['id']}/receive",
            json={
                "lines": [
                    {
                        "transfer_line_id": tr_out_doc["lines"][0]["id"],
                        "quantity_received": "1",
                        "serial_numbers": ["S/N:R22611030167"],
                    }
                ]
            },
            headers=headers,
        ).status_code
        == 200
    )
    sn167_after_xfer = client.get(
        "/api/serials/lookup?serial_number=S/N:R22611030167", headers=headers
    ).json()
    assert sn167_after_xfer["location_code"] == "WH-SPARE"

    # Transfer back to MAIN
    tr_back = client.post(
        "/api/transfers",
        json={
            "source_location_id": loc2["id"],
            "dest_location_id": main_loc["id"],
            "dispatch_immediately": True,
            "lines": [
                {
                    "item_id": printer["id"],
                    "quantity": "1",
                    "serial_numbers": ["S/N:R22611030167"],
                }
            ],
        },
        headers=headers,
    )
    assert tr_back.status_code == 201
    tr_back_doc = tr_back.json()
    assert (
        client.post(
            f"/api/transfers/{tr_back_doc['id']}/receive",
            json={
                "lines": [
                    {
                        "transfer_line_id": tr_back_doc["lines"][0]["id"],
                        "quantity_received": "1",
                        "serial_numbers": ["S/N:R22611030167"],
                    }
                ]
            },
            headers=headers,
        ).status_code
        == 200
    )

    # 4. Build Custom Module attaching S/N:R22611030165
    cm_prev = client.post(
        "/api/manufacturing/preview",
        json={"output_item_id": cmod["id"], "quantity": 1},
        headers=headers,
    ).json()
    assert cm_prev["can_execute"] is True
    assert set(cm_prev["requirements"][0]["available_serials"]) == {
        "S/N:R22611030165",
        "S/N:R22611030166",
        "S/N:R22611030167",
    }

    cm_batch = client.post(
        "/api/manufacturing/execute",
        json={
            "output_item_id": cmod["id"],
            "quantity": 1,
            "consumed_serials": {printer["id"]: ["S/N:R22611030165"]},
        },
        headers={**headers, "Idempotency-Key": "case-a-cm-1"},
    )
    assert cm_batch.status_code == 201, cm_batch.text
    cm_sn = cm_batch.json()["output_serials"][0]["serial_number"]

    # S/N:R22611030165 MUST NOT appear in next Custom Module preview or unattached serials
    cm_prev_2 = client.post(
        "/api/manufacturing/preview",
        json={"output_item_id": cmod["id"], "quantity": 1},
        headers=headers,
    ).json()
    assert set(cm_prev_2["requirements"][0]["available_serials"]) == {
        "S/N:R22611030166",
        "S/N:R22611030167",
    }

    # Attempting to reuse S/N:R22611030165 is rejected with 409
    reuse_err = client.post(
        "/api/manufacturing/execute",
        json={
            "output_item_id": cmod["id"],
            "quantity": 1,
            "consumed_serials": {printer["id"]: ["S/N:R22611030165"]},
        },
        headers={**headers, "Idempotency-Key": "case-a-cm-reuse"},
    )
    assert reuse_err.status_code == 409

    # 5. Assemble Machine attaching CM-PRINT-KIT (which contains 165), loose 166, and FM-PSU-24V
    fd_prev = client.post(
        "/api/assemblies/preview",
        json={"output_item_id": machine["id"], "quantity": 1},
        headers=headers,
    ).json()
    assert fd_prev["can_execute"] is True
    req_by_sku = {r["child_sku"]: r for r in fd_prev["requirements"]}
    assert req_by_sku["CM-PRINT-KIT"]["available_serials"] == [cm_sn]
    assert set(req_by_sku["EP-385C"]["available_serials"]) == {
        "S/N:R22611030166",
        "S/N:R22611030167",
    }
    assert req_by_sku["FM-PSU-24V"]["available_serials"] == [fm_sn]

    fd_batch = client.post(
        "/api/assemblies/execute",
        json={
            "output_item_id": machine["id"],
            "quantity": 1,
            "consumed_serials": {
                cmod["id"]: [cm_sn],
                printer["id"]: ["S/N:R22611030166"],
                fmod["id"]: [fm_sn],
            },
        },
        headers={**headers, "Idempotency-Key": "case-a-fd-1"},
    )
    assert fd_batch.status_code == 201, fd_batch.text
    fd_sn = fd_batch.json()["output_serials"][0]["serial_number"]

    # Subsequent Machine preview shows neither CM nor FM nor 165 nor 166; ONLY 167 remains loose
    fd_prev_2 = client.post(
        "/api/assemblies/preview",
        json={"output_item_id": machine["id"], "quantity": 1},
        headers=headers,
    ).json()
    assert fd_prev_2["can_execute"] is False
    req2_by_sku = {r["child_sku"]: r for r in fd_prev_2["requirements"]}
    assert req2_by_sku["CM-PRINT-KIT"]["available_serials"] == []
    assert req2_by_sku["FM-PSU-24V"]["available_serials"] == []
    assert req2_by_sku["EP-385C"]["available_serials"] == ["S/N:R22611030167"]

    # 6. Traceability queries: Component -> Module -> Machine AND Machine -> All Children
    sn165_path = client.get("/api/serials/S/N:R22611030165", headers=headers)
    assert sn165_path.status_code == 200, sn165_path.text
    sn165 = sn165_path.json()
    assert sn165["status"] == "consumed_in_assembly"
    assert sn165["parent_serial_number"] == cm_sn
    assert sn165["root_machine_serial"] == fd_sn
    assert [p["serial_number"] for p in sn165["parent_chain"]] == [cm_sn, fd_sn]

    fd_detail = client.get(f"/api/serials/{fd_sn}", headers=headers).json()
    tree_serials = {node["serial_number"] for node in fd_detail["child_tree"]}
    assert tree_serials == {cm_sn, "S/N:R22611030166", fm_sn}
    cm_tree_node = next(n for n in fd_detail["child_tree"] if n["serial_number"] == cm_sn)
    assert cm_tree_node["children"][0]["serial_number"] == "S/N:R22611030165"

    unattached_printers = client.get(
        f"/api/serials?item_id={printer['id']}&only_unattached=true",
        headers=headers,
    ).json()
    assert [s["serial_number"] for s in unattached_printers] == ["S/N:R22611030167"]

    trace_csv = client.get("/api/reports/serial-traceability?export=csv", headers=headers)
    assert trace_csv.status_code == 200
    assert "S/N:R22611030165" in trace_csv.text
    assert cm_sn in trace_csv.text
    assert fd_sn in trace_csv.text

    # 7. Deleting initial receipt movement blocked while serials 165/166 are attached
    assert (
        client.delete(f"/api/movements/{printers_move_id}", headers=headers).status_code == 409
    )

    # Standalone unused serialized receipt deletes cleanly and frees serial number
    tmp_recv = client.post(
        "/api/inventory/receive",
        json={
            "item_id": printer["id"],
            "quantity": "1",
            "serial_numbers": ["S/N:TMP-FREE-999"],
        },
        headers=headers,
    ).json()
    assert (
        client.delete(f"/api/movements/{tmp_recv['id']}", headers=headers).status_code == 204
    )
    assert Decimal(client.get(f"/api/items/{printer['id']}").json()["total_available"]) == Decimal(
        "1"
    )
    re_add = client.post(
        "/api/inventory/receive",
        json={
            "item_id": printer["id"],
            "quantity": "1",
            "serial_numbers": ["S/N:TMP-FREE-999"],
        },
        headers=headers,
    )
    assert re_add.status_code == 201

    # Receipt whose serial was assembled & reversed returns 409 on delete, 201 on reverse
    rev_test_batch = client.post(
        "/api/manufacturing/execute",
        json={
            "output_item_id": cmod["id"],
            "quantity": 1,
            "consumed_serials": {printer["id"]: ["S/N:TMP-FREE-999"]},
        },
        headers={**headers, "Idempotency-Key": "case-a-tmp-rev"},
    ).json()
    assert (
        client.post(
            f"/api/manufacturing/batches/{rev_test_batch['id']}/reverse",
            json={"reason": "Reverse before cleanup"},
            headers=headers,
        ).status_code
        == 200
    )
    re_add_id = re_add.json()["id"]
    assert client.delete(f"/api/movements/{re_add_id}", headers=headers).status_code == 409
    assert (
        client.post(
            f"/api/movements/{re_add_id}/reverse",
            json={"reason": "Historical serial reverse"},
            headers=headers,
        ).status_code
        == 201
    )
