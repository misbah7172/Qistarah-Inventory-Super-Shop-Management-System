"""Reports and CSV export verification tests."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_core_reports_and_csv_export(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="mgr_rep", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="op_rep", role=UserRole.OPERATOR)
    headers = login_client(client, "mgr_rep")

    comp_id = client.post(
        "/api/items",
        json={
            "sku": "COMP-REG-3V3",
            "name": "3.3V LDO Regulator",
            "item_type": "component",
            "min_stock_threshold": "5",
        },
        headers=headers,
    ).json()["id"]
    cmod_id = client.post(
        "/api/items",
        json={"sku": "CM-PWR", "name": "Power Module", "item_type": "custom_module"},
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
            json={"item_id": comp_id, "quantity": "6"},
            headers=headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/manufacturing/execute",
            json={"output_item_id": cmod_id, "quantity": 1},
            headers={**headers, "Idempotency-Key": "rep-1"},
        ).status_code
        == 201
    )

    for path in (
        "/api/reports/loose-stock",
        "/api/reports/embedded-components",
        "/api/reports/total-accounted",
        "/api/reports/low-stock",
        "/api/reports/manufacturing-history",
        "/api/reports/where-used",
        "/api/reports/serial-traceability",
    ):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert isinstance(resp.json(), list)
        assert len(resp.json()) >= 1, path

        csv_resp = client.get(f"{path}?export=csv")
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.headers["content-type"]
        assert len(csv_resp.text.strip().splitlines()) >= 2

    # Operator does not have reports:read permission
    client.post("/api/auth/logout", headers=headers)
    login_client(client, "op_rep")
    assert client.get("/api/reports/loose-stock").status_code == 403


def test_catalogue_and_service_subscription_csv_exports(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="exp_viewer", role=UserRole.VIEWER)
    make_user(db_session, username="exp_admin", role=UserRole.ADMIN)
    admin_headers = login_client(client, "exp_admin")

    client.post(
        "/api/items",
        json={
            "sku": "EXP-CMP-01",
            "name": "Export Component",
            "item_type": "component",
            "attributes": {"reference_url": "https://example.com/cmp"},
        },
        headers=admin_headers,
    )
    svc = client.post(
        "/api/items",
        json={
            "sku": "EXP-SRV-12M",
            "name": "Export Domain Service",
            "item_type": "service",
            "is_recurring": True,
            "attributes": {"reference_url": "https://example.com/domain"},
        },
        headers=admin_headers,
    ).json()
    client.post(
        "/api/service-subscriptions",
        json={
            "service_item_id": svc["id"],
            "party_name": "Export Client",
            "direction": "customer",
            "reference_label": "https://client.example.com",
        },
        headers=admin_headers,
    )

    # Viewer with items:read can export Inventory, Components, Services, & Recurring Subscriptions
    client.post("/api/auth/logout", headers=admin_headers)
    login_client(client, "exp_viewer")

    inv_csv = client.get("/api/items/export")
    assert inv_csv.status_code == 200
    assert "inventory_items.csv" in inv_csv.headers["content-disposition"]
    assert "EXP-CMP-01" in inv_csv.text
    assert "EXP-SRV-12M" in inv_csv.text
    assert "https://example.com/cmp" in inv_csv.text

    cmp_csv = client.get("/api/items/export?item_type=component")
    assert cmp_csv.status_code == 200
    assert "components.csv" in cmp_csv.headers["content-disposition"]
    assert "EXP-CMP-01" in cmp_csv.text
    assert "EXP-SRV-12M" not in cmp_csv.text

    mch_empty_csv = client.get("/api/items/export?item_type=finished_device")
    assert mch_empty_csv.status_code == 200
    assert "machines.csv" in mch_empty_csv.headers["content-disposition"]
    assert mch_empty_csv.text.strip().startswith("sku,name,item_type")

    srv_csv = client.get("/api/items/export?item_type=service")
    assert srv_csv.status_code == 200
    assert "services.csv" in srv_csv.headers["content-disposition"]
    assert "EXP-SRV-12M" in srv_csv.text

    subs_csv = client.get("/api/service-subscriptions/export")
    assert subs_csv.status_code == 200
    assert "recurring_service_schedules.csv" in subs_csv.headers["content-disposition"]
    assert "Export Client" in subs_csv.text

