"""Inventory item catalogue routes."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Header, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.api.redaction import cost_redacting_route
from app.api.uploads import read_upload
from app.core.database import get_db
from app.core.exceptions import ForbiddenError
from app.domain.enums import ItemStatus, ItemType, VariantAxis
from app.domain.permissions import has_permission
from app.models.auth import User
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.batches import BatchTrackingRequest
from app.schemas.catalogue import (
    ItemCreateRequest,
    ItemOut,
    ItemSuggestionsOut,
    ItemUpdateRequest,
    ItemWithStockOut,
    VariantGenerateOut,
    VariantGenerateRequest,
    VariantPreviewOut,
    VariantPreviewRequest,
)
from app.schemas.common import PaginatedResponse
from app.schemas.settings import ItemNegativeStockRequest
from app.schemas.units import ItemUnitCreateRequest, ItemUnitOut, ItemUnitUpdateRequest
from app.services.batch_tracking_service import set_batch_tracking
from app.services.catalogue_service import (
    create_item,
    delete_item,
    get_item_suggestions,
    get_item_with_stock,
    list_items_with_stock,
    update_item,
)
from app.services.cost_redaction import assert_can_write_costs, can_see_costs, redact_costs
from app.services.item_image_service import (
    get_item_image_file,
    remove_item_image,
    set_item_image,
)
from app.services.stock_policy_service import set_item_negative_stock
from app.services.unit_service import (
    create_item_unit,
    delete_item_unit,
    list_item_units,
    units_of_items,
    update_item_unit,
)
from app.services.variant_service import generate_variants, preview_variants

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
    "name_bn",
    "parent_category",
    "hs_code",
    "vat_rate",
    "status",
    *(axis.value for axis in VariantAxis),
]

EXPORT_FILENAMES: dict[ItemType, str] = {
    ItemType.GOODS: "goods.csv",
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
    brand_id: uuid.UUID | None = None,
    item_status: ItemStatus | None = Query(default=None, alias="status"),  # noqa: B008
    variant_group_id: uuid.UUID | None = None,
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
        brand_id=brand_id,
        status=item_status,
        variant_group_id=variant_group_id,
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
                "name_bn": item.name_bn or "",
                "parent_category": item.parent_category_name or "",
                "hs_code": item.hs_code or "",
                "vat_rate": format(item.vat_rate.normalize(), "f"),
                "status": item.status.value,
                **{
                    axis.value: (item.variant_attributes or {}).get(axis.value, "")
                    for axis in VariantAxis
                },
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
    brand_id: uuid.UUID | None = None,
    item_status: ItemStatus | None = Query(default=None, alias="status"),  # noqa: B008
    variant_group_id: uuid.UUID | None = None,
    sort: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    current_user: User = Depends(require_permission("items:read")),  # noqa: B008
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
        brand_id=brand_id,
        status=item_status,
        variant_group_id=variant_group_id,
        sort=sort,
        can_see_costs=can_see_costs(current_user),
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
    return create_item(
        db,
        payload,
        actor_id=current_user.id,
        can_create_brand=has_permission(current_user, "categories:write"),
    )


@router.get("/suggestions", response_model=ItemSuggestionsOut)
def item_suggestions_endpoint(
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemSuggestionsOut:
    return get_item_suggestions(db)


@router.get("/units", response_model=dict[uuid.UUID, list[ItemUnitOut]])
def units_of_items_endpoint(
    item_id: Annotated[list[uuid.UUID], Query(min_length=1, max_length=100)],
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> dict[uuid.UUID, list[ItemUnitOut]]:
    """Pack units of up to 100 items, for the lines of a document. Every id gets a list."""
    units: dict[uuid.UUID, list[ItemUnitOut]] = {i: [] for i in item_id}
    for unit in units_of_items(db, item_id):
        units[unit.item_id].append(ItemUnitOut.model_validate(unit))
    return units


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
    return update_item(
        db,
        item_id,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        can_create_brand=has_permission(current_user, "categories:write"),
    )


@router.put("/{item_id}/negative-stock", response_model=ItemWithStockOut)
def set_item_negative_stock_endpoint(
    item_id: uuid.UUID,
    payload: ItemNegativeStockRequest,
    current_user: User = Depends(require_permission("stock:negative_allow")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemWithStockOut:
    """May sales take this item below zero? The reason goes to the audit log."""
    set_item_negative_stock(
        db, item_id, policy=payload.policy, reason=payload.reason, actor_id=current_user.id
    )
    return get_item_with_stock(db, item_id, scope=scope)


@router.put("/{item_id}/batch-tracking", response_model=ItemWithStockOut)
def set_batch_tracking_endpoint(
    item_id: uuid.UUID,
    payload: BatchTrackingRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    _batches: User = Depends(require_permission("stock:batches")),  # noqa: B008
    _correct: User = Depends(require_permission("stock:batch_correct")),  # noqa: B008
    # The switch changes the stock of the item in every branch.
    _group: User = Depends(require_permission("branches:all")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemWithStockOut:
    """Track batch numbers and expiry dates of this item from now on, or stop doing so."""
    set_batch_tracking(db, item_id, payload, actor_id=current_user.id)
    return get_item_with_stock(db, item_id, scope=scope)


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item_endpoint(
    item_id: uuid.UUID,
    force: bool = False,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    if force and not has_permission(current_user, "items:force_delete"):
        raise ForbiddenError("Only administrators can force-delete referenced items")
    delete_item(db, item_id, actor_id=current_user.id, actor_role=current_user, force=force)


@router.get("/{item_id}/units", response_model=list[ItemUnitOut])
def list_item_units_endpoint(
    item_id: uuid.UUID,
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ItemUnitOut]:
    """Pack units only: the base unit is the item's ``unit_of_measure``."""
    return [ItemUnitOut.model_validate(unit) for unit in list_item_units(db, item_id)]


