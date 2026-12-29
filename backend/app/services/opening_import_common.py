"""What all opening imports share: the plan with its problems, and the stored batch.

Each import has one plan function that reads the file and collects every problem. A check returns
the plan and saves nothing; the import makes the same plan again under the locks, refuses it when
there is a problem, and then writes.
"""

import uuid
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, TypeVar

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationDomainError
from app.core.sql import in_array
from app.domain.enums import JournalStatus
from app.domain.pricing import business_today
from app.models.accounting import JournalEntry, OpeningImportBatch
from app.models.auth import User
from app.models.catalogue import InventoryItem
from app.schemas.accounting import ImportCheckOut, ImportProblem, OpeningImportBatchOut
from app.services.accounting_service import find_open_period
from app.services.csv_files import (
    SAVE_AS_UTF8,
    TOO_MANY_CELLS,
    CsvFile,
    CsvRow,
    csv_text,
    is_damaged,
    is_scientific,
    read_csv,
)
from app.services.idempotency_service import store_idempotency_result

T = TypeVar("T")

MAX_ROWS = 20_000
MAX_STOCK_ROWS = 10_000
MAX_LISTED = 1000
VALUE_LENGTH = 40
# Key in the summary of a stock import: item -> cost before and after it. Only for the undo.
ITEM_COSTS = "item_costs"


@dataclass(frozen=True)
class Problem:
    row: int | None  # None = the whole file
    message: str
    error: AppError | None = None  # None = a warning
    column: str | None = None
    sku: str | None = None
    value: str | None = None

    def out(self) -> ImportProblem:
        return ImportProblem(
            row=self.row,
            column=self.column,
            sku=self.sku[:VALUE_LENGTH] if self.sku else None,
            value=self.value[:VALUE_LENGTH] if self.value else None,
            message=self.message,
        )


class ImportPlan:
    """A file as far as it was understood, with everything that stops the import."""

    def __init__(self) -> None:
        self.row_count = 0
        self.problems: list[Problem] = []
        self.warnings: list[Problem] = []
        self.notes: list[str] = []
        self.needs_date_order = False

    def problem(
        self,
        error: AppError | str,
        *,
        row: int | None = None,
        column: str | None = None,
        sku: str | None = None,
        value: str | None = None,
    ) -> None:
        if isinstance(error, str):
            error = ValidationDomainError(error)
        self.problems.append(Problem(row, error.message, error, column, sku, value))

    def attempt(self, check: Callable[[], T]) -> T | None:
        """A rule about the whole file; None when it is broken."""
        try:
            return check()
        except AppError as exc:
            self.problem(exc)
            return None

    def read(
        self, content: str, *, columns: Collection[str], required: Sequence[str],
        max_rows: int = MAX_ROWS,
    ) -> list[CsvRow]:
        file = self.attempt(
            lambda: read_csv(content, columns=columns, required=required, max_rows=max_rows)
        ) or CsvFile()
        self.row_count = len(file.rows)
        return file.rows

    def sorted_problems(self) -> list[Problem]:
        return sorted(self.problems, key=lambda p: p.row or 0)

    def refuse(self) -> None:
        """Stop an import with the first problem, as the same kind of error."""
        if not self.problems:
            return
        first = self.sorted_problems()[0]
        assert first.error is not None
        where = f"Row {first.row}: " if first.row is not None else ""
        more = len(self.problems) - 1
        tail = f" (and {more} more problem{'s' if more > 1 else ''}; nothing was saved)"
        first.error.message = f"{where}{first.message}{tail if more else ''}"
        raise first.error

    def check_out(self, **extra: Any) -> ImportCheckOut:
        warnings = sorted(self.warnings, key=lambda p: p.row or 0)
        return ImportCheckOut(
            rows=self.row_count,
            problem_count=len(self.problems),
            problems=[p.out() for p in self.sorted_problems()[:MAX_LISTED]],
            warning_count=len(warnings),
            warnings=[p.out() for p in warnings[:MAX_LISTED]],
            notes=self.notes,
            needs_date_order=self.needs_date_order,
            **extra,
        )


