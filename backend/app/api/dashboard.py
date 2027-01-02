"""Figures of the dashboard."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.dashboard import DashboardSummaryOut
from app.services.dashboard_service import dashboard_summary

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummaryOut)
def dashboard_summary_endpoint(
    current_user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DashboardSummaryOut:
    """Parts that the user may not see are null."""
    return dashboard_summary(db, user=current_user, scope=scope)
