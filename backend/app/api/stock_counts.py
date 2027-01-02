"""Stock take routes. Counters need only ``stock:count``: no ``items:read`` and no
``barcodes:scan``, so a role for strictly blind counting can hold nothing else."""

import uuid

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import (
    BranchScope,
    get_branch_scope,
    require_any_permission,
    require_permission,
)
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.domain.enums import StockCountStatus
from app.models.auth import User
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.common import PaginatedResponse
from app.schemas.stock_counts import (
    CountApproveRequest,
    CountEntriesRequest,
    CountItemOut,
    CountItemsRequest,
    CountLineOut,
    CountProblemOut,
    CountReasonRequest,
    CountReviewOut,
    CountSavedOut,
    CountScanOut,
    CountScanRequest,
    CountSheetOut,
    CountStartRequest,
    LineFilter,
    OpenCountItemOut,
    OpenCountLineOut,
    ReviewFilter,
    StockCountDetailOut,
    StockCountOut,
)
from app.services import stock_count_service as service
from app.services.cost_redaction import can_see_costs, redact_costs
from app.services.stock_count_review import CSV_COLUMNS

router = APIRouter(
    prefix="/stock-counts", tags=["stock-counts"], route_class=cost_redacting_route()
)

_count = require_permission("stock:count")
_approve = require_permission("stock:count_approve")
_either = require_any_permission("stock:count", "stock:count_approve")


@router.get("", response_model=PaginatedResponse[StockCountOut])
def list_counts_endpoint(
    status_filter: StockCountStatus | None = Query(default=None, alias="status"),  # noqa: B008
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=25, ge=1, le=100),
    _user: User = Depends(_either),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[StockCountOut]:
    rows, total = service.list_counts(
        db, scope=scope, status=status_filter, page=page, page_size=page_size
    )
    return PaginatedResponse(items=rows, total=total, page=page, page_size=page_size)


