"""Opening setup from CSV files: products, packs and barcodes, stock and ledger balances.

Every import has a ``/check`` with the same permission: it reports every problem of the file and
saves nothing.
"""

import uuid

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.core.exceptions import ForbiddenError
from app.domain.permissions import has_permission
from app.models.auth import User
from app.schemas.accounting import (
    CsvTextImportRequest,
    ImportCheckOut,
    OpeningAccountBalanceImportRequest,
    OpeningImportBatchOut,
    OpeningImportUndoRequest,
)
from app.services.barcode_import_service import (
    check_barcodes_csv,
    export_barcodes_csv,
    import_barcodes_csv,
)
from app.services.cost_redaction import require_costs_permission
from app.services.opening_accounts_service import (
    check_opening_account_balances,
    import_opening_account_balances,
)
from app.services.opening_import_service import (
    check_products_csv,
    get_csv_template,
    import_products_csv,
    list_opening_import_batches,
)
from app.services.opening_stock_service import check_opening_stock_csv, import_opening_stock_csv
from app.services.opening_stock_undo import undo_opening_stock

router = APIRouter(prefix="/setup", tags=["setup"])


def _csv(content: str, filename: str) -> Response:
    """With a BOM, so that Excel shows Bangla names right."""
    return Response(
        content="\ufeff" + content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _require(user: User, what: str, *codes: str) -> None:
    """What the same rows need when they are typed on the item page."""
    for code in codes:
        if not has_permission(user, code):
            raise ForbiddenError(f"Permission '{code}' required to {what}")


def _assert_may_add_codes(user: User) -> None:
    _require(user, "import packs and barcodes", "barcodes:write", "items:write", "items:read")


def _assert_may_add_products(user: User) -> None:
    require_costs_permission(user, "import item costs and opening stock")
    _require(user, "import products", "items:write")


@router.get("/templates/{kind}")
def download_setup_template_endpoint(
    kind: str,
    _user: User = Depends(require_permission("opening:import")),  # noqa: B008
) -> Response:
    return _csv(get_csv_template(kind), f"{kind}_template.csv")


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
    _assert_may_add_products(current_user)
    return import_products_csv(
        db,
        payload,
        actor_id=current_user.id,
        idempotency_key=idempotency_key,
        can_create_names=has_permission(current_user, "categories:write"),
    )

@router.post(
    "/import/products/check",
    response_model=ImportCheckOut,
)
def check_products_csv_endpoint(
    payload: CsvTextImportRequest,
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ImportCheckOut:
    _assert_may_add_products(current_user)
    return check_products_csv(
        db, payload, can_create_names=has_permission(current_user, "categories:write")
    )

@router.post(
    "/import/barcodes",
    response_model=OpeningImportBatchOut,
    status_code=status.HTTP_201_CREATED,
)
def import_barcodes_csv_endpoint(
    payload: CsvTextImportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OpeningImportBatchOut:
    _assert_may_add_codes(current_user)
    return import_barcodes_csv(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )

@router.post(
    "/import/barcodes/check",
    response_model=ImportCheckOut,
)
def check_barcodes_csv_endpoint(
    payload: CsvTextImportRequest,
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ImportCheckOut:
    _assert_may_add_codes(current_user)
    return check_barcodes_csv(db, payload, scope=scope)


@router.get("/export/barcodes")
def export_barcodes_csv_endpoint(
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    _require(current_user, "export packs and barcodes", "items:read")
    return _csv(export_barcodes_csv(db), "barcodes.csv")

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
        db,
        payload,
        actor_id=current_user.id,
        actor=current_user,
        scope=scope,
        idempotency_key=idempotency_key,
    )

@router.post(
    "/import/opening-stock/check",
    response_model=ImportCheckOut,
)
def check_opening_stock_endpoint(
    payload: CsvTextImportRequest,
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ImportCheckOut:
    require_costs_permission(current_user, "import item costs and opening stock")
    return check_opening_stock_csv(db, payload, actor=current_user, scope=scope)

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

@router.post(
    "/import/opening-balances/check",
    response_model=ImportCheckOut,
)
def check_opening_balances_endpoint(
    payload: OpeningAccountBalanceImportRequest,
    _user: User = Depends(require_permission("opening:import")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ImportCheckOut:
    return check_opening_account_balances(db, payload, scope=scope)

@router.post(
    "/imports/{batch_id}/undo",
    response_model=OpeningImportBatchOut,
)
def undo_opening_import_endpoint(
    batch_id: uuid.UUID,
    payload: OpeningImportUndoRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("opening:import")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> OpeningImportBatchOut:
    """Reverse an opening stock import, while nothing else happened to its products."""
    require_costs_permission(current_user, "undo an opening stock import")
    return undo_opening_stock(
        db,
        batch_id,
        payload,
        actor_id=current_user.id,
        actor=current_user,
        scope=scope,
        idempotency_key=idempotency_key,
    )
