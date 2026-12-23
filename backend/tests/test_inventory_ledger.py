"""Stock receiving, adjustment, transfer, reversal, and reconciliation tests."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_receiving_adjustment_transfer_reversal_and_reconciliation(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin_inv", role=UserRole.ADMIN)
    headers = login_client(client, "admin_inv")

    # Duplicate SKU rejected
    item_payload = {
        "sku": "COMP-LORA-SX1262",
        "name": "SX1262 LoRa Module",
        "item_type": "component",
        "unit_of_measure": "pcs",
        "min_stock_threshold": "3",
    }
    r1 = client.post("/api/items", json=item_payload, headers=headers)
    assert r1.status_code == 201
    item_id = r1.json()["id"]

    r_dup = client.post("/api/items", json=item_payload, headers=headers)
    assert r_dup.status_code == 409

    # Fractional quantity rejected for 'pcs'
    r_frac = client.post(
        "/api/inventory/receive",
        json={"item_id": item_id, "quantity": "2.5", "reason": "Bad unit"},
        headers=headers,
    )
    assert r_frac.status_code == 422

    # Receive 10 into default MAIN warehouse
    rec = client.post(
        "/api/inventory/receive",
        json={"item_id": item_id, "quantity": "10", "reason": "Initial PO-1"},
        headers=headers,
    )
    assert rec.status_code == 201
    rec_id = rec.json()["id"]

    # Create second location RACK-A1
    loc_resp = client.post(
        "/api/locations",
        json={"code": "RACK-A1", "name": "Rack A1", "location_type": "rack"},
        headers=headers,
    )
    assert loc_resp.status_code == 201
    rack_id = loc_resp.json()["id"]

    locs = client.get("/api/locations").json()
    main_id = next(loc["id"] for loc in locs if loc["code"] == "MAIN")

    # Legacy instantaneous transfer endpoint must be disabled (410 Gone)
    legacy_xfer = client.post(
        "/api/inventory/transfer",
        json={
            "item_id": item_id,
            "source_location_id": main_id,
            "dest_location_id": rack_id,
            "quantity": "4",
            "reason": "Legacy disabled transfer",
        },
        headers=headers,
    )
    assert legacy_xfer.status_code == 410

    # Transfer 4 from MAIN to RACK-A1 via Dispatch -> In-Transit -> Receive workflow
    xfer_create = client.post(
        "/api/transfers",
        json={
            "source_location_id": main_id,
            "dest_location_id": rack_id,
            "notes": "Move to bench rack",
            "dispatch_immediately": True,
            "lines": [{"item_id": item_id, "quantity": "4"}],
        },
        headers=headers,
    )
    assert xfer_create.status_code == 201
    xfer_data = xfer_create.json()
    assert xfer_data["status"] == "in_transit"
    xfer_line_id = xfer_data["lines"][0]["id"]
    xfer_recv = client.post(
        f"/api/transfers/{xfer_data['id']}/receive",
        json={"lines": [{"transfer_line_id": xfer_line_id, "quantity_received": "4"}]},
        headers=headers,
    )
    assert xfer_recv.status_code == 200
    assert xfer_recv.json()["status"] == "received"

    # Adjustments go through the maker-checker flow (sole active admin may self-approve).
    def _adjust(quantity: str, notes: str):  # type: ignore[no-untyped-def]
        created = client.post(
            "/api/inventory/adjustments",
            json={
                "location_id": main_id,
                "reason_category": "cycle_count",
                "reason_notes": notes,
                "lines": [{"item_id": item_id, "direction": "decrease", "quantity": quantity}],
            },
            headers=headers,
        )
        if created.status_code != 201:
            return created
        return client.post(
            f"/api/inventory/adjustments/{created.json()['id']}/approve",
            json={},
            headers=headers,
        )

    # Cannot adjust decrease more than available at MAIN (currently 6)
    bad_adj = _adjust("8", "Too much stock removed")
    assert bad_adj.status_code == 409

    # Valid adjustment decrease of 1 at MAIN -> MAIN has 5, RACK-A1 has 4
    good_adj = _adjust("1", "Cycle count variance")
    assert good_adj.status_code == 200, good_adj.text
    adj_id = good_adj.json()["id"]

    # Raw movement reversal is blocked for adjustment documents
    adj_mv_id = good_adj.json()["lines"][0]["movement_id"]
    raw = client.post(
        f"/api/movements/{adj_mv_id}/reverse",
        json={"reason": "Bypass document"},
        headers=headers,
    )
    assert raw.status_code == 409

    # Reverse the cycle count adjustment -> MAIN restored to 6
    rev = client.post(
        f"/api/inventory/adjustments/{adj_id}/reverse",
        json={"reason": "Found misplaced unit"},
        headers=headers,
    )
    assert rev.status_code == 200, rev.text

    # Reversing the same adjustment twice fails
    rev_again = client.post(
        f"/api/inventory/adjustments/{adj_id}/reverse",
        json={"reason": "Duplicate reversal"},
        headers=headers,
    )
    assert rev_again.status_code == 409

    # Reversing the original receipt of 10 when MAIN only has 6 fails (cannot go negative)
    rev_too_big = client.post(
        f"/api/movements/{rec_id}/reverse",
        json={"reason": "Should fail due to transferred units"},
        headers=headers,
    )
    assert rev_too_big.status_code == 409

    # Check item stock totals (MAIN=6 + RACK-A1=4 => 10 available)
    detail = client.get(f"/api/items/{item_id}").json()
    assert Decimal(detail["total_available"]) == Decimal("10")

    # Reconciliation must report zero discrepancies
    recon = client.get("/api/inventory/reconcile")
    assert recon.status_code == 200
    assert recon.json()["is_reconciled"] is True
    assert recon.json()["discrepancies"] == []
