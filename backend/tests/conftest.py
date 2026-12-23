"""Pytest fixtures running against isolated PostgreSQL test database."""

from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import get_db
from app.domain.enums import UserRole
from app.domain.permissions import LEGACY_ROLE_MAP
from app.main import app
from app.models.auth import User
from app.services.auth_service import create_user
from app.services.role_service import ensure_system_roles

TEST_DATABASE_URL = (
    make_url(get_settings().database_url)
    .set(database="qistarah_inventory_test")
    .render_as_string(hide_password=False)
)


@pytest.fixture(scope="session")
def test_engine():  # type: ignore[no-untyped-def]
    """Run Alembic migrations against the isolated test PostgreSQL database."""
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)

    settings = get_settings()
    original_url = settings.database_url
    settings.database_url = TEST_DATABASE_URL
    try:
        # Reset public schema cleanly at session start so schema always matches migrations.
        eng = create_engine(TEST_DATABASE_URL, future=True)
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
        command.upgrade(cfg, "head")
        yield eng
        eng.dispose()
    finally:
        settings.database_url = original_url


@pytest.fixture()
def db_session(test_engine) -> Generator[Session, None, None]:  # type: ignore[no-untyped-def]
    """Provide a clean DB session per test by truncating mutable tables beforehand."""
    testing_session_local = sessionmaker(
        bind=test_engine, autoflush=False, expire_on_commit=False
    )
    with testing_session_local() as session:
        session.execute(
            text(
                "UPDATE system_settings SET "
                "default_inventory_account_id = NULL, "
                "default_inventory_in_transit_account_id = NULL, "
                "default_grni_account_id = NULL, "
                "default_ap_account_id = NULL, default_ar_account_id = NULL, "
                "default_sales_account_id = NULL, default_cogs_account_id = NULL, "
                "default_opening_equity_account_id = NULL, "
                "default_retained_earnings_account_id = NULL, "
                "default_inventory_adj_account_id = NULL, default_bank_account_id = NULL, "
                "default_ppv_account_id = NULL, default_unbilled_clearing_account_id = NULL, "
                "default_sni_account_id = NULL, default_sales_returns_account_id = NULL, "
                "default_interbranch_clearing_account_id = NULL, "
                "accounting_go_live_date = NULL"
            )
        )
        session.execute(text("UPDATE locations SET inventory_account_id = NULL"))
        session.execute(
            text(
                "TRUNCATE TABLE sales_return_lines, sales_returns, "
                "customer_payment_allocations, customer_payments, "
                "sales_invoice_lines, sales_invoices, "
                "quotation_lines, quotations, "
                "purchase_return_lines, purchase_returns, "
                "expense_lines, expenses, "
                "vendor_payment_allocations, vendor_payments, "
                "vendor_bill_lines, vendor_bills, "
                "opening_import_batches, journal_lines, journal_entries, "
                "accounting_periods, fiscal_years, "
                "purchase_order_receipt_lines, purchase_order_receipts, "
                "purchase_order_items, purchase_orders, "
                "shipment_return_items, shipment_returns, "
                "shipment_tracking_events, shipment_serials, shipment_items, shipments, "
                "recipient_addresses, recipients, "
                "disassembly_recoveries, disassembly_records, "
                "barcodes, serial_genealogy, assembly_consumptions, "
                "serial_units, assembly_batches, idempotency_keys, serial_sequences, "
                "bom_lines, bom_headers, factory_module_compositions, "
                "stock_transfer_receipt_lines, stock_transfer_receipts, "
                "stock_transfer_lines, stock_transfers, "
                "stock_adjustment_lines, stock_adjustments, "
                "stock_movements, inventory_balances, inventory_items, "
                "categories, audit_logs, user_sessions, login_attempts, users, "
                "role_permissions, roles "
                "RESTART IDENTITY CASCADE"
            )
        )
        session.execute(text("UPDATE accounts SET parent_id = NULL"))
        session.execute(text("DELETE FROM accounts"))
        # Ensure any custom non-MAIN test locations are removed while keeping seeded MAIN.
        session.execute(text("DELETE FROM locations WHERE code <> 'MAIN'"))
        # Keep only the migration-seeded head office branch (user_branches went with users).
        session.execute(
            text(
                "UPDATE locations SET branch_id = (SELECT id FROM branches WHERE code = 'HO') "
                "WHERE code = 'MAIN'"
            )
        )
        session.execute(text("DELETE FROM branches WHERE code <> 'HO'"))
        session.execute(
            text(
                "UPDATE branches SET name = 'Head Office', name_bn = NULL, address = NULL, "
                "phone = NULL, invoice_prefix = NULL, vat_bin = NULL, price_lock = false, "
                "is_head_office = true, is_active = true WHERE code = 'HO'"
            )
        )
        session.commit()
        # Roles went with the truncation: reseed the system roles from the catalogue seed.
        ensure_system_roles(session)
        yield session


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    """FastAPI TestClient wired to the isolated test DB session."""

    def override_get_db() -> Generator[Session, None, None]:
        try:
            yield db_session
        except Exception:
            db_session.rollback()
            raise

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as tc:
            yield tc
    finally:
        app.dependency_overrides.clear()


def make_user(
    db: Session,
    *,
    username: str,
    role: UserRole | str,
    password: str = "StrongPass123!",
) -> User:
    """Create a user holding a role given as a legacy ``UserRole`` or a role code."""
    code = LEGACY_ROLE_MAP.get(str(role), str(role))
    return create_user(
        db,
        username=username,
        email=f"{username}@qistarah.test",
        full_name=username.title(),
        password=password,
        role_code=code,
        actor_id=None,
    )


def login_client(
    client: TestClient, username: str, password: str = "StrongPass123!"
) -> dict[str, str]:
    """Sign in via API and return headers containing the CSRF token."""
    resp = client.post("/api/auth/login", json={"identifier": username, "password": password})
    assert resp.status_code == 200, resp.text
    csrf_token = client.cookies.get("qistarah_csrf")
    assert csrf_token
    return {"X-CSRF-Token": csrf_token}


def set_role_permissions(
    db: Session,
    role: UserRole | str,
    *,
    add: set[str] | frozenset[str] = frozenset(),
    remove: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Edit a role's DB permissions (system roles are reseeded before every test)."""
    from app.models.role import RolePermission
    from app.services.role_service import get_role_by_code

    target = get_role_by_code(db, LEGACY_ROLE_MAP.get(str(role), str(role)))
    current = target.permission_codes
    target.permissions = [p for p in target.permissions if p.permission not in remove]
    for code in sorted(set(add) - current):
        target.permissions.append(RolePermission(permission=code))
    db.commit()
