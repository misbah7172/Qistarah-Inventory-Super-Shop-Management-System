"""Inventory item catalogue routes."""

import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.core.exceptions import ForbiddenError
from app.domain.enums import ItemType
from app.domain.permissions import has_permission
from app.models.auth import User
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.catalogue import (
    ItemCreateRequest,
    ItemOut,
    ItemSuggestionsOut,
    ItemUpdateRequest,
    ItemWithStockOut,
)
from app.schemas.common import PaginatedResponse
from app.services.catalogue_service import (
    create_item,
    delete_item,
    get_item_suggestions,
    get_item_with_stock,
    list_items_with_stock,
    update_item,
)
from app.services.cost_redaction import assert_can_write_costs, redact_costs

router = APIRouter(prefix="/items", tags=["items"], route_class=cost_redacting_route())

ITEM_EXPORT_COLUMNS = [
    "sku",
    "name",
    "item_type",
    "category",
    "brand",
    "supplier",
    "part_number",
    "unit_of_measure",
    "min_stock_threshold",
    "unit_cost",
    "selling_price",
    "available_loose",
    "on_hand",
    "reserved",
    "quarantined",
    "on_order",
    "loose_stock_value",
    "stock_status",
    "is_serialized",
    "is_recurring",
    "billing_period_months",
    "reference_url",
    "specifications",
    "description",
    "notes",
]

EXPORT_FILENAMES: dict[ItemType, str] = {
    ItemType.COMPONENT: "components.csv",
    ItemType.FACTORY_MODULE: "factory_modules.csv",
    ItemType.CUSTOM_MODULE: "custom_modules.csv",
    ItemType.FINISHED_DEVICE: "machines.csv",
    ItemType.SERVICE: "services.csv",
}


@router.get("/export")
def export_items_csv_endpoint(
    search: str | None = None,
    item_type: ItemType | None = None,
    category_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    stock_status: str | None = None,
    include_archived: bool = False,
    current_user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    items, _total = list_items_with_stock(
        db,
        search=search,
        item_type=item_type,
        category_id=category_id,
        location_id=location_id,
        stock_status=stock_status,
        include_archived=include_archived,
        page=1,
        page_size=10000,
        scope=scope,
    )
    rows: list[dict[str, object]] = []
    for item in items:
        attrs = item.attributes or {}
        ref_url = ""
        for url_key in (
            "reference_url",
            "portal_url",
            "datasheet_url",
            "support_url",
            "documentation_url",
            "website_url",
            "website",
            "url",
        ):
            val = attrs.get(url_key)
            if isinstance(val, str) and val.strip():
                ref_url = val.strip()
                break
        specs = "; ".join(
            f"{k}: {v}"
            for k, v in attrs.items()
            if v is not None and str(v).strip() != ""
        )
        rows.append(
            {
                "sku": item.sku,
                "name": item.name,
                "item_type": item.item_type,
                "category": item.category_name or "",
                "brand": item.brand or "",
                "supplier": item.supplier or "",
                "part_number": item.part_number or "",
                "unit_of_measure": item.unit_of_measure,
                "min_stock_threshold": str(item.min_stock_threshold),
                "unit_cost": str(item.unit_cost),
                "selling_price": str(item.selling_price) if item.selling_price is not None else "",
                "available_loose": str(item.total_available),
                "on_hand": str(item.total_on_hand),
                "reserved": str(item.total_reserved),
                "quarantined": str(item.total_quarantined),
                "on_order": str(item.total_on_order),
                "loose_stock_value": str(item.total_stock_value),
                "stock_status": item.stock_status,
                "is_serialized": item.is_serialized,
                "is_recurring": item.is_recurring,
                "billing_period_months": item.billing_period_months or "",
                "reference_url": ref_url,
                "specifications": specs,
                "description": item.description or "",
                "notes": item.notes or "",
            }
        )

    filename = (
        EXPORT_FILENAMES.get(item_type, "inventory_items.csv")
        if item_type
        else "inventory_items.csv"
    )
    redact_costs(rows, current_user)  # unit_cost / loose_stock_value -> empty cells
    csv_text = dict_rows_to_csv(rows, fieldnames=ITEM_EXPORT_COLUMNS)
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("", response_model=PaginatedResponse[ItemWithStockOut])
def list_items_endpoint(
    search: str | None = None,
    item_type: ItemType | None = None,
    category_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    stock_status: str | None = None,
    include_archived: bool = False,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaginatedResponse[ItemWithStockOut]:
    items, total = list_items_with_stock(
        db,
        search=search,
        item_type=item_type,
        category_id=category_id,
        location_id=location_id,
        stock_status=stock_status,
        include_archived=include_archived,
        page=page,
        page_size=page_size,
        scope=scope,
    )
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("", response_model=ItemOut, status_code=status.HTTP_201_CREATED)
def create_item_endpoint(
    payload: ItemCreateRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemOut:
    if payload.bom_lines and not has_permission(current_user, "boms:write"):
        raise ForbiddenError("Permission 'boms:write' required to create BOM lines")
    assert_can_write_costs(payload, current_user)
    return create_item(db, payload, actor_id=current_user.id)


@router.get("/suggestions", response_model=ItemSuggestionsOut)
def item_suggestions_endpoint(
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemSuggestionsOut:
    return get_item_suggestions(db)


@router.get("/{item_id}", response_model=ItemWithStockOut)
def get_item_endpoint(
    item_id: uuid.UUID,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemWithStockOut:
    return get_item_with_stock(db, item_id, scope=scope)


@router.patch("/{item_id}", response_model=ItemOut)
def update_item_endpoint(
    item_id: uuid.UUID,
    payload: ItemUpdateRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemOut:
    assert_can_write_costs(payload, current_user)
    return update_item(db, item_id, payload, actor_id=current_user.id)


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item_endpoint(
    item_id: uuid.UUID,
    force: bool = False,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    if force and not has_permission(current_user, "items:force_delete"):
        raise ForbiddenError("Only administrators can force-delete referenced items")
    delete_item(db, item_id, actor_id=current_user.id, force=force)
