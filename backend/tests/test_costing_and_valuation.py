"""Phase 1 QuickBooks-style costing, BOM rollup, valuation, and COGS report tests."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_weighted_average_cost_bom_rollup_and_cogs_reports(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="cost_admin", role=UserRole.ADMIN)
    headers = login_client(client, "cost_admin")

    # 1. Settings currency code/symbol update
    upd_settings = client.patch(
        "/api/settings",
        json={"currency_code": "BDT", "currency_symbol": "৳"},
        headers=headers,
    )
    assert upd_settings.status_code == 200
    assert upd_settings.json()["currency_code"] == "BDT"
    assert upd_settings.json()["currency_symbol"] == "৳"

    # Reset back to USD at end so later tests see defaults
    try:
        # 2. Create component + custom module + finished machine
        esp = client.post(
            "/api/items",
            json={
                "sku": "COST-ESP32",
                "name": "ESP32 Costed",
                "item_type": "component",
            },
            headers=headers,
        ).json()
        lora = client.post(
            "/api/items",
            json={
                "sku": "COST-LORA",
                "name": "LoRa Chip",
                "item_type": "component",
                "unit_cost": "10.00",
            },
            headers=headers,
        ).json()
        mod = client.post(
            "/api/items",
            json={
                "sku": "COST-CM",
                "name": "Costed Module",
                "item_type": "custom_module",
                "selling_price": "45.00",
            },
            headers=headers,
        ).json()

        # Receive 10 ESP32 @ $4.00 then 10 @ $6.00 -> WAC = $5.00
        mov1 = client.post(
            "/api/inventory/receive",
            json={"item_id": esp["id"], "quantity": "10", "unit_cost": "4.00"},
            headers=headers,
        )
        assert mov1.status_code == 201
        assert Decimal(mov1.json()["unit_cost"]) == Decimal("4.0000")
        assert Decimal(mov1.json()["total_cost"]) == Decimal("40.0000")

        mov2 = client.post(
            "/api/inventory/receive",
            json={"item_id": esp["id"], "quantity": "10", "unit_cost": "6.00"},
            headers=headers,
        )
        assert mov2.status_code == 201
        assert Decimal(client.get(f"/api/items/{esp['id']}").json()["unit_cost"]) == Decimal(
            "5.0000"
        )
        assert Decimal(
            client.get(f"/api/items/{esp['id']}").json()["total_stock_value"]
        ) == Decimal("100.0000")

        # Receive 10 LoRa without explicit unit_cost -> defaults to item's $10.00
        mov3 = client.post(
            "/api/inventory/receive",
            json={"item_id": lora["id"], "quantity": "10"},
            headers=headers,
        )
        assert mov3.status_code == 201
        assert Decimal(mov3.json()["total_cost"]) == Decimal("100.0000")

        # 3. BOM: 2x ESP32 ($10) + 1x LoRa ($10) -> estimated_unit_cost = $20.00
        bom = client.post(
            "/api/boms",
            json={
                "output_item_id": mod["id"],
                "lines": [
                    {"child_item_id": esp["id"], "quantity_per_unit": "2"},
                    {"child_item_id": lora["id"], "quantity_per_unit": "1"},
                ],
            },
            headers=headers,
        ).json()
        assert Decimal(bom["estimated_unit_cost"]) == Decimal("20.0000")

        tree = client.get(f"/api/boms/{bom['id']}/tree").json()
        assert Decimal(tree["line_cost"]) == Decimal("20.0000")

        # Preview manufacturing qty 3 -> unit cost $20, total $60
        prev = client.post(
            "/api/manufacturing/preview",
            json={"output_item_id": mod["id"], "quantity": 3},
            headers=headers,
        ).json()
        assert prev["can_execute"] is True
        assert Decimal(prev["estimated_unit_cost"]) == Decimal("20.0000")
        assert Decimal(prev["estimated_total_cost"]) == Decimal("60.0000")

        # Execute manufacturing batch qty 3 -> batch cost $60, module unit_cost = $20
        batch = client.post(
            "/api/manufacturing/execute",
            json={"output_item_id": mod["id"], "quantity": 3},
            headers={**headers, "Idempotency-Key": "cost-batch-1"},
        ).json()
        assert Decimal(batch["unit_cost"]) == Decimal("20.0000")
        assert Decimal(batch["total_cost"]) == Decimal("60.0000")

        mod_after = client.get(f"/api/items/{mod['id']}").json()
        assert Decimal(mod_after["unit_cost"]) == Decimal("20.0000")
        assert Decimal(mod_after["total_stock_value"]) == Decimal("60.0000")

        # 4. Ship 2 custom modules @ selling_price $45.00 -> COGS $40, revenue $90, margin $50
        rec = client.post(
            "/api/recipients",
            json={
                "recipient_type": "customer",
                "name": "Acme Robotics",
                "initial_address": {
                    "label": "HQ",
                    "address_line": "100 Cost Ave",
                    "city": "Dhaka",
                    "country": "BD",
                },
            },
            headers=headers,
        ).json()

        mod_serials = [s["serial_number"] for s in batch["output_serials"][:2]]
        shp = client.post(
            "/api/shipments",
            json={
                "recipient_id": rec["id"],
                "address_id": rec["addresses"][0]["id"],
                "items": [
                    {
                        "item_id": mod["id"],
                        "quantity": "2",
                        "serial_numbers": mod_serials,
                    }
                ],
            },
            headers=headers,
        ).json()
        assert Decimal(shp["total_price"]) == Decimal("90.0000")
        assert Decimal(shp["items"][0]["line_total"]) == Decimal("90.0000")

        confirmed = client.post(
            f"/api/shipments/{shp['id']}/confirm",
            headers={**headers, "Idempotency-Key": "cost-shp-confirm-1"},
        ).json()
        assert Decimal(confirmed["total_cogs"]) == Decimal("40.0000")
        assert Decimal(confirmed["total_price"]) == Decimal("90.0000")

        # 5. Valuation & COGS Reports
        val_rows = client.get("/api/reports/valuation", headers=headers).json()
        val_by_sku = {r["sku"]: r for r in val_rows}
        # Remaining loose ESP32: 20 - 6 = 14 @ $5 = $70
        assert Decimal(val_by_sku["COST-ESP32"]["loose_stock_value"]) == Decimal("70.0000")
        # Remaining loose CM: 3 - 2 = 1 @ $20 = $20
        assert Decimal(val_by_sku["COST-CM"]["loose_stock_value"]) == Decimal("20.0000")

        emb_rows = client.get("/api/reports/embedded-valuation", headers=headers).json()
        assert len(emb_rows) >= 2
        assert (
            client.get("/api/reports/valuation?export=csv", headers=headers).status_code
            == 200
        )

        cogs_rows = client.get("/api/reports/shipments/cogs", headers=headers).json()
        assert len(cogs_rows) == 1
        assert Decimal(cogs_rows[0]["total_cogs"]) == Decimal("40.0000")
        assert Decimal(cogs_rows[0]["total_revenue"]) == Decimal("90.0000")
        assert Decimal(cogs_rows[0]["gross_margin"]) == Decimal("50.0000")

        # Reconciliation holds 100%
        reconcile = client.get("/api/inventory/reconcile", headers=headers).json()
        assert reconcile["is_reconciled"] is True
    finally:
        client.patch(
            "/api/settings",
            json={"currency_code": "USD", "currency_symbol": "$"},
            headers=headers,
        )
