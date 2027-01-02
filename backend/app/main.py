"""FastAPI application entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, SQLAlchemyError

from app.api.accounting import router as accounting_router
from app.api.assemblies import router as assemblies_router
from app.api.attachments import router as attachments_router
from app.api.auth import router as auth_router
from app.api.banking import router as banking_router
from app.api.barcodes import router as barcodes_router
from app.api.boms import router as boms_router
from app.api.branches import router as branches_router
from app.api.brands import router as brands_router
from app.api.cash import (
    branch_days_router,
    counters_router,
    drawers_router,
    payment_modes_router,
)
from app.api.cash_book import router as cash_book_router
from app.api.categories import router as categories_router
from app.api.dashboard import router as dashboard_router
from app.api.disassembly import router as disassembly_router
from app.api.expenses import router as expenses_router
from app.api.financial_reports import router as financial_reports_router
from app.api.fixed_assets import router as fixed_assets_router
from app.api.health import router as health_router
from app.api.inventory import router as inventory_router
from app.api.items import router as items_router
from app.api.locations import router as locations_router
from app.api.logos import router as logos_router
from app.api.manufacturing import router as manufacturing_router
from app.api.movements import router as movements_router
from app.api.opening_import import router as opening_import_router
from app.api.payables import router as payables_router
from app.api.pos import router as pos_router
from app.api.prices import router as prices_router
from app.api.prices import tiers_router as price_tiers_router
from app.api.prints import router as prints_router
from app.api.promotions import router as promotions_router
from app.api.purchase_orders import router as purchase_orders_router
from app.api.recipients import router as recipients_router
from app.api.recurring import router as recurring_router
from app.api.reports import router as reports_router
from app.api.roles import permissions_router
from app.api.roles import router as roles_router
from app.api.sales import router as sales_router
from app.api.serials import router as serials_router
from app.api.service_subscriptions import router as service_subscriptions_router
from app.api.settings import router as settings_router
from app.api.shipments import router as shipments_router
from app.api.stock_counts import router as stock_counts_router
from app.api.transfers import router as transfers_router
from app.api.users import router as users_router
from app.api.variant_groups import router as variant_groups_router
from app.api.vendor_advances import router as vendor_advances_router
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.exceptions import AppError
from app.core.logging import configure_logging
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    ensure_fiscal_year_of_today,
)
from app.services.auth_service import bootstrap_admin_if_configured
from app.services.role_service import ensure_system_roles

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize structured logging and bootstrap initial admin if configured."""
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info("Starting %s in %s mode", settings.app_name, settings.app_env)
    try:
        with SessionLocal() as db:
            ensure_system_roles(db)
            bootstrap_admin_if_configured(db)
            bootstrap_accounting_defaults(db)
            ensure_fiscal_year_of_today(db)
            db.commit()
    except SQLAlchemyError as exc:
        logger.warning(
            "Skipping admin/accounting bootstrap during startup: %s",
            exc.__class__.__name__,
        )
    yield
    logger.info("Shutting down %s", settings.app_name)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )

    # Added before CORS, so CORS wraps it and a 413 stays readable for the browser.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        content = {"detail": exc.message}
        if exc.code is not None:
            content["code"] = exc.code
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.exception_handler(DataError)
    async def handle_too_large_number(_request: Request, exc: DataError) -> JSONResponse:
        """A sum that does not fit its column (the lines were checked one by one)."""
        if getattr(exc.orig, "sqlstate", None) != "22003":  # numeric_value_out_of_range
            raise exc
        return JSONResponse(status_code=422, content={"detail": "An amount is too large"})

    app.include_router(health_router, prefix="/api")
    app.include_router(auth_router, prefix="/api")
    app.include_router(boms_router, prefix="/api")
    app.include_router(users_router, prefix="/api")
    app.include_router(roles_router, prefix="/api")
    app.include_router(permissions_router, prefix="/api")
    app.include_router(branches_router, prefix="/api")
    app.include_router(categories_router, prefix="/api")
    app.include_router(brands_router, prefix="/api")
    app.include_router(locations_router, prefix="/api")
    app.include_router(items_router, prefix="/api")
    app.include_router(variant_groups_router, prefix="/api")
    app.include_router(prices_router, prefix="/api")
    app.include_router(price_tiers_router, prefix="/api")
    app.include_router(promotions_router, prefix="/api")
    app.include_router(inventory_router, prefix="/api")
    app.include_router(dashboard_router, prefix="/api")
    app.include_router(manufacturing_router, prefix="/api")
    app.include_router(assemblies_router, prefix="/api")
    app.include_router(disassembly_router, prefix="/api")
    app.include_router(serials_router, prefix="/api")
    app.include_router(barcodes_router, prefix="/api")
    app.include_router(recipients_router, prefix="/api")
    app.include_router(purchase_orders_router, prefix="/api")
    app.include_router(shipments_router, prefix="/api")
    app.include_router(movements_router, prefix="/api")
    app.include_router(reports_router, prefix="/api")
    app.include_router(service_subscriptions_router, prefix="/api")
    app.include_router(settings_router, prefix="/api")
    app.include_router(accounting_router, prefix="/api")
    app.include_router(opening_import_router, prefix="/api")
    app.include_router(payables_router, prefix="/api")
    app.include_router(expenses_router, prefix="/api")
    app.include_router(sales_router, prefix="/api")
    app.include_router(transfers_router, prefix="/api")
    app.include_router(stock_counts_router, prefix="/api")
    app.include_router(banking_router, prefix="/api")
    app.include_router(recurring_router, prefix="/api")
    app.include_router(fixed_assets_router, prefix="/api")
    app.include_router(financial_reports_router, prefix="/api")
    app.include_router(vendor_advances_router, prefix="/api")
    app.include_router(attachments_router, prefix="/api")
    app.include_router(counters_router, prefix="/api")
    app.include_router(payment_modes_router, prefix="/api")
    app.include_router(drawers_router, prefix="/api")
    app.include_router(branch_days_router, prefix="/api")
    app.include_router(pos_router, prefix="/api")
    app.include_router(prints_router, prefix="/api")
    app.include_router(logos_router, prefix="/api")
    app.include_router(cash_book_router, prefix="/api")
    return app


app = create_app()
