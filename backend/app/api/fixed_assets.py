"""ERP Phase 5c fixed assets API: register, depreciation runs, disposal."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.fixed_assets import (
    DepreciationPreviewOut,
    DepreciationRunOut,
    DepreciationRunRequest,
    DepreciationRunReverseRequest,
    FixedAssetCreateRequest,
    FixedAssetDisposeRequest,
    FixedAssetOut,
    FixedAssetUpdateRequest,
    FixedAssetVoidRequest,
    ScheduleLineOut,
)
from app.services import fixed_asset_service as svc

router = APIRouter(prefix="/fixed-assets", tags=["fixed-assets"])


@router.get("", response_model=list[FixedAssetOut])
def list_assets_endpoint(
    status_filter: str | None = Query(default=None, alias="status"),
    _user: User = Depends(require_permission("fixed_assets:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[FixedAssetOut]:
    return svc.list_assets(db, status_filter=status_filter, scope=scope)


@router.post("", response_model=FixedAssetOut, status_code=status.HTTP_201_CREATED)
def create_asset_endpoint(
    payload: FixedAssetCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("fixed_assets:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FixedAssetOut:
    return svc.create_asset(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.get("/depreciation/runs", response_model=list[DepreciationRunOut])
def list_runs_endpoint(
    _user: User = Depends(require_permission("fixed_assets:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[DepreciationRunOut]:
    return svc.list_runs(db, scope=scope)


@router.get("/depreciation/preview", response_model=DepreciationPreviewOut)
def preview_endpoint(
    period_end: date,
    _user: User = Depends(require_permission("fixed_assets:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DepreciationPreviewOut:
    return svc.preview_depreciation(db, period_end, scope=scope)


@router.post(
    "/depreciation/run",
    response_model=list[DepreciationRunOut],
    status_code=status.HTTP_201_CREATED,
)
def run_endpoint(
    payload: DepreciationRunRequest,
    current_user: User = Depends(require_permission("fixed_assets:depreciate")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[DepreciationRunOut]:
    return svc.run_depreciation(
        db, payload.period_end, actor_id=current_user.id, scope=scope
    )


@router.post("/depreciation/runs/{run_id}/reverse", response_model=DepreciationRunOut)
def reverse_run_endpoint(
    run_id: uuid.UUID,
    payload: DepreciationRunReverseRequest,
    current_user: User = Depends(require_permission("fixed_assets:depreciate")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> DepreciationRunOut:
    return svc.reverse_run(db, run_id, payload, actor_id=current_user.id, scope=scope)


@router.get("/{asset_id}", response_model=FixedAssetOut)
def get_asset_endpoint(
    asset_id: uuid.UUID,
    _user: User = Depends(require_permission("fixed_assets:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FixedAssetOut:
    return svc.get_asset(db, asset_id, scope=scope)


@router.get("/{asset_id}/schedule", response_model=list[ScheduleLineOut])
def schedule_endpoint(
    asset_id: uuid.UUID,
    _user: User = Depends(require_permission("fixed_assets:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ScheduleLineOut]:
    return svc.get_schedule(db, asset_id, scope=scope)


@router.patch("/{asset_id}", response_model=FixedAssetOut)
def update_asset_endpoint(
    asset_id: uuid.UUID,
    payload: FixedAssetUpdateRequest,
    current_user: User = Depends(require_permission("fixed_assets:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FixedAssetOut:
    return svc.update_asset(
        db, asset_id, payload, actor_id=current_user.id, scope=scope
    )


@router.post("/{asset_id}/dispose", response_model=FixedAssetOut)
def dispose_endpoint(
    asset_id: uuid.UUID,
    payload: FixedAssetDisposeRequest,
    current_user: User = Depends(require_permission("fixed_assets:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FixedAssetOut:
    return svc.dispose_asset(
        db, asset_id, payload, actor_id=current_user.id, scope=scope
    )


@router.post("/{asset_id}/undo-disposal", response_model=FixedAssetOut)
def undo_disposal_endpoint(
    asset_id: uuid.UUID,
    payload: FixedAssetVoidRequest,
    current_user: User = Depends(require_permission("fixed_assets:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FixedAssetOut:
    return svc.undo_disposal(
        db, asset_id, payload, actor_id=current_user.id, scope=scope
    )


@router.post("/{asset_id}/void", response_model=FixedAssetOut)
def void_endpoint(
    asset_id: uuid.UUID,
    payload: FixedAssetVoidRequest,
    current_user: User = Depends(require_permission("fixed_assets:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FixedAssetOut:
    return svc.void_asset(db, asset_id, payload, actor_id=current_user.id, scope=scope)
