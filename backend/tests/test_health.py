"""Health check API tests."""

from collections.abc import Generator
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.core.database import get_db
from app.main import app


class _HealthySession:
    def execute(self, _statement: Any) -> int:
        return 1


class _BrokenSession:
    def execute(self, _statement: Any) -> None:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))


def test_health_ok() -> None:
    """Health endpoint returns 200 when database executes SELECT 1."""

    def override_db() -> Generator[_HealthySession, None, None]:
        yield _HealthySession()

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        response = client.get("/api/health")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["database"] == "connected"
    finally:
        app.dependency_overrides.clear()


def test_health_degraded_when_db_unreachable() -> None:
    """Health endpoint returns 503 when database query raises SQLAlchemyError."""

    def override_db() -> Generator[_BrokenSession, None, None]:
        yield _BrokenSession()

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        response = client.get("/api/health")
        assert response.status_code == 503
        payload = response.json()
        assert payload["status"] == "degraded"
        assert payload["database"] == "unreachable"
    finally:
        app.dependency_overrides.clear()


def test_health_live_postgres() -> None:
    """Health endpoint connects to live PostgreSQL without dependency overrides."""
    client = TestClient(app)
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "connected"

