"""Stock operations and balance routes."""

import uuid

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.core.exceptions import AppError
from app.domain.enums import BatchStatus, StockAdjustmentStatus
from app.domain.permissions import has_permission
from app.models.auth import User
from app.schemas.accounting import CsvImportRequest, ImportCheckOut
from app.schemas.batches import (
    BatchCorrectRequest,
    BatchMoveOut,
    BatchMoveRequest,
    BatchOut,
    BatchStockOut,
    BatchSummaryOut,
)
from app.schemas.common import PaginatedResponse
from app.schemas.inventory import (
    BalanceOut,
    ReceiveStockRequest,
    ReconciliationResponse,
    StockAdjustmentApproveRequest,
    StockAdjustmentCreateRequest,
    StockAdjustmentOut,
    StockAdjustmentReasonOut,
    StockAdjustmentRejectRequest,
    StockAdjustmentReverseRequest,
    StockMovementOut,
    TransferStockRequest,
)
from app.schemas.reorder import (
    LowStockRowOut,
    LowStockSummaryOut,
    ReorderImportOut,
    ReorderSettingOut,
    ReorderSettingsRequest,
    ReorderSettingsSavedOut,
)
from app.services.batch_tracking_service import (
    batch_summary,
    correct_batch,
    list_batches,
    move_between_batches,
)
from app.services.cost_redaction import assert_can_write_costs, can_see_costs
from app.services.inventory_service import (
    list_item_balances,
    receive_stock,
    reconcile_balances,
    stock_value_check,
)
from app.services.reorder_import_service import (
    check_reorder_csv,
    export_reorder_csv,
    import_reorder_csv,
)
from app.services.reorder_service import (
    list_low_stock,
    list_reorder_settings,
    low_stock_summary,
    save_branch_settings,
)
from app.services.stock_adjustment_service import (
    approve_adjustment_request,
    cancel_adjustment_request,
    create_adjustment_request,
    get_adjustment_request,
    list_adjustment_reasons,
    list_adjustment_requests,
    reject_adjustment_request,
    reverse_adjustment_request,
)

router = APIRouter(prefix="/inventory", tags=["inventory"], route_class=cost_redacting_route())


@router.get("/balances", response_model=list[BalanceOut])
def get_balances_endpoint(
    item_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BalanceOut]:
    return list_item_balances(db, item_id=item_id, location_id=location_id, scope=scope)


