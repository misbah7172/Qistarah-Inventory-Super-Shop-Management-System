"""Reorder levels per branch from a CSV file, and the export in the same form."""

import uuid
from functools import partial

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationDomainError
from app.core.sql import in_array
from app.domain.branch_scope import BranchScope
from app.models.branch import Branch
from app.models.catalogue import InventoryItem
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.accounting import CsvImportRequest, ImportCheckOut
from app.schemas.reorder import ReorderImportOut, ReorderSettingRow
from app.services.branch_guard import can_access_branch
from app.services.csv_files import csv_number, csv_text
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.opening_import_common import ImportPlan, ItemFinder, Row, read_only
from app.services.reorder_service import branch_levels, change_branch_settings, check_row

IMPORT_SCOPE = "reorder_settings_import"
FIELDS = ("reorder_level", "reorder_qty", "max_level")
COLUMNS = ("sku", "name", "branch_code", *FIELDS)


class _ReorderPlan(ImportPlan):
    def __init__(self, db: Session, content: str, *, scope: BranchScope) -> None:
        super().__init__()
        self.scope = scope
        self.settings: dict[uuid.UUID, list[ReorderSettingRow]] = {}
        seen: dict[tuple[uuid.UUID, uuid.UUID], int] = {}
        sources = self.read(content, columns=COLUMNS, required=("sku",))
        if not sources:
            return
        finder = ItemFinder(db, sources)
        items = {
            i.id: i
            for i in db.scalars(
                select(InventoryItem).where(in_array(InventoryItem.id, set(finder.ids.values())))
            )
        }
        codes = {csv_text(s.cells.get("branch_code", "")).upper() for s in sources}
        self.branches = {
            b.code.upper(): b
            for b in db.scalars(select(Branch).where(in_array(func.upper(Branch.code), codes)))
        }
        self.active = (
            db.get(Branch, scope.active_branch_id) if scope.active_branch_id is not None else None
        )
        empty = 0
        for source in sources:
            row = Row(self, source, ignored=("name",))
            item_id = finder.find(row)
            branch = row.attempt(partial(self._branch, row), "branch_code")
            values = {f: row.cell(f, partial(csv_number, column=f)) for f in FIELDS}
            for field in ("reorder_qty", "max_level"):
                if values[field] == 0:
                    row.problem(f"'{field}' must be above 0, or stay empty", field)
            if item_id is None or branch is None:
                continue
            first = seen.setdefault((item_id, branch.id), row.line)
            if first != row.line:
                row.problem(f"This product and branch are also in row {first}", "sku")
            if not row.ok:
                continue
            if all(v is None for v in values.values()):
                empty += 1
                continue
            setting = ReorderSettingRow(item_id=item_id, **values)
            if row.attempt(partial(check_row, items.get(item_id), setting)) is not None:
                self.settings.setdefault(branch.id, []).append(setting)
        if empty:
            self.notes.append(f"Rows without any level, left as they are: {empty}")

    def _branch(self, row: Row) -> Branch:
        code = row.text("branch_code").upper()
        if not code:
            if self.active is None:
                raise ValidationDomainError("'branch_code' is required under 'All branches'")
            return self.active
        branch = self.branches.get(code)
        if branch is None or not can_access_branch(self.scope, branch.id):
            raise NotFoundError(f"branch '{code}' not found")
        if self.scope.active_branch_id not in (None, branch.id):
            raise ValidationDomainError(
                f"'{branch.code}' is another branch than the active one; choose 'All branches' "
                "to import several"
            )
        if not branch.is_active:
            raise ValidationDomainError(f"branch '{branch.code}' is switched off")
        return branch


def check_reorder_csv(
    db: Session, payload: CsvImportRequest, *, scope: BranchScope
) -> ImportCheckOut:
    """Everything ``import_reorder_csv`` would refuse; saves nothing."""
    read_only(db)
    try:
        return _ReorderPlan(db, payload.csv_content, scope=scope).check_out()
    finally:
        db.rollback()


def import_reorder_csv(
    db: Session,
    payload: CsvImportRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> ReorderImportOut:
    """Replace the levels of every row with a number, all or nothing."""
    req_hash = hash_request_payload(
        {
            "branch_id": str(scope.active_branch_id) if scope.active_branch_id else "all",
            **payload.model_dump(mode="json"),
        }
    )
    cached = acquire_idempotency_guard(
        db, scope=IMPORT_SCOPE, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return ReorderImportOut.model_validate(cached)
    plan = _ReorderPlan(db, payload.csv_content, scope=scope)
    plan.refuse()
    changed = 0
    for branch_id in sorted(plan.settings, key=str):
        changed += change_branch_settings(
            db, plan.settings[branch_id], branch_id=branch_id, actor_id=actor_id
        )
    out = ReorderImportOut(rows=plan.row_count, changed=changed)
    store_idempotency_result(
        db,
        scope=IMPORT_SCOPE,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out


def export_reorder_csv(db: Session, *, scope: BranchScope) -> str:
    """Every stock item in every branch of the scope, also without levels, to be filled in."""
    levels = branch_levels(scope, carried_only=False)
    rows = db.execute(
        select(
            InventoryItem.sku,
            InventoryItem.name,
            Branch.code.label("branch_code"),
            *(levels.c[field] for field in FIELDS),
        )
        .select_from(levels)
        .join(InventoryItem, InventoryItem.id == levels.c.item_id)
        .join(Branch, Branch.id == levels.c.branch_id)
        .order_by(InventoryItem.sku, Branch.code)
    )
    return dict_rows_to_csv(
        [
            {
                **row,
                **{f: None if row[f] is None else f"{row[f].normalize():f}" for f in FIELDS},
            }
            for row in rows.mappings()
        ],
        fieldnames=list(COLUMNS),
    )