class Row:
    """One line of the file; collects its problems in the plan."""

    def __init__(
        self, plan: ImportPlan, source: CsvRow, *, ignored: Collection[str] = (),
        subject: str = "sku",
    ) -> None:
        self.plan, self.line, self.cells = plan, source.line, source.cells
        self.subject = subject
        self.ok = True
        self._damaged: set[str] = set()
        if source.has_extra_cells:
            self.problem(TOO_MANY_CELLS)
        for column, raw in source.cells.items():
            if column not in ignored and is_damaged(raw):
                self._damaged.add(column)
                self.problem(f"The text is damaged. {SAVE_AS_UTF8}", column)

    def text(self, column: str) -> str:
        return csv_text(self.cells.get(column, ""))

    def problem(self, error: AppError | str, column: str | None = None) -> None:
        self.ok = False
        self.plan.problem(
            error,
            row=self.line,
            column=column,
            sku=self.text(self.subject),
            value=self.text(column) if column is not None else None,
        )

    def warn(self, message: str, column: str | None = None) -> None:
        self.plan.warnings.append(
            Problem(
                self.line, message, column=column, sku=self.text(self.subject),
                value=self.text(column) if column is not None else None,
            )
        )

    def attempt(self, check: Callable[[], T], column: str | None = None) -> T | None:
        """The answer of a rule, or None with its refusal noted for this row. ``ValueError``
        comes from the plain rules in ``app.domain``."""
        try:
            return check()
        except AppError as exc:
            self.problem(exc, column)
        except ValueError as exc:
            self.problem(f"'{column}': {exc}" if column is not None else str(exc), column)
        return None

    def cell(self, column: str, parse: Callable[[str], T]) -> T | None:
        """A cell through ``parse``; None when it is empty or wrong."""
        raw = self.text(column)
        if not raw or column in self._damaged:
            return None
        return self.attempt(lambda: parse(raw), column)

    def required(self, column: str) -> str | None:
        raw = self.text(column)
        if not raw:
            self.problem(f"'{column}' is required", column)
            return None
        return None if column in self._damaged else raw


def limited(column: str, max_length: int) -> Callable[[str], str]:
    """Text that goes into a column of that length."""

    def parse(raw: str) -> str:
        if len(raw) > max_length:
            raise ValidationDomainError(
                f"'{column}' cannot be longer than {max_length} characters"
            )
        if any(ord(ch) < 32 and ch not in "\r\n\t" for ch in raw):
            raise ValidationDomainError(f"'{column}': Control characters are not allowed")
        return raw

    return parse


# ------------------------------------------------------------------------------ lookups


def read_only(db: Session) -> None:
    """From here to the end of the transaction PostgreSQL refuses every write and row lock."""
    db.execute(text("SET TRANSACTION READ ONLY"))


def file_skus(rows: Iterable[CsvRow]) -> set[str]:
    return {csv_text(row.cells.get("sku", "")).lower() for row in rows} - {""}


def item_ids_by_sku(db: Session, skus: Iterable[str]) -> dict[str, uuid.UUID]:
    """Lower-case SKU -> item."""
    wanted = set(skus)
    return {
        sku.lower(): item_id
        for item_id, sku in db.execute(
            select(InventoryItem.id, InventoryItem.sku).where(
                in_array(func.lower(InventoryItem.sku), wanted)
            )
        ).tuples()
    }


class ItemFinder:
    """Items of a file by SKU, with a hint when a spreadsheet dropped leading zeros."""

    def __init__(self, db: Session, rows: Iterable[CsvRow]) -> None:
        skus = file_skus(rows)
        self.ids = item_ids_by_sku(db, skus)
        numbers = {s for s in skus - self.ids.keys() if s.isascii() and s.isdigit()}
        self.zeros: dict[str, str] = {}
        if numbers:
            for sku in db.scalars(
                select(InventoryItem.sku).where(
                    in_array(func.ltrim(InventoryItem.sku, "0"), numbers)
                )
            ):
                self.zeros.setdefault(sku.lstrip("0"), sku)

    def not_found(self, sku: str) -> NotFoundError:
        if sku.lower() in self.zeros:
            return NotFoundError(
                f"item SKU '{sku}' not found, but '{self.zeros[sku.lower()]}' exists: the "
                "spreadsheet dropped the zeros at the start"
            )
        if is_scientific(sku):
            return NotFoundError(
                f"item SKU '{sku}' not found: the spreadsheet shortened a long number. Format "
                "the column as text"
            )
        return NotFoundError(f"item SKU '{sku}' not found")

    def find(self, row: Row) -> uuid.UUID | None:
        sku = row.required("sku")
        if sku is None:
            return None
        found = self.ids.get(sku.lower())
        if found is None:
            row.problem(self.not_found(sku), "sku")
        return found


