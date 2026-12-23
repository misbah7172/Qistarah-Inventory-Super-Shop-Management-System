"""The ERP demo seeder runs end-to-end on the test DB and leaves every ledger reconciled."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

import app.seed_erp_demo as seeder
from app.domain.enums import UserRole
from tests.conftest import make_user
from tests.test_erp_phase2_purchasing_ap_expenses import _make_role_client
from tests.test_erp_phase3_sales_ar_quotations import _assert_all_reconciled


@pytest.mark.skipif(
    date.today() < date(seeder.Y, 12, 18) or date.today().year != seeder.Y,
    reason="demo dataset is dated within fiscal year 2026",
)
def test_erp_demo_seeder_is_consistent_and_idempotent(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = client  # installs the get_db override pointing at the test database
    make_user(db_session, username="seed_admin", role=UserRole.ADMIN)
    make_user(db_session, username="seed_mgr", role=UserRole.INVENTORY_MANAGER)
    test_sessions = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(seeder, "SessionLocal", test_sessions)

    seeder.seed()
    seeder.seed()  # second run is a no-op

    admin_c = _make_role_client("seed_admin")
    _assert_all_reconciled(admin_c)
    ap = admin_c.get("/api/payables/reconcile").json()
    assert ap["is_ap_reconciled"] and ap["is_grni_reconciled"], ap
    bs = admin_c.get("/api/reports/balance-sheet").json()
    assert bs["is_balanced"] is True
    assert admin_c.get("/api/reports/ar-aging").json()["ties_to_gl"] is True
    assert admin_c.get("/api/reports/ap-aging").json()["ties_to_gl"] is True
    inv = admin_c.get("/api/inventory/reconcile").json()
    assert inv["is_reconciled"] is True, inv
    assert len(admin_c.get("/api/fixed-assets").json()) == 5
    assert len(admin_c.get("/api/sales/quotations").json()) == 5
