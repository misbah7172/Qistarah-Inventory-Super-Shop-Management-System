"""Per-request branch scope: which branches a request may read and which one it writes to.

Resolved from the ``X-Branch-Id`` header by ``app.api.deps.get_branch_scope``. Kept in the
domain layer (no FastAPI imports) so services can accept it as a plain argument.
"""

import uuid
from dataclasses import dataclass
from typing import Any, TypeVar

from sqlalchemy import ColumnElement, Select, true

from app.core.exceptions import NotFoundError, ValidationDomainError

_S = TypeVar("_S", bound=Select[*tuple[Any, ...]])


@dataclass(frozen=True)
class BranchScope:
    """Active branch (``None`` = all branches) plus the set of branches the user may access."""

    active_branch_id: uuid.UUID | None
    allowed_ids: frozenset[uuid.UUID]
    is_group: bool

    @classmethod
    def single(cls, branch_id: uuid.UUID) -> "BranchScope":
        """Scope of exactly one branch, for system-driven work (recurring runs, seeding)."""
        return cls(active_branch_id=branch_id, allowed_ids=frozenset({branch_id}), is_group=False)

    @property
    def is_all(self) -> bool:
        return self.active_branch_id is None

    def filter(self, stmt: _S, column: Any) -> _S:
        """Restrict a select to the scope: one branch, the allowed set, or everything (group)."""
        if self.active_branch_id is not None:
            return stmt.where(column == self.active_branch_id)
        if self.is_group:
            return stmt
        return stmt.where(column.in_(self.allowed_ids))

    def clause(self, column: Any) -> ColumnElement[bool]:
        """The scope as a boolean SQL expression, for OR-ing several branch columns."""
        if self.active_branch_id is not None:
            return column == self.active_branch_id  # type: ignore[no-any-return]
        if self.is_group:
            return true()
        return column.in_(self.allowed_ids)  # type: ignore[no-any-return]

    def require_write_branch(self) -> uuid.UUID:
        """Return the branch a mutation writes to; 'all branches' cannot be written to."""
        if self.active_branch_id is None:
            raise ValidationDomainError(
                "Select a single branch to perform this action (not 'All branches')"
            )
        return self.active_branch_id

    def is_visible(self, branch_id: uuid.UUID | None) -> bool:
        if self.active_branch_id is not None:
            return branch_id == self.active_branch_id
        if self.is_group:
            return True
        return branch_id in self.allowed_ids

    def assert_visible(self, branch_id: uuid.UUID | None, message: str = "Not found") -> None:
        """Raise 404 for records outside the scope so other branches' ids leak nothing."""
        if not self.is_visible(branch_id):
            raise NotFoundError(message)
