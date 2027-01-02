"""Pytest fixtures running against an isolated PostgreSQL test database.

``QISTARAH_TEST_DB`` picks another database (created when missing), so several pytest processes
can run side by side, each on its own database; see ``tests/run_parallel.py``.
"""

import os
import re
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import SessionLocal, get_db
from app.domain.enums import UserRole
from app.domain.permissions import LEGACY_ROLE_MAP
from app.main import app
from app.models.auth import User
from app.services.auth_service import create_user
from app.services.role_service import ensure_system_roles

TEST_DB_PREFIX = "qistarah_inventory_test"


def resolve_test_db_name(raw: str | None) -> str:
    """The schema is dropped at session start, so only clearly named test databases are allowed."""
    name = raw or TEST_DB_PREFIX
    if re.fullmatch(rf"{TEST_DB_PREFIX}[a-z0-9_]{{0,30}}", name) is None:
        raise RuntimeError(
            f"QISTARAH_TEST_DB must start with '{TEST_DB_PREFIX}' and use only a-z, 0-9 and _"
        )
    return name


TEST_DB_NAME = resolve_test_db_name(os.environ.get("QISTARAH_TEST_DB"))
_TEST_URL = make_url(get_settings().database_url).set(database=TEST_DB_NAME)
TEST_DATABASE_URL = _TEST_URL.render_as_string(hide_password=False)


def reset_schema(conn: Connection) -> None:
    """Empty the database this connection is really on, after checking its name there."""
    resolve_test_db_name(str(conn.scalar(text("SELECT current_database()"))))
    conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))


# Any fixed number; every pytest process on this server uses the same one.
RESET_LOCK = 7_203_911


@contextmanager
def one_reset_at_a_time() -> Generator[None, None, None]:
    """Dropping a schema locks every table and index in it (about 3,200 locks), and the server has
    room for two such drops: processes that start together wait here for each other. The lock is
    held in the maintenance database, because advisory locks belong to one database."""
    engine = create_engine(_TEST_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": RESET_LOCK})
            try:
                yield
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": RESET_LOCK})
    finally:
        engine.dispose()


def _ensure_test_database() -> None:
    admin = create_engine(_TEST_URL.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            known = text("SELECT 1 FROM pg_database WHERE datname = :name")
            if conn.scalar(known, {"name": TEST_DB_NAME}) is None:
                conn.execute(text(f'CREATE DATABASE "{TEST_DB_NAME}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def isolated_environment(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[None, None, None]:
    """Keep the whole session off the development database and attachment folder.

    ``SessionLocal`` (app startup, CLI, seeds) points at the test database, and the app's startup
    bootstrap is switched off: tests create the roles and accounts they need.
    """
    _ensure_test_database()
    engine = create_engine(TEST_DATABASE_URL, future=True)
    original_bind = SessionLocal.kw["bind"]
    SessionLocal.configure(bind=engine)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            get_settings(), "attachments_dir_raw", str(tmp_path_factory.mktemp("attachments"))
        )
        for name in (
            "ensure_system_roles",
            "bootstrap_admin_if_configured",
            "bootstrap_accounting_defaults",
        ):
            mp.setattr(f"app.main.{name}", lambda _db: None)
        yield
    SessionLocal.configure(bind=original_bind)
    engine.dispose()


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
        with one_reset_at_a_time(), eng.begin() as conn:
            reset_schema(conn)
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
                "default_negative_stock_account_id = NULL, "
                "default_samples_account_id = NULL, allow_negative_stock = false, "
                "print_language = 'en', company_name_bn = NULL, logo_id = NULL, "
                "default_payment_charge_account_id = NULL, "
                "default_cash_over_short_account_id = NULL, shop_day_ends_at = '06:00', "
                "near_expiry_days = 30, return_days = 7, "
                "accounting_go_live_date = NULL, scale_barcode_formats = '[]'"
            )
        )
        session.execute(text("UPDATE locations SET inventory_account_id = NULL"))
        session.execute(
            text(
                "TRUNCATE TABLE customer_refunds, customer_credit_uses, "
                "sales_return_lines, sales_returns, "
                "customer_payment_allocations, customer_payments, "
                "branch_day_closings, drawer_sessions, counters, payment_modes, "
                "pos_approvals, pos_held_bills, sales_invoice_lines, sales_invoices, promotions, "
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
                "stock_count_entries, stock_count_lines, stock_counts, "
                "stock_adjustment_lines, stock_adjustments, "
                "stock_cost_settlements, item_branch_settings, "
                "stock_movements, inventory_balances, item_prices, item_units, inventory_items, "
                "categories, brands, item_variant_groups, item_images, "
                "document_prints, audit_logs, user_sessions, login_attempts, users, "
                "role_permissions, roles "
                "RESTART IDENTITY CASCADE"
            )
        )
        # Keep the four seeded price groups.
        session.execute(text("DELETE FROM price_tiers WHERE NOT is_system"))
        session.execute(text("UPDATE price_tiers SET is_active = true, name = initcap(code)"))
        session.execute(text("UPDATE accounts SET parent_id = NULL"))
        session.execute(text("UPDATE branches SET safe_account_id = NULL"))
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
                "phone = NULL, invoice_prefix = NULL, vat_bin = NULL, logo_id = NULL, "
                "price_lock = false, "
                "is_head_office = true, is_active = true, safe_account_id = NULL "
                "WHERE code = 'HO'"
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


def older_fiscal_years(db: Session) -> None:
    """The system starts with the fiscal year of today only. For tests with dates since 2026."""
    from app.services.accounting_service import (
        _create_fiscal_year_periods,
        bootstrap_accounting_defaults,
    )

    bootstrap_accounting_defaults(db)
    for year in range(2026, date.today().year):
        _create_fiscal_year_periods(db, start_year=year, start_month=1, name=None)
    db.commit()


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