@router.post("/receive", response_model=StockMovementOut, status_code=status.HTTP_201_CREATED)
def receive_stock_endpoint(
    payload: ReceiveStockRequest,
    current_user: User = Depends(require_permission("stock:receive")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockMovementOut:
    assert_can_write_costs(payload, current_user)
    return receive_stock(
        db, payload, actor_id=current_user.id, actor_role=current_user, scope=scope
    )


@router.get("/adjustments", response_model=list[StockAdjustmentOut])
def list_adjustments_endpoint(
    status_filter: StockAdjustmentStatus | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    _user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[StockAdjustmentOut]:
    return list_adjustment_requests(
        db,
        status_filter=status_filter.value if status_filter else None,
        limit=limit,
        scope=scope,
    )


@router.post(
    "/adjustments",
    response_model=StockAdjustmentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_adjustment_endpoint(
    payload: StockAdjustmentCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return create_adjustment_request(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.get("/adjustment-reasons", response_model=list[StockAdjustmentReasonOut])
def list_adjustment_reasons_endpoint(
    _user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[StockAdjustmentReasonOut]:
    """Reasons with the account each one posts to by default."""
    return list_adjustment_reasons(db)


@router.get("/adjustments/{adjustment_id}", response_model=StockAdjustmentOut)
def get_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    _user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return get_adjustment_request(db, adjustment_id, scope=scope)


@router.post("/adjustments/{adjustment_id}/approve", response_model=StockAdjustmentOut)
def approve_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    payload: StockAdjustmentApproveRequest | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:adjust")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return approve_adjustment_request(
        db,
        adjustment_id,
        decision_notes=payload.decision_notes if payload else None,
        offset_account_id=payload.offset_account_id if payload else None,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/adjustments/{adjustment_id}/reverse", response_model=StockAdjustmentOut)
def reverse_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    payload: StockAdjustmentReverseRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("stock:adjust")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return reverse_adjustment_request(
        db,
        adjustment_id,
        reason=payload.reason,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/adjustments/{adjustment_id}/reject", response_model=StockAdjustmentOut)
def reject_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    payload: StockAdjustmentRejectRequest,
    current_user: User = Depends(require_permission("stock:adjust")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return reject_adjustment_request(
        db,
        adjustment_id,
        decision_notes=payload.decision_notes,
        actor_id=current_user.id,
        scope=scope,
    )


@router.post("/adjustments/{adjustment_id}/cancel", response_model=StockAdjustmentOut)
def cancel_adjustment_endpoint(
    adjustment_id: uuid.UUID,
    current_user: User = Depends(require_permission("stock:adjust_request")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockAdjustmentOut:
    return cancel_adjustment_request(
        db,
        adjustment_id,
        actor_id=current_user.id,
        scope=scope,
        is_admin=has_permission(current_user, "stock:adjust"),
    )


@router.post(
    "/transfer",
    response_model=list[StockMovementOut],
    status_code=status.HTTP_410_GONE,
)
def transfer_stock_endpoint(
    _payload: TransferStockRequest,
    _current_user: User = Depends(require_permission("stock:transfer")),  # noqa: B008
    _db: Session = Depends(get_db),  # noqa: B008
) -> list[StockMovementOut]:
    raise AppError(
        "Direct instantaneous transfers are disabled; "
        "use POST /api/transfers Dispatch -> In-Transit -> Receive workflow.",
        status_code=410,
    )


@router.get("/batches", response_model=PaginatedResponse[BatchStockOut])
def list_batches_endpoint(
    item_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    status: list[BatchStatus] = Query(default=[], max_length=4),  # noqa: B008
    search: str | None = Query(default=None, max_length=160),
    in_stock: bool = True,
    sort: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=25, ge=1, le=200),
    current_user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[BatchStockOut]:
    """Batches per location, in the order in which they are sold."""
    rows, total = list_batches(
        db,
        scope=scope,
        item_id=item_id,
        location_id=location_id,
        statuses=status,
        search=search,
        in_stock=in_stock,
        sort=sort,
        can_see_costs=can_see_costs(current_user),
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(items=rows, total=total, page=page, page_size=page_size)


@router.get("/batches/summary", response_model=BatchSummaryOut)
def batch_summary_endpoint(
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BatchSummaryOut:
    return batch_summary(db, scope=scope)


@router.post("/batches/move", response_model=BatchMoveOut, status_code=201)
def move_between_batches_endpoint(
    payload: BatchMoveRequest,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=128
    ),
    current_user: User = Depends(require_permission("stock:batches")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BatchMoveOut:
    """Put goods of one location into the batch they really belong to."""
    return move_between_batches(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.patch("/batches/{batch_id}", response_model=BatchOut)
def correct_batch_endpoint(
    batch_id: uuid.UUID,
    payload: BatchCorrectRequest,
    current_user: User = Depends(require_permission("stock:batch_correct")),  # noqa: B008
    # One batch is the same in every branch; a later date makes expired goods sellable.
    _group: User = Depends(require_permission("branches:all")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BatchOut:
    return correct_batch(db, batch_id, payload, actor_id=current_user.id)


@router.get("/low-stock", response_model=PaginatedResponse[LowStockRowOut])
def low_stock_endpoint(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[LowStockRowOut]:
    """Items at or below their reorder level, one row per item and branch."""
    rows, total = list_low_stock(db, scope=scope, page=page, page_size=page_size)
    return PaginatedResponse(items=rows, total=total, page=page, page_size=page_size)


@router.get("/low-stock/summary", response_model=LowStockSummaryOut)
def low_stock_summary_endpoint(
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> LowStockSummaryOut:
    return low_stock_summary(db, scope=scope)


@router.get("/reorder-settings", response_model=PaginatedResponse[ReorderSettingOut])
def list_reorder_settings_endpoint(
    item_id: uuid.UUID | None = None,
    search: str | None = Query(default=None, max_length=160),
    only_own: bool = False,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[ReorderSettingOut]:
    """All stock items in the active branch, or one item (``item_id``) in every branch."""
    rows, total = list_reorder_settings(
        db,
        scope=scope,
        item_id=item_id,
        search=search,
        only_own=only_own,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse(items=rows, total=total, page=page, page_size=page_size)


@router.put("/reorder-settings", response_model=ReorderSettingsSavedOut)
def save_reorder_settings_endpoint(
    payload: ReorderSettingsRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReorderSettingsSavedOut:
    changed = save_branch_settings(db, payload.rows, actor_id=current_user.id, scope=scope)
    return ReorderSettingsSavedOut(changed=changed)


@router.post("/reorder-settings/import", response_model=ReorderImportOut)
def import_reorder_settings_endpoint(
    payload: CsvImportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReorderImportOut:
    return import_reorder_csv(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/reorder-settings/import/check", response_model=ImportCheckOut)
def check_reorder_settings_import_endpoint(
    payload: CsvImportRequest,
    _user: User = Depends(require_permission("items:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ImportCheckOut:
    """Every problem of the file; saves nothing."""
    return check_reorder_csv(db, payload, scope=scope)


@router.get("/reorder-settings/export")
def export_reorder_settings_endpoint(
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    return Response(
        content="\ufeff" + export_reorder_csv(db, scope=scope),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="reorder_levels.csv"'},
    )


@router.get("/reconcile", response_model=ReconciliationResponse)
def reconcile_endpoint(
    current_user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReconciliationResponse:
    result = reconcile_balances(db, scope)
    if can_see_costs(current_user) and has_permission(current_user, "accounting:read"):
        result.value = stock_value_check(db, scope)
    return result
