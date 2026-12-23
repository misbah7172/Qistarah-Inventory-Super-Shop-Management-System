"""End-to-end tests for 12-month & periodic recurring services and subscriptions."""

from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.models.catalogue import InventoryItem
from app.services.barcode_service import build_item_qr_payload
from app.services.subscription_service import add_calendar_months
from tests.conftest import login_client, make_user


def test_add_calendar_months_clamps_month_end_and_leap_year() -> None:
    assert add_calendar_months(date(2024, 2, 29), 12) == date(2025, 2, 28)
    assert add_calendar_months(date(2025, 1, 31), 1) == date(2025, 2, 28)
    assert add_calendar_months(date(2025, 1, 15), 12) == date(2026, 1, 15)
    assert add_calendar_months(date(2025, 3, 31), 6) == date(2025, 9, 30)


def test_recurring_service_item_qr_and_subscription_crud(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="rec_admin", role=UserRole.ADMIN)
    headers = login_client(client, "rec_admin")

    # 1. Create recurring 12-month service (omitting billing_period_months defaults to 12)
    dom_resp = client.post(
        "/api/items",
        json={
            "sku": "SRV-SSL-12M",
            "name": "Managed SSL & Domain Bundle",
            "item_type": "service",
            "unit_of_measure": "year",
            "unit_cost": "18.00",
            "selling_price": "45.00",
            "is_recurring": True,
            "attributes": {"reference_url": "https://portal.example.com/ssl"},
        },
        headers=headers,
    )
    assert dom_resp.status_code == 201, dom_resp.text
    dom = dom_resp.json()
    assert dom["is_recurring"] is True
    assert dom["billing_period_months"] == 12
    dom_detail = client.get(f"/api/items/{dom['id']}", headers=headers).json()
    assert dom_detail["stock_status"] == "service"

    # Custom 6-month recurring service and one-time service
    semi_resp = client.post(
        "/api/items",
        json={
            "sku": "SRV-MAINT-6M",
            "name": "Bi-Annual System Check",
            "item_type": "service",
            "unit_of_measure": "service",
            "unit_cost": "50.00",
            "selling_price": "120.00",
            "is_recurring": True,
            "billing_period_months": 6,
        },
        headers=headers,
    )
    assert semi_resp.status_code == 201, semi_resp.text
    assert semi_resp.json()["billing_period_months"] == 6

    onetime_resp = client.post(
        "/api/items",
        json={
            "sku": "SRV-SETUP-ONE",
            "name": "One-Time Onboarding",
            "item_type": "service",
            "unit_of_measure": "service",
            "is_recurring": False,
        },
        headers=headers,
    )
    assert onetime_resp.status_code == 201, onetime_resp.text
    assert onetime_resp.json()["is_recurring"] is False
    assert onetime_resp.json()["billing_period_months"] is None

    # QR payload includes recurring=12m for recurring service items
    dom_model = db_session.get(InventoryItem, dom["id"])
    assert dom_model is not None
    qr_payload = build_item_qr_payload(dom_model, "QST-SRV-SSL")
    assert "type=service" in qr_payload
    assert "recurring=12m" in qr_payload
    assert "reference_url=https://portal.example.com/ssl" in qr_payload

    # 2. Manual subscription CRUD + leap-year calendar renewal math
    sub_resp = client.post(
        "/api/service-subscriptions",
        json={
            "service_item_id": dom["id"],
            "party_name": "Acme Robotics Ltd",
            "direction": "customer",
            "reference_label": "portal.acme.io",
            "start_date": "2024-02-29",
            "recurring_cost": "18.00",
            "recurring_price": "45.00",
            "auto_renew": True,
            "notes": "Primary domain & TLS certificate",
        },
        headers=headers,
    )
    assert sub_resp.status_code == 201, sub_resp.text
    sub = sub_resp.json()
    assert sub["subscription_code"].startswith("QST-SUB-")
    assert sub["billing_period_months"] == 12
    assert sub["periods_per_cycle"] == 1
    assert sub["next_renewal_date"] == "2025-02-28"
    assert sub["renewal_count"] == 0
    assert sub["renewal_status"] == "overdue"

    # Renew +1 period -> advances calendar date cleanly to 2026-02-28
    renew_resp = client.post(
        f"/api/service-subscriptions/{sub['id']}/renew",
        json={"periods": 1, "recurring_price": "49.00", "notes": "Renewed 12 months"},
        headers=headers,
    )
    assert renew_resp.status_code == 200, renew_resp.text
    renewed = renew_resp.json()
    assert renewed["next_renewal_date"] == "2026-02-28"
    assert renewed["last_renewed_date"] == date.today().isoformat()
    assert renewed["renewal_count"] == 1
    assert Decimal(renewed["recurring_price"]) == Decimal("49.0000")

    # Due-soon & vendor filtering
    today = date.today()
    due_soon_resp = client.post(
        "/api/service-subscriptions",
        json={
            "service_item_id": semi_resp.json()["id"],
            "party_name": "Cloudflare Vendor",
            "direction": "vendor",
            "reference_label": "qistarah.tech",
            "start_date": (today - timedelta(days=170)).isoformat(),
            "next_renewal_date": (today + timedelta(days=10)).isoformat(),
        },
        headers=headers,
    )
    assert due_soon_resp.status_code == 201, due_soon_resp.text
    assert due_soon_resp.json()["renewal_status"] == "due_soon"

    due_30 = client.get(
        "/api/service-subscriptions?due_within_days=30", headers=headers
    ).json()
    due_ids = {row["id"] for row in due_30}
    assert due_soon_resp.json()["id"] in due_ids
    assert renewed["id"] in due_ids

    vendor_only = client.get(
        "/api/service-subscriptions?direction=vendor", headers=headers
    ).json()
    assert len(vendor_only) == 1
    assert vendor_only[0]["id"] == due_soon_resp.json()["id"]

    # Pause & cancel via PATCH, then delete
    paused = client.patch(
        f"/api/service-subscriptions/{sub['id']}",
        json={"status": "paused", "auto_renew": False},
        headers=headers,
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"
    assert paused.json()["renewal_status"] == "paused"
    assert paused.json()["auto_renew"] is False

    del_resp = client.delete(
        f"/api/service-subscriptions/{sub['id']}", headers=headers
    )
    assert del_resp.status_code == 204
    remaining = client.get("/api/service-subscriptions", headers=headers).json()
    assert all(row["id"] != sub["id"] for row in remaining)


def test_shipment_and_po_auto_create_recurring_subscriptions_and_report(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="auto_sub_admin", role=UserRole.ADMIN)
    headers = login_client(client, "auto_sub_admin")
    today = date.today()

    svc = client.post(
        "/api/items",
        json={
            "sku": "SRV-CLOUD-12M",
            "name": "Annual Cloud Hosting Plan",
            "item_type": "service",
            "unit_of_measure": "year",
            "unit_cost": "100.00",
            "selling_price": "220.00",
            "is_recurring": True,
            "billing_period_months": 12,
        },
        headers=headers,
    ).json()

    vendor = client.post(
        "/api/recipients",
        json={
            "recipient_type": "vendor",
            "name": "AWS Partner Billing",
            "company_name": "CloudInfra Partners",
            "initial_address": {
                "label": "Billing",
                "address_line": "410 Terry Ave",
                "city": "Seattle",
                "country": "US",
            },
        },
        headers=headers,
    ).json()

    customer = client.post(
        "/api/recipients",
        json={
            "recipient_type": "customer",
            "name": "Delta Manufacturing",
            "initial_address": {
                "label": "HQ",
                "address_line": "22 Industrial Rd",
                "city": "Dhaka",
                "country": "Bangladesh",
            },
        },
        headers=headers,
    ).json()

    # 1. PO receipt auto-creates a vendor ServiceSubscription
    po = client.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor["id"],
            "submit_immediately": True,
            "items": [
                {
                    "item_id": svc["id"],
                    "quantity_ordered": "1",
                    "unit_cost": "105.00",
                }
            ],
        },
        headers=headers,
    ).json()

    po_recv = client.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={
            "lines": [
                {
                    "po_item_id": po["items"][0]["id"],
                    "quantity_received": "1",
                    "unit_cost": "105.00",
                }
            ]
        },
        headers=headers,
    )
    assert po_recv.status_code == 200, po_recv.text

    vendor_subs = client.get(
        f"/api/service-subscriptions?service_item_id={svc['id']}&direction=vendor",
        headers=headers,
    ).json()
    assert len(vendor_subs) == 1
    assert vendor_subs[0]["source_po_id"] == po["id"]
    assert vendor_subs[0]["next_renewal_date"] == add_calendar_months(today, 12).isoformat()

    # 2. Shipment confirm creates customer subscription (+24 mo for qty=2);
    # cancelling prepared shipment cleans up un-renewed auto subscription.
    ship1 = client.post(
        "/api/shipments",
        json={
            "recipient_id": customer["id"],
            "items": [{"item_id": svc["id"], "quantity": "2", "unit_price": "220.00"}],
        },
        headers=headers,
    ).json()

    conf1 = client.post(f"/api/shipments/{ship1['id']}/confirm", headers=headers)
    assert conf1.status_code == 200, conf1.text

    cust_subs = client.get(
        f"/api/service-subscriptions?service_item_id={svc['id']}&direction=customer",
        headers=headers,
    ).json()
    assert len(cust_subs) == 1
    assert cust_subs[0]["source_shipment_id"] == ship1["id"]
    assert cust_subs[0]["periods_per_cycle"] == 2
    assert cust_subs[0]["next_renewal_date"] == add_calendar_months(today, 24).isoformat()

    cancel1 = client.post(
        f"/api/shipments/{ship1['id']}/cancel",
        json={"reason": "Order cancelled before go-live"},
        headers=headers,
    )
    assert cancel1.status_code == 200, cancel1.text

    cust_subs_after_cancel = client.get(
        f"/api/service-subscriptions?service_item_id={svc['id']}&direction=customer",
        headers=headers,
    ).json()
    assert cust_subs_after_cancel == []

    # 3. Confirm active shipment -> verify recurring report JSON & CSV export + delete protection
    ship2 = client.post(
        "/api/shipments",
        json={
            "recipient_id": customer["id"],
            "items": [{"item_id": svc["id"], "quantity": "1", "unit_price": "220.00"}],
        },
        headers=headers,
    ).json()
    assert client.post(f"/api/shipments/{ship2['id']}/confirm", headers=headers).status_code == 200

    rep_json = client.get("/api/reports/recurring-services", headers=headers)
    assert rep_json.status_code == 200
    rep_rows = rep_json.json()
    assert len(rep_rows) == 2
    assert any(
        r["service_sku"] == "SRV-CLOUD-12M" and r["direction"] == "customer"
        for r in rep_rows
    )

    rep_csv = client.get("/api/reports/recurring-services?export=csv", headers=headers)
    assert rep_csv.status_code == 200
    assert "text/csv" in rep_csv.headers["content-type"]
    assert "SRV-CLOUD-12M" in rep_csv.text
    assert "QST-SUB-" in rep_csv.text

    # Delete item blocked without force=true while subscriptions exist, allowed with force=true
    blocked_del = client.delete(f"/api/items/{svc['id']}", headers=headers)
    assert blocked_del.status_code == 409

    # Cleanup non-completed shipment first or cancel only if needed; force=true removes item & subs
    # Note: confirmed shipment lines prevent item force-delete only if referenced cleanly, so let's
    # verify cancel/cleanup vs direct subscription protection using a fresh item if needed.
    sub_only_svc = client.post(
        "/api/items",
        json={
            "sku": "SRV-DEL-CHECK",
            "name": "Delete Protection Recurring Service",
            "item_type": "service",
            "is_recurring": True,
        },
        headers=headers,
    ).json()
    client.post(
        "/api/service-subscriptions",
        json={
            "service_item_id": sub_only_svc["id"],
            "party_name": "Delete Guard Client",
            "direction": "customer",
        },
        headers=headers,
    )
    assert client.delete(f"/api/items/{sub_only_svc['id']}", headers=headers).status_code == 409
    assert (
        client.delete(f"/api/items/{sub_only_svc['id']}?force=true", headers=headers).status_code
        == 204
    )
