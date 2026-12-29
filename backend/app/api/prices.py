"""Price list routes: dated prices per tier, branch and unit; CSV; price groups; item lock."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.core.exceptions import ValidationDomainError
from app.models.auth import User
from app.models.price import PriceTier
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.common import PaginatedResponse
from app.schemas.prices import (
    MAX_IMPORT_BYTES,
    PriceBulkRequest,
    PriceHistoryOut,
    PriceImportOut,
    PriceImportRequest,
    PriceItemOut,
    PriceLockOut,
    PriceLockRequest,
    PriceResolveRequest,
    PriceSaveOut,
    PriceTierCreateRequest,
    PriceTierOut,
    PriceTierUpdateRequest,
    ResolvedPriceOut,
)
from app.services.price_list_service import (
    CSV_COLUMNS,
    TOO_MANY_TO_EXPORT,
    bulk_save_prices,
    create_price_tier,
    import_prices,
    item_unlock_conflicts,
    list_price_tiers,
    list_prices,
    price_export_rows,
    price_history,
    resolve_prices,
    set_price_lock,
    update_price_tier,
    validate_price_import,
)

# Minimum prices are cut out of every answer for users without costs:read.
router = APIRouter(prefix="/prices", tags=["prices"], route_class=cost_redacting_route())
tiers_router = APIRouter(prefix="/price-tiers", tags=["prices"])


@router.get("", response_model=PaginatedResponse[PriceItemOut])
def list_prices_endpoint(
    tier_id: uuid.UUID | None = None,
    branch_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    search: str | None = Query(default=None, max_length=200),
    on_date: date | None = None,
    page: int = Query(default=1, ge=1, le=100_000),
    page_size: int = Query(default=50, ge=1, le=200),
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[PriceItemOut]:
    """Prices of one tier (default retail) and one branch (default head office)."""
    items, total = list_prices(
        db,
        scope=scope,
        tier_id=tier_id,
        branch_id=branch_id,
        category_id=category_id,
        search=search,
        on_date=on_date,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse[PriceItemOut](
        items=items, total=total, page=page, page_size=page_size
    )


@router.get("/export")
def export_prices_endpoint(
    tier_id: uuid.UUID | None = None,
    branch_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    search: str | None = Query(default=None, max_length=200),
    current_user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    rows = price_export_rows(
        db,
        user=current_user,
        scope=scope,
        tier_id=tier_id,
        branch_id=branch_id,
        category_id=category_id,
        search=search,
    )
    content = dict_rows_to_csv(rows, fieldnames=CSV_COLUMNS)
    if len(content.encode()) > MAX_IMPORT_BYTES:
        raise ValidationDomainError(TOO_MANY_TO_EXPORT)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="prices.csv"'},
    )


@router.put("/bulk", response_model=PriceSaveOut)
def bulk_save_prices_endpoint(
    payload: PriceBulkRequest,
    current_user: User = Depends(require_permission("prices:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PriceSaveOut:
    """Save up to 500 prices, all or none. Head-office prices also need ``prices:manage``."""
    return bulk_save_prices(
        db,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.post("/import/validate", response_model=PriceImportOut)
def validate_price_import_endpoint(
    payload: PriceImportRequest,
    current_user: User = Depends(require_permission("prices:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PriceImportOut:
    return validate_price_import(
        db, payload.csv_content, actor_role=current_user.role, scope=scope
    )


@router.post("/import", response_model=PriceImportOut)
def import_prices_endpoint(
    payload: PriceImportRequest,
    current_user: User = Depends(require_permission("prices:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PriceImportOut:
    return import_prices(
        db,
        payload.csv_content,
        file_name=payload.file_name,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
        idempotency_key=idempotency_key,
    )


@router.get("/history", response_model=list[PriceHistoryOut])
def price_history_endpoint(
    item_id: uuid.UUID,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[PriceHistoryOut]:
    return price_history(db, item_id, scope=scope)


@router.post("/resolve", response_model=list[ResolvedPriceOut])
def resolve_prices_endpoint(
    payload: PriceResolveRequest,
    _user: User = Depends(require_permission("sales:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ResolvedPriceOut]:
    """What a customer pays in the active branch on a day (saves nothing)."""
    return resolve_prices(
        db,
        payload.item_ids,
        scope=scope,
        customer_id=payload.customer_id,
        on_date=payload.on_date,
    )


@router.put("/items/{item_id}/lock", response_model=PriceLockOut)
def set_price_lock_endpoint(
    item_id: uuid.UUID,
    payload: PriceLockRequest,
    current_user: User = Depends(require_permission("prices:manage")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PriceLockOut:
    """Locked: branches cannot set their own prices for the item, and existing ones are not
    used."""
    item = set_price_lock(db, item_id, payload.price_locked, actor_id=current_user.id)
    out = PriceLockOut(item_id=item.id, price_locked=item.price_locked)
    if not out.price_locked:
        out.conflicts, out.other_conflicts = item_unlock_conflicts(db, item_id, scope)
    return out


@tiers_router.get("", response_model=list[PriceTierOut])
def list_price_tiers_endpoint(
    include_inactive: bool = False,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[PriceTier]:
    return list_price_tiers(db, include_inactive=include_inactive)


@tiers_router.post("", response_model=PriceTierOut, status_code=status.HTTP_201_CREATED)
def create_price_tier_endpoint(
    payload: PriceTierCreateRequest,
    current_user: User = Depends(require_permission("prices:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PriceTier:
    return create_price_tier(db, payload, actor_id=current_user.id)


@tiers_router.patch("/{tier_id}", response_model=PriceTierOut)
def update_price_tier_endpoint(
    tier_id: uuid.UUID,
    payload: PriceTierUpdateRequest,
    current_user: User = Depends(require_permission("prices:manage")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PriceTier:
    return update_price_tier(db, tier_id, payload, actor_id=current_user.id)
