"""Authentication, CSRF, login rate limiting, and RBAC permission tests."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from tests.conftest import login_client, make_user


def test_login_logout_and_csrf_enforcement(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)

    # Unauthenticated request rejected
    assert client.get("/api/auth/me").status_code == 401

    headers = login_client(client, "admin1")
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "admin1"

    # Mutating request without X-CSRF-Token is blocked
    no_csrf = client.post(
        "/api/categories",
        json={"name": "Microcontrollers"},
    )
    assert no_csrf.status_code == 403

    # With CSRF header, request succeeds
    with_csrf = client.post(
        "/api/categories",
        json={"name": "Microcontrollers"},
        headers=headers,
    )
    assert with_csrf.status_code == 201

    # Logout invalidates session
    assert client.post("/api/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_viewer_and_operator_permissions_enforced(
    client: TestClient, db_session: Session
) -> None:
    admin = make_user(db_session, username="admin_u", role=UserRole.ADMIN)
    make_user(db_session, username="viewer_u", role=UserRole.VIEWER)
    make_user(db_session, username="operator_u", role=UserRole.OPERATOR)

    admin_headers = login_client(client, admin.username)
    item_resp = client.post(
        "/api/items",
        json={
            "sku": "COMP-ESP32-S3",
            "name": "ESP32-S3",
            "item_type": "component",
            "unit_of_measure": "pcs",
        },
        headers=admin_headers,
    )
    assert item_resp.status_code == 201
    item_id = item_resp.json()["id"]
    client.post("/api/auth/logout", headers=admin_headers)

    # Viewer cannot create items, receive stock, or manage users
    viewer_headers = login_client(client, "viewer_u")
    assert client.get("/api/items").status_code == 200
    assert (
        client.post(
            "/api/items",
            json={"sku": "COMP-FAIL", "name": "Fail", "item_type": "component"},
            headers=viewer_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/inventory/receive",
            json={"item_id": item_id, "quantity": 5},
            headers=viewer_headers,
        ).status_code
        == 403
    )
    client.post("/api/auth/logout", headers=viewer_headers)

    # Operator can receive stock but cannot adjust stock or manage users
    op_headers = login_client(client, "operator_u")
    assert (
        client.post(
            "/api/inventory/receive",
            json={"item_id": item_id, "quantity": 5, "reason": "PO-101"},
            headers=op_headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/inventory/adjustments",
            json={
                "reason_category": "cycle_count",
                "reason_notes": "Unauthorized adjustment",
                "lines": [{"item_id": item_id, "direction": "decrease", "quantity": 1}],
            },
            headers=op_headers,
        ).status_code
        == 403
    )
    # The direct (maker-checker bypassing) adjust endpoint no longer exists.
    assert (
        client.post(
            "/api/inventory/adjust",
            json={"item_id": item_id, "direction": "decrease", "quantity": 1, "reason": "x"},
            headers=op_headers,
        ).status_code
        == 404
    )
    assert client.get("/api/users").status_code == 403


def test_login_rate_limiting(client: TestClient, db_session: Session) -> None:
    make_user(db_session, username="locked_user", role=UserRole.OPERATOR)

    for _ in range(10):
        resp = client.post(
            "/api/auth/login",
            json={"identifier": "locked_user", "password": "WrongPassword!"},
        )
        assert resp.status_code == 401

    blocked = client.post(
        "/api/auth/login",
        json={"identifier": "locked_user", "password": "StrongPass123!"},
    )
    assert blocked.status_code == 429
