"""Recipient and reusable delivery address API routes."""

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.shipment import (
    RecipientAddressCreateRequest,
    RecipientAddressOut,
    RecipientAddressUpdateRequest,
    RecipientCreateRequest,
    RecipientOut,
    RecipientUpdateRequest,
)
from app.services.recipient_service import (
    add_recipient_address,
    create_recipient,
    delete_recipient,
    delete_recipient_address,
    get_recipient,
    list_recipients,
    update_recipient,
    update_recipient_address,
)

router = APIRouter(prefix="/recipients", tags=["recipients"])


@router.get("", response_model=list[RecipientOut])
def list_recipients_endpoint(
    search: str | None = None,
    include_archived: bool = False,
    _user: User = Depends(require_permission("shipments:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[RecipientOut]:
    return list_recipients(db, search=search, include_archived=include_archived)


@router.post("", response_model=RecipientOut, status_code=status.HTTP_201_CREATED)
def create_recipient_endpoint(
    payload: RecipientCreateRequest,
    current_user: User = Depends(require_permission("shipments:prepare")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecipientOut:
    return create_recipient(
        db, payload, actor_id=current_user.id, actor_role=current_user.role
    )


@router.get("/{recipient_id}", response_model=RecipientOut)
def get_recipient_endpoint(
    recipient_id: uuid.UUID,
    _user: User = Depends(require_permission("shipments:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecipientOut:
    return get_recipient(db, recipient_id)


@router.patch("/{recipient_id}", response_model=RecipientOut)
def update_recipient_endpoint(
    recipient_id: uuid.UUID,
    payload: RecipientUpdateRequest,
    current_user: User = Depends(require_permission("recipients:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecipientOut:
    return update_recipient(
        db, recipient_id, payload, actor_id=current_user.id, actor_role=current_user.role
    )


@router.delete("/{recipient_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_recipient_endpoint(
    recipient_id: uuid.UUID,
    current_user: User = Depends(require_permission("recipients:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_recipient(db, recipient_id, actor_id=current_user.id)


@router.post(
    "/{recipient_id}/addresses",
    response_model=RecipientAddressOut,
    status_code=status.HTTP_201_CREATED,
)
def add_recipient_address_endpoint(
    recipient_id: uuid.UUID,
    payload: RecipientAddressCreateRequest,
    current_user: User = Depends(require_permission("shipments:prepare")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecipientAddressOut:
    return add_recipient_address(db, recipient_id, payload, actor_id=current_user.id)


@router.patch("/{recipient_id}/addresses/{address_id}", response_model=RecipientAddressOut)
def update_recipient_address_endpoint(
    recipient_id: uuid.UUID,
    address_id: uuid.UUID,
    payload: RecipientAddressUpdateRequest,
    current_user: User = Depends(require_permission("recipients:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecipientAddressOut:
    return update_recipient_address(
        db, recipient_id, address_id, payload, actor_id=current_user.id
    )


@router.delete("/{recipient_id}/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_recipient_address_endpoint(
    recipient_id: uuid.UUID,
    address_id: uuid.UUID,
    current_user: User = Depends(require_permission("recipients:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_recipient_address(db, recipient_id, address_id, actor_id=current_user.id)