@router.post(
    "/{item_id}/units", response_model=ItemUnitOut, status_code=status.HTTP_201_CREATED
)
def create_item_unit_endpoint(
    item_id: uuid.UUID,
    payload: ItemUnitCreateRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemUnitOut:
    return ItemUnitOut.model_validate(
        create_item_unit(db, item_id, payload, actor_id=current_user.id)
    )


@router.patch("/{item_id}/units/{unit_id}", response_model=ItemUnitOut)
def update_item_unit_endpoint(
    item_id: uuid.UUID,
    unit_id: uuid.UUID,
    payload: ItemUnitUpdateRequest,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemUnitOut:
    return ItemUnitOut.model_validate(
        update_item_unit(db, item_id, unit_id, payload, actor_id=current_user.id)
    )


@router.delete("/{item_id}/units/{unit_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item_unit_endpoint(
    item_id: uuid.UUID,
    unit_id: uuid.UUID,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_item_unit(db, item_id, unit_id, actor_id=current_user.id)


@router.put("/{item_id}/image", response_model=ItemOut)
def set_item_image_endpoint(
    item_id: uuid.UUID,
    file: UploadFile = File(...),  # noqa: B008
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ItemOut:
    return set_item_image(db, item_id, data=read_upload(file), actor_id=current_user.id)


@router.get("/{item_id}/image")
def get_item_image_endpoint(
    item_id: uuid.UUID,
    size: Literal["full", "thumb"] = "full",
    _user: User = Depends(require_permission("items:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FileResponse:
    """Not branch-scoped: items are company-wide and ``<img>`` cannot send ``X-Branch-Id``."""
    path, content_type = get_item_image_file(db, item_id, size=size)
    return FileResponse(
        path,
        media_type=content_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.delete("/{item_id}/image", status_code=status.HTTP_204_NO_CONTENT)
def remove_item_image_endpoint(
    item_id: uuid.UUID,
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    remove_item_image(db, item_id, actor_id=current_user.id)


@router.post("/{item_id}/variants/preview", response_model=VariantPreviewOut)
def preview_variants_endpoint(
    item_id: uuid.UUID,
    payload: VariantPreviewRequest,
    _user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VariantPreviewOut:
    return preview_variants(db, item_id, payload)


@router.post(
    "/{item_id}/variants/generate",
    response_model=VariantGenerateOut,
    status_code=status.HTTP_201_CREATED,
)
def generate_variants_endpoint(
    item_id: uuid.UUID,
    payload: VariantGenerateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("items:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> VariantGenerateOut:
    assert_can_write_costs(payload, current_user)
    return generate_variants(
        db, item_id, payload, actor_id=current_user.id, idempotency_key=idempotency_key
    )
