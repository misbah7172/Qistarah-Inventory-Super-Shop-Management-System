"""One-time setup CSV import routes for products, opening stock, and opening GL balances."""

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.domain.permissions import has_permission
from app.models.auth import User
from app.schemas.accounting import (
    CsvTextImportRequest,
    OpeningAccountBalanceImportRequest,
    OpeningImportBatchOut,
)
from app.services.cost_redaction import require_costs_permission
from app.services.opening_import_service import (
    get_csv_template,
    import_opening_account_balances,
    import_opening_stock_csv,
    import_products_csv,
    list_opening_import_batches,
)

router = APIRouter(prefix="/setup", tags=["setup"])


@router.get("/templates/{kind}")
def download_setup_template_endpoint(
    kind: str,
    _user: User = Depends(require_permission("opening:import")),  # noqa: B008
) -> Response:
    csv_text = get_csv_template(kind)
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{kind}_template.csv"'},
    )


@router.get("/imports", response_model=list[OpeningImportBatchOut])
def list_opening_imports_endpoint(
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[OpeningImportBatchOut]:
    return list_opening_import_batches(db, scope=scope)


@router.post(
    "/import/products",
    response_model=OpeningImportBatchOut,
    status_code=status.HTTP_201_CREATED,
)
def import_products_csv_endpoint(
    payload: CsvTextImportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OpeningImportBatchOut:
    require_costs_permission(current_user, "import item costs and opening stock")
    return import_products_csv(
        db,
        payload,
        actor_id=current_user.id,
        idempotency_key=idempotency_key,
        can_create_brand=has_permission(current_user, "categories:write"),
    )


@router.post(
    "/import/opening-stock",
    response_model=OpeningImportBatchOut,
    status_code=status.HTTP_201_CREATED,
)
def import_opening_stock_endpoint(
    payload: CsvTextImportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OpeningImportBatchOut:
    require_costs_permission(current_user, "import item costs and opening stock")
    return import_opening_stock_csv(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post(
    "/import/opening-balances",
    response_model=OpeningImportBatchOut,
    status_code=status.HTTP_201_CREATED,
)
def import_opening_balances_endpoint(
    payload: OpeningAccountBalanceImportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OpeningImportBatchOut:
    return import_opening_account_balances(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )
