"""Branch guards for location-based (stock-side) operations.

Error contract (Phase 1 part 2a):
- Read: a location whose branch is outside the request scope is ``NotFoundError`` (404), so
  other branches' location ids leak nothing.
- Write: the scope must name one branch (``require_write_branch``, 422 for 'all'). A location
  in a branch the user cannot access at all is 404; a location in another branch the user *can*
  access (just not the active one) is ``ValidationDomainError`` (422 "Location belongs to
  another branch"), because the user already knows it exists and only picked the wrong branch.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.models.branch import Branch
from app.models.catalogue import Location
from app.schemas.financial_reports import ReportBranchScope

LOCATION_NOT_FOUND = "Location not found"


def _user_can_access(scope: BranchScope, branch_id: uuid.UUID) -> bool:
    return scope.is_group or branch_id in scope.allowed_ids


def can_access_branch(scope: BranchScope, branch_id: uuid.UUID) -> bool:
    """The user may access the branch at all (regardless of the active one)."""
    return _user_can_access(scope, branch_id)


def assert_location_in_scope(
    db: Session,
    scope: BranchScope,
    location_id: uuid.UUID,
    *,
    for_write: bool = False,
    message: str = LOCATION_NOT_FOUND,
) -> Location:
    """Load a location and enforce the branch scope (see module docstring for the codes)."""
    if for_write:
        write_branch = scope.require_write_branch()
        location = db.get(Location, location_id)
        if location is None or not _user_can_access(scope, location.branch_id):
            raise NotFoundError(message)
        if location.branch_id != write_branch:
            raise ValidationDomainError(
                f"Location '{location.code}' belongs to another branch than the active one"
            )
        return location
    location = db.get(Location, location_id)
    if location is None or not scope.is_visible(location.branch_id):
        raise NotFoundError(message)
    return location


def assert_destination_location(
    db: Session, location_id: uuid.UUID, *, message: str = "Destination location not found"
) -> Location:
    """Destination of an inter-branch transfer: any active location of any active branch."""
    location = db.get(Location, location_id)
    if location is None or not location.is_active:
        raise NotFoundError(message)
    branch = db.get(Branch, location.branch_id)
    if branch is None or not branch.is_active:
        raise ValidationDomainError("The destination branch is inactive")
    return location


def default_location_for_branch(db: Session, branch_id: uuid.UUID) -> Location:
    """The branch's default stock location: MAIN when it belongs to the branch, else the
    oldest active location of the branch."""
    loc = db.scalar(
        select(Location).where(
            Location.code == "MAIN", Location.is_active.is_(True), Location.branch_id == branch_id
        )
    )
    if loc is None:
        loc = db.scalar(
            select(Location)
            .where(Location.is_active.is_(True), Location.branch_id == branch_id)
            .order_by(Location.created_at.asc())
        )
    if loc is None:
        raise NotFoundError("No active storage location configured for this branch")
    return loc


def location_branch_id(db: Session, location_id: uuid.UUID) -> uuid.UUID:
    """Branch of a location (locations.branch_id is NOT NULL)."""
    location = db.get(Location, location_id)
    if location is None:
        raise NotFoundError(LOCATION_NOT_FOUND)
    return location.branch_id


NOT_BRANCH_AWARE = "Location belongs to another branch; this module is not branch-aware yet"


def assert_location_in_document_branch(location: Location, branch_id: uuid.UUID) -> None:
    """Guard for the hidden modules (shipments, manufacturing, disassembly): head office only.

    Their documents and journals live on the head office (``branch_service.default_branch_id``)
    while ``apply_stock_movement`` stamps the location's branch on stock movements; a location
    of another branch would split the document across branches, so it is rejected (422).
    """
    if location.branch_id != branch_id:
        raise ValidationDomainError(NOT_BRANCH_AWARE)


HEAD_OFFICE_ONLY = (
    "This module works on the head office only; select the head office branch"
)


def require_head_office_scope(
    scope: BranchScope, db: Session, *, write: bool, message: str = "Not found"
) -> uuid.UUID:
    """Hidden modules (manufacturing, assembly, disassembly, shipments) are head office only.

    Reads need the head office visible in the scope (404 otherwise; list endpoints check
    ``head_office_visible`` and return nothing). Writes need the head office as the active
    write branch: 404 when the user cannot access the head office at all, 422 when it is
    accessible but not selected (or "All branches" is selected). Returns the head office id.
    """
    from app.services.branch_service import default_branch_id

    ho_id = default_branch_id(db)
    if write:
        if not _user_can_access(scope, ho_id):
            raise NotFoundError(message)
        if scope.active_branch_id is None:
            scope.require_write_branch()
        if scope.active_branch_id != ho_id:
            raise ValidationDomainError(HEAD_OFFICE_ONLY)
        return ho_id
    if not scope.is_visible(ho_id):
        raise NotFoundError(message)
    return ho_id


def head_office_visible(scope: BranchScope, db: Session) -> bool:
    """The head office is inside the read scope (hidden-module lists are empty otherwise)."""
    from app.services.branch_service import default_branch_id

    return scope.is_visible(default_branch_id(db))


def assert_document_in_branch(
    scope: BranchScope,
    doc_branch_id: uuid.UUID,
    branch_id: uuid.UUID,
    *,
    not_found: str,
    label: str,
) -> None:
    """A document referenced from another document must belong to the same branch.

    Same codes as locations: a referenced document of a branch the user cannot access at all
    is 404 (``not_found``); one of another branch the user can access is 422.
    """
    if doc_branch_id == branch_id:
        return
    if not _user_can_access(scope, doc_branch_id):
        raise NotFoundError(not_found)
    raise ValidationDomainError(f"{label} belongs to another branch than this document")


def assert_record_in_scope(
    scope: BranchScope,
    branch_id: uuid.UUID | None,
    *,
    for_write: bool,
    message: str,
) -> None:
    """404 for a record outside the scope; mutations also need one active branch (422 for
    'all') and act only on records of that branch. Call it before idempotency replays."""
    if for_write:
        scope.require_write_branch()
    if branch_id is None or not scope.is_visible(branch_id):
        raise NotFoundError(message)


def branch_codes(db: Session) -> dict[uuid.UUID, str]:
    """Branch id -> code for labelling documents in lists (few rows; all branches)."""
    return {bid: code for bid, code in db.execute(select(Branch.id, Branch.code)).all()}


BRANCH_SCOPE_HEADER = "X-Branch-Scope"


def describe_scope(db: Session, scope: BranchScope) -> ReportBranchScope:
    """The scope as report metadata: ``mode`` (branch | branches | all), ids, codes, label."""
    codes = branch_codes(db)
    if scope.active_branch_id is not None:
        code = codes.get(scope.active_branch_id, "")
        return ReportBranchScope(
            mode="branch", branch_ids=[scope.active_branch_id], branch_codes=[code], label=code
        )
    if scope.is_group:
        return ReportBranchScope(mode="all", label="All branches")
    ids = sorted(scope.allowed_ids, key=lambda b: codes.get(b, ""))
    labels = [codes.get(b, "") for b in ids]
    return ReportBranchScope(
        mode="branches", branch_ids=ids, branch_codes=labels, label=", ".join(labels)
    )


def scope_header_value(db: Session, scope: BranchScope) -> str:
    """``X-Branch-Scope`` response header for list / CSV reports: codes or ``all``."""
    info = describe_scope(db, scope)
    return "all" if info.mode == "all" else ",".join(info.branch_codes)
