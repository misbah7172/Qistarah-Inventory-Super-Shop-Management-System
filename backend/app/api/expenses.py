"""QuickBooks-style immediate Expenses API routes."""

import uuid

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.payables import (
    ExpenseCreateRequest,
    ExpenseOut,
    ExpenseReverseRequest,
    ExpenseUpdateRequest,
)
from app.services.expense_return_service import (
    create_expense,
    get_expense,
    list_expenses,
    reverse_expense,
    update_expense,
)

router = APIRouter(prefix="/expenses", tags=["expenses"])


@router.get("", response_model=list[ExpenseOut])
def list_expenses_endpoint(
    vendor_id: uuid.UUID | None = None,
    status_filter: str | None = None,
    _user: User = Depends(require_permission("expenses:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ExpenseOut]:
    return list_expenses(db, vendor_id=vendor_id, status_filter=status_filter, scope=scope)


@router.get("/{expense_id}", response_model=ExpenseOut)
def get_expense_endpoint(
    expense_id: uuid.UUID,
    _user: User = Depends(require_permission("expenses:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ExpenseOut:
    return get_expense(db, expense_id, scope=scope)


@router.post("", response_model=ExpenseOut, status_code=status.HTTP_201_CREATED)
def create_expense_endpoint(
    payload: ExpenseCreateRequest,
    current_user: User = Depends(require_permission("expenses:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ExpenseOut:
    return create_expense(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/{expense_id}/reverse", response_model=ExpenseOut)
def reverse_expense_endpoint(
    expense_id: uuid.UUID,
    payload: ExpenseReverseRequest,
    current_user: User = Depends(require_permission("expenses:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ExpenseOut:
    return reverse_expense(db, expense_id, payload, actor_id=current_user.id, scope=scope)


@router.put("/{expense_id}", response_model=ExpenseOut)
def update_expense_endpoint(
    expense_id: uuid.UUID,
    payload: ExpenseUpdateRequest,
    current_user: User = Depends(require_permission("expenses:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ExpenseOut:
    """Edit a posted expense; financial changes return the corrected (replacement) expense."""
    return update_expense(db, expense_id, payload, actor_id=current_user.id, scope=scope)
