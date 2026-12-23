"""ERP Phase 5b recurring transactions API (templates generate drafts for approval)."""

import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.recurring import (
    RecurringRunDueRequest,
    RecurringRunDueResult,
    RecurringRunOut,
    RecurringTemplateCreateRequest,
    RecurringTemplateOut,
    RecurringTemplateUpdateRequest,
)
from app.services.recurring_service import (
    create_template,
    delete_template,
    get_template,
    list_runs,
    list_templates,
    run_due_templates,
    update_template,
)

router = APIRouter(prefix="/recurring", tags=["recurring"])


@router.get("/templates", response_model=list[RecurringTemplateOut])
def list_templates_endpoint(
    _user: User = Depends(require_permission("recurring:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[RecurringTemplateOut]:
    return list_templates(db, scope=scope)


@router.get("/templates/{template_id}", response_model=RecurringTemplateOut)
def get_template_endpoint(
    template_id: uuid.UUID,
    _user: User = Depends(require_permission("recurring:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecurringTemplateOut:
    return get_template(db, template_id, scope=scope)


@router.post(
    "/templates", response_model=RecurringTemplateOut, status_code=status.HTTP_201_CREATED
)
def create_template_endpoint(
    payload: RecurringTemplateCreateRequest,
    current_user: User = Depends(require_permission("recurring:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecurringTemplateOut:
    return create_template(
        db, payload, actor_id=current_user.id, actor_role=current_user.role, scope=scope
    )


@router.patch("/templates/{template_id}", response_model=RecurringTemplateOut)
def update_template_endpoint(
    template_id: uuid.UUID,
    payload: RecurringTemplateUpdateRequest,
    current_user: User = Depends(require_permission("recurring:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecurringTemplateOut:
    return update_template(
        db,
        template_id,
        payload,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )


@router.delete("/templates/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template_endpoint(
    template_id: uuid.UUID,
    current_user: User = Depends(require_permission("recurring:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    delete_template(db, template_id, actor_id=current_user.id, scope=scope)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/runs", response_model=list[RecurringRunOut])
def list_runs_endpoint(
    limit: int = Query(default=100, ge=1, le=500),
    _user: User = Depends(require_permission("recurring:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[RecurringRunOut]:
    return list_runs(db, limit=limit, scope=scope)


@router.post("/run-due", response_model=RecurringRunDueResult)
def run_due_endpoint(
    payload: RecurringRunDueRequest,
    current_user: User = Depends(require_permission("recurring:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> RecurringRunDueResult:
    return run_due_templates(
        db,
        as_of=payload.as_of,
        template_id=payload.template_id,
        actor_id=current_user.id,
        actor_role=current_user.role,
        scope=scope,
    )
