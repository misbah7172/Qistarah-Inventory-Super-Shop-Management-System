"""BOM, factory module composition, and loose-vs-embedded stock routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.redaction import cost_redacting_route
from app.core.database import get_db
from app.models.auth import User
from app.schemas.bom import (
    BomCreateRequest,
    BomHeaderOut,
    BomTreeNodeOut,
    ComponentAccountingOut,
    FactoryCompositionLineOut,
    FactoryCompositionSetRequest,
)
from app.services.bom_service import (
    create_bom,
    delete_bom,
    get_bom_detail,
    get_bom_tree,
    get_component_accounting_summary,
    get_factory_composition,
    list_boms,
    set_bom_active_state,
    set_factory_composition,
)

router = APIRouter(prefix="/boms", tags=["boms"], route_class=cost_redacting_route())


@router.get("", response_model=list[BomHeaderOut])
def list_boms_endpoint(
    output_item_id: uuid.UUID | None = None,
    active_only: bool = False,
    _user: User = Depends(require_permission("boms:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BomHeaderOut]:
    return list_boms(db, output_item_id=output_item_id, active_only=active_only)


@router.post("", response_model=BomHeaderOut, status_code=status.HTTP_201_CREATED)
def create_bom_endpoint(
    payload: BomCreateRequest,
    current_user: User = Depends(require_permission("boms:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BomHeaderOut:
    return create_bom(db, payload, actor_id=current_user.id)


@router.get("/accounting/components", response_model=list[ComponentAccountingOut])
def component_accounting_endpoint(
    _user: User = Depends(require_permission("inventory:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ComponentAccountingOut]:
    return get_component_accounting_summary(db)


@router.get("/factory-composition/{item_id}", response_model=list[FactoryCompositionLineOut])
def get_factory_composition_endpoint(
    item_id: uuid.UUID,
    _user: User = Depends(require_permission("boms:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[FactoryCompositionLineOut]:
    return get_factory_composition(db, item_id)


@router.put("/factory-composition/{item_id}", response_model=list[FactoryCompositionLineOut])
def set_factory_composition_endpoint(
    item_id: uuid.UUID,
    payload: FactoryCompositionSetRequest,
    current_user: User = Depends(require_permission("boms:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[FactoryCompositionLineOut]:
    return set_factory_composition(db, item_id, payload, actor_id=current_user.id)


@router.get("/{bom_id}", response_model=BomHeaderOut)
def get_bom_endpoint(
    bom_id: uuid.UUID,
    _user: User = Depends(require_permission("boms:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BomHeaderOut:
    return get_bom_detail(db, bom_id)


@router.get("/{bom_id}/tree", response_model=BomTreeNodeOut)
def get_bom_tree_endpoint(
    bom_id: uuid.UUID,
    _user: User = Depends(require_permission("boms:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BomTreeNodeOut:
    return get_bom_tree(db, bom_id)


@router.post("/{bom_id}/activate", response_model=BomHeaderOut)
def activate_bom_endpoint(
    bom_id: uuid.UUID,
    current_user: User = Depends(require_permission("boms:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BomHeaderOut:
    return set_bom_active_state(db, bom_id, is_active=True, actor_id=current_user.id)


@router.post("/{bom_id}/deactivate", response_model=BomHeaderOut)
def deactivate_bom_endpoint(
    bom_id: uuid.UUID,
    current_user: User = Depends(require_permission("boms:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BomHeaderOut:
    return set_bom_active_state(db, bom_id, is_active=False, actor_id=current_user.id)


@router.delete("/{bom_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_bom_endpoint(
    bom_id: uuid.UUID,
    current_user: User = Depends(require_permission("boms:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_bom(db, bom_id, actor_id=current_user.id)
