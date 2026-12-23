"""Health check endpoints for liveness and PostgreSQL readiness."""

import logging

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["health"])


class HealthResponse(BaseModel):
    """Health check response schema."""

    status: str
    app: str
    environment: str
    database: str


@router.get("", response_model=HealthResponse)
def health_check(
    response: Response,
    db: Session = Depends(get_db),  # noqa: B008
) -> HealthResponse:
    """Verify application readiness and PostgreSQL connectivity."""
    settings = get_settings()
    try:
        db.execute(text("SELECT 1"))
        db_status = "connected"
    except SQLAlchemyError as exc:
        logger.warning("Database health check failed: %s", exc.__class__.__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthResponse(
            status="degraded",
            app=settings.app_name,
            environment=settings.app_env,
            database="unreachable",
        )

    return HealthResponse(
        status="ok",
        app=settings.app_name,
        environment=settings.app_env,
        database=db_status,
    )