@router.post("", response_model=StockCountDetailOut, status_code=status.HTTP_201_CREATED)
def start_count_endpoint(
    payload: CountStartRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    current_user: User = Depends(_count),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockCountDetailOut:
    return service.start_count(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.get("/{count_id}", response_model=StockCountDetailOut)
def get_count_endpoint(
    count_id: uuid.UUID,
    current_user: User = Depends(_either),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockCountDetailOut:
    return service.get_count(db, count_id, user_id=current_user.id, scope=scope)


@router.get(
    "/{count_id}/lines",
    response_model=PaginatedResponse[OpenCountLineOut] | PaginatedResponse[CountLineOut],
)
def list_lines_endpoint(
    count_id: uuid.UUID,
    filter_by: LineFilter = Query(default="all", alias="filter"),  # noqa: B008
    search: str | None = Query(default=None, max_length=160),
    category_id: uuid.UUID | None = None,
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=100, ge=1, le=200),
    current_user: User = Depends(_either),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[OpenCountLineOut] | PaginatedResponse[CountLineOut]:
    rows, total, with_stock = service.list_lines(
        db,
        count_id,
        viewer=current_user,
        scope=scope,
        wanted=filter_by,
        search=search,
        category_id=category_id,
        page=page,
        page_size=page_size,
    )
    schema = PaginatedResponse[OpenCountLineOut] if with_stock else PaginatedResponse[CountLineOut]
    return schema(items=rows, total=total, page=page, page_size=page_size)  # type: ignore[arg-type]


@router.get("/{count_id}/items/{item_id}", response_model=OpenCountItemOut | CountItemOut)
def get_count_item_endpoint(
    count_id: uuid.UUID,
    item_id: uuid.UUID,
    current_user: User = Depends(_either),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CountItemOut | OpenCountItemOut:
    return service.get_count_item(db, count_id, item_id, user=current_user, scope=scope)


@router.get("/{count_id}/sheet", response_model=CountSheetOut)
def count_sheet_endpoint(
    count_id: uuid.UUID,
    only_open: bool = False,
    category_id: uuid.UUID | None = None,
    _user: User = Depends(_either),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CountSheetOut:
    """Rows of the paper sheet; never with a system quantity."""
    return service.count_sheet(
        db, count_id, scope=scope, only_open=only_open, category_id=category_id
    )


@router.post("/{count_id}/scan", response_model=CountScanOut)
def scan_endpoint(
    count_id: uuid.UUID,
    payload: CountScanRequest,
    current_user: User = Depends(_count),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CountScanOut:
    return service.scan_for_count(
        db, count_id, payload.code, user=current_user, scope=scope
    )


@router.post("/{count_id}/entries", response_model=CountSavedOut)
def save_entries_endpoint(
    count_id: uuid.UUID,
    payload: CountEntriesRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    current_user: User = Depends(_count),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CountSavedOut:
    return service.save_entries(
        db,
        count_id,
        payload,
        actor_id=current_user.id,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post(
    "/{count_id}/entries/{entry_id}/void", response_model=OpenCountItemOut | CountItemOut
)
def void_entry_endpoint(
    count_id: uuid.UUID,
    entry_id: uuid.UUID,
    payload: CountReasonRequest,
    current_user: User = Depends(_count),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CountItemOut | OpenCountItemOut:
    return service.void_entry(
        db, count_id, entry_id, reason=payload.reason, actor=current_user, scope=scope
    )


@router.get("/{count_id}/problems", response_model=list[CountProblemOut])
def problems_endpoint(
    count_id: uuid.UUID,
    _user: User = Depends(_either),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[CountProblemOut]:
    return service.count_problems(db, count_id, scope=scope)


@router.post("/{count_id}/submit", response_model=StockCountDetailOut)
def submit_endpoint(
    count_id: uuid.UUID,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    current_user: User = Depends(_count),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockCountDetailOut:
    return service.submit_count(
        db, count_id, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.get("/{count_id}/review", response_model=CountReviewOut)
def review_endpoint(
    count_id: uuid.UUID,
    filter_by: ReviewFilter = Query(default="all", alias="filter"),  # noqa: B008
    search: str | None = Query(default=None, max_length=160),
    sort: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=100, ge=1, le=200),
    current_user: User = Depends(_approve),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> CountReviewOut:
    return service.review_count(
        db,
        count_id,
        user_id=current_user.id,
        scope=scope,
        wanted=filter_by,
        search=search,
        sort=sort,
        can_see_costs=can_see_costs(current_user),
        page=page,
        page_size=page_size,
    )


@router.get("/{count_id}/review.csv")
def review_csv_endpoint(
    count_id: uuid.UUID,
    current_user: User = Depends(_approve),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    number, rows = service.review_rows(db, count_id, scope=scope)
    content = dict_rows_to_csv(
        redact_costs(rows, current_user), fieldnames=CSV_COLUMNS
    )
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{number}.csv"'},
    )


@router.post("/{count_id}/send-back", response_model=StockCountDetailOut)
def send_back_endpoint(
    count_id: uuid.UUID,
    payload: CountItemsRequest,
    current_user: User = Depends(_approve),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockCountDetailOut:
    return service.send_back(
        db,
        count_id,
        item_ids=payload.item_ids,
        reason=payload.reason,
        actor_id=current_user.id,
        scope=scope,
    )


@router.post("/{count_id}/leave-out", response_model=StockCountDetailOut)
def leave_out_endpoint(
    count_id: uuid.UUID,
    payload: CountItemsRequest,
    current_user: User = Depends(_approve),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockCountDetailOut:
    return service.leave_out(
        db,
        count_id,
        item_ids=payload.item_ids,
        reason=payload.reason,
        actor_id=current_user.id,
        scope=scope,
    )


@router.post("/{count_id}/approve", response_model=StockCountDetailOut)
def approve_endpoint(
    count_id: uuid.UUID,
    payload: CountApproveRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    current_user: User = Depends(_approve),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockCountDetailOut:
    return service.approve_count(
        db,
        count_id,
        payload,
        actor_id=current_user.id,
        actor_role=current_user,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/{count_id}/cancel", response_model=StockCountDetailOut)
def cancel_endpoint(
    count_id: uuid.UUID,
    payload: CountReasonRequest,
    current_user: User = Depends(_either),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> StockCountDetailOut:
    return service.cancel_count(
        db,
        count_id,
        reason=payload.reason,
        actor_id=current_user.id,
        actor_role=current_user,
        scope=scope,
    )