def opening_date(db: Session, plan: ImportPlan, typed: date | None) -> date:
    """The day of the opening journal: not in the future, and in an open period."""
    day = typed or business_today()
    if day > business_today():
        plan.problem(f"The date {day.isoformat()} is in the future")
    else:
        plan.attempt(lambda: find_open_period(db, day))
    return day


# ------------------------------------------------------------------------------ batches


def batch_out(db: Session, batch: OpeningImportBatch) -> OpeningImportBatchOut:
    return batches_out(db, [batch])[0]


def batches_out(
    db: Session, batches: Sequence[OpeningImportBatch]
) -> list[OpeningImportBatchOut]:
    user_ids = {u for b in batches for u in (b.imported_by, b.undone_by) if u is not None}
    names = {
        i: name
        for i, name in db.execute(
            select(User.id, User.username).where(in_array(User.id, user_ids))
        ).tuples()
    }
    entry_ids = {
        e for b in batches for e in (b.journal_entry_id, b.undo_journal_entry_id) if e is not None
    }
    numbers = {
        i: number
        for i, number in db.execute(
            select(JournalEntry.id, JournalEntry.entry_number).where(
                in_array(JournalEntry.id, entry_ids)
            )
        ).tuples()
    }
    return [
        OpeningImportBatchOut(
            id=b.id,
            batch_code=b.batch_code,
            import_type=b.import_type,
            file_name=b.file_name,
            as_of_date=b.as_of_date,
            row_count=b.row_count,
            total_value=b.total_value,
            journal_entry_id=b.journal_entry_id,
            journal_entry_number=numbers.get(b.journal_entry_id) if b.journal_entry_id else None,
            summary={k: v for k, v in b.summary.items() if k != ITEM_COSTS},
            imported_by=b.imported_by,
            imported_by_username=names.get(b.imported_by, ""),
            created_at=b.created_at,
            branch_id=b.branch_id,
            undone_at=b.undone_at,
            undone_by_username=names.get(b.undone_by) if b.undone_by else None,
            undo_reason=b.undo_reason,
            undo_journal_entry_id=b.undo_journal_entry_id,
            undo_journal_entry_number=(
                numbers.get(b.undo_journal_entry_id) if b.undo_journal_entry_id else None
            ),
        )
        for b in batches
    ]


def repeated(db: Session, cached: dict[str, Any]) -> OpeningImportBatchOut:
    """The stored answer for a retry with the same key; 409 when the import was taken back since,
    because nothing of it is left."""
    out = OpeningImportBatchOut.model_validate(cached)
    batch = db.get(OpeningImportBatch, out.id)
    journal = db.get(JournalEntry, out.journal_entry_id) if out.journal_entry_id else None
    if (batch is not None and batch.undone_at is not None) or (
        journal is not None and journal.status == JournalStatus.REVERSED.value
    ):
        raise ConflictError(
            f"This file was imported as {out.batch_code}, and that import was undone. Check the "
            "file again to import it once more"
        )
    return out


def finish(
    db: Session,
    batch: OpeningImportBatch,
    *,
    scope: str,
    key: str | None,
    request_hash: str,
    actor_id: uuid.UUID,
    status_code: int = 201,
) -> OpeningImportBatchOut:
    """Store the answer for a retry with the same key, and commit."""
    out = batch_out(db, batch)
    store_idempotency_result(
        db,
        scope=scope,
        key=key,
        request_hash=request_hash,
        status_code=status_code,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out
