"""Papers of bills and returns: find one, look at it, print it (phase 47)."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_any_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.prints import PaperOut, PrintableOut, PrintKind, PrintRequest
from app.services import print_service

router = APIRouter(prefix="/prints", tags=["prints"])

# ``pos:sell`` alone: only papers of today; the service checks it.
may_print = require_any_permission("sales:print", "pos:sell")


@router.get("", response_model=list[PrintableOut])
def find_printable_endpoint(
    search: str = Query(default="", max_length=80),
    current_user: User = Depends(may_print),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[PrintableOut]:
    """Bills and returns this person may print, the latest first."""
    return print_service.find_printable(db, search, actor=current_user, scope=scope)


@router.get("/{kind}/{document_id}", response_model=PaperOut)
def get_paper_endpoint(
    kind: PrintKind,
    document_id: uuid.UUID,
    current_user: User = Depends(may_print),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaperOut:
    """The paper to look at. Counts nothing."""
    return print_service.get_paper(db, kind, document_id, actor=current_user, scope=scope)


@router.post("/{kind}/{document_id}", response_model=PaperOut)
def print_paper_endpoint(
    kind: PrintKind,
    document_id: uuid.UUID,
    payload: PrintRequest,
    current_user: User = Depends(may_print),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> PaperOut:
    """Count a print and return its paper: the original, or a copy."""
    return print_service.print_paper(
        db, kind, document_id, paper=payload.paper, actor=current_user, scope=scope
    )
