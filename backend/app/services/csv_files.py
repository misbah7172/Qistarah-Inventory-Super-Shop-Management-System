"""Reading CSV files that people make in a spreadsheet: one reader and one set of cell rules.

The browser decodes the bytes; here the text is checked. Nothing is guessed: a file or cell that
can be understood in two ways is refused with what to do instead.
"""

import csv
import io
import re
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from app.core.exceptions import ValidationDomainError

DateOrder = Literal["dmy", "mdy"]

MAX_COLUMNS = 100
MAX_NUMBER_LENGTH = 40
COLUMN_LIMIT = Decimal(10) ** 10  # numeric(14, 4)
DELIMITERS = (",", ";", "\t")
SAVE_AS_UTF8 = "Save the file as CSV UTF-8 and choose it again"
TOO_MANY_CELLS = "More cells than columns; a price like 1,250.00 must be written 1250.00"

# NUL, the replacement character of a wrong decoding, and halves of characters.
_BROKEN_TEXT = re.compile("[\x00\ufffd\ud800-\udfff]")
_NUMBER = re.compile(r"\d+(?:\.\d*)?|\.\d+", re.ASCII)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_LOCAL_DATE = re.compile(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4})", re.ASCII)
_CELL_ERRORS = frozenset(
    {"#N/A", "#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#NUM!", "#NULL!"}
)
_SCIENTIFIC = re.compile(r"\d(?:[.,]\d+)?E\+\d+", re.ASCII | re.IGNORECASE)
_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
_EXCEL_DATE = re.compile(rf"\d{{1,2}}-(?:{_MONTHS})|(?:{_MONTHS})-\d{{2}}", re.ASCII)


@dataclass(frozen=True)
class CsvRow:
    """``line`` is the row number a spreadsheet shows (blank lines count)."""

    line: int
    cells: dict[str, str]
    has_extra_cells: bool = False


@dataclass(frozen=True)
class CsvFile:
    rows: list[CsvRow] = field(default_factory=list)
    columns: frozenset[str] = frozenset()


def _names(cells: Sequence[str]) -> list[str]:
    return [cell.strip().lower().replace(" ", "_") for cell in cells]


def _delimiter(line: str, columns: Collection[str]) -> str:
    """The separator that gives the most known column names; a comma when in doubt."""

    def known(delimiter: str) -> int:
        try:
            header = next(csv.reader([line], delimiter=delimiter), [])
        except csv.Error:
            return 0
        return sum(name in columns for name in _names(header))

    return max(DELIMITERS, key=known)


def read_csv(
    content: str,
    *,
    columns: Collection[str],
    required: Sequence[str],
    max_rows: int,
    strict: bool = True,
) -> CsvFile:
    """Rows of a file by column name. Everything wrong with the file as a whole is raised (422).

    ``strict``: a column that is not in ``columns`` is refused, so that a misspelled ``cost``
    does not import without its cost.
    """
    if _BROKEN_TEXT.search(content):
        raise ValidationDomainError(f"The file has damaged characters. {SAVE_AS_UTF8}")
    content = content.removeprefix("\ufeff")
    if content.startswith("PK\x03\x04"):
        raise ValidationDomainError("This is an Excel workbook. Save it as CSV UTF-8")
    if "\n" not in content:
        content = content.replace("\r", "\n")  # an old Mac file
    first, _, rest = content.partition("\n")
    delimiter: str | None = None
    if re.fullmatch(r'"?sep=.?"?\s*', first, re.IGNORECASE):
        # Excel reads this line and does not show it.
        found = first.strip().strip('"')[4:] or "\t"
        delimiter = found if found in DELIMITERS else None
        content = rest
    if delimiter is None:
        header_line = next((ln for ln in content.split("\n") if ln.strip(" \r\t,;")), "")
        delimiter = _delimiter(header_line, columns)

    rows: list[CsvRow] = []
    header: list[str] | None = None
    # newline="\n": a single CR inside a cell is an error, not a new row.
    reader = csv.reader(io.StringIO(content, newline="\n"), delimiter=delimiter, strict=True)
    try:
        for line, cells in enumerate(reader, start=1):
            values = [cell.strip() for cell in cells]
            if not any(values):
                continue
            if header is None:
                if len(values) > MAX_COLUMNS:
                    raise ValidationDomainError(f"Too many columns (at most {MAX_COLUMNS})")
                header = _names(values)
                _check_header(header, columns=columns, required=required, strict=strict)
                continue
            if len(rows) == max_rows:
                raise ValidationDomainError(f"Too many rows (at most {max_rows:,})")
            named = values[: len(header)]
            extra = any(values[len(header) :]) or (
                strict and any(v for n, v in zip(header, named, strict=False) if not n)
            )
            row = {name: "" for name in header if name}  # a short row has empty cells at the end
            row.update((n, v) for n, v in zip(header, named, strict=False) if n)
            rows.append(CsvRow(line, row, extra))
    except csv.Error as exc:
        raise ValidationDomainError(
            f"The CSV file cannot be read after row {rows[-1].line if rows else 1}: {exc}"
        ) from exc
    if not rows or header is None:
        raise ValidationDomainError("The CSV file has no data rows")
    return CsvFile(rows, frozenset(name for name in header if name))


def _check_header(
    header: list[str], *, columns: Collection[str], required: Sequence[str], strict: bool
) -> None:
    unknown = sorted({n for n in header if n and n not in columns}) if strict else []
    if unknown:
        raise ValidationDomainError(
            f"Unknown column: {', '.join(n[:40] for n in unknown[:5])}. Known columns: "
            f"{', '.join(columns)}"
        )
    missing = [name for name in required if name not in header]
    if missing:
        raise ValidationDomainError(f"Column missing: {', '.join(missing)}")
    doubles = sorted(n for n, count in Counter(header).items() if n and count > 1)
    if doubles:
        raise ValidationDomainError(f"Column twice: {', '.join(doubles)}")


# ------------------------------------------------------------------------------ cells


def csv_text(raw: str) -> str:
    """Exports put an apostrophe before texts a spreadsheet would run as a formula."""
    return raw[1:] if raw[:1] == "'" and raw[1:2] in ("=", "+", "-", "@") else raw


def is_damaged(raw: str) -> bool:
    """Letters a spreadsheet could not save (Bangla becomes ``???``), or a formula error."""
    return "??" in raw or raw.upper() in _CELL_ERRORS


def is_scientific(raw: str) -> bool:
    """A long number the way Excel shortens it: 8.94E+12."""
    return _SCIENTIFIC.fullmatch(raw) is not None


def looks_like_excel_date(raw: str) -> bool:
    """A code Excel turned into a date: 2-1 becomes 2-Jan."""
    return _EXCEL_DATE.fullmatch(raw) is not None


def csv_number(
    raw: str, column: str, *, places: int = 4, limit: Decimal = COLUMN_LIMIT
) -> Decimal | None:
    """An amount of zero or more; None for an empty cell. Never rounded."""
    if not raw:
        return None
    if len(raw) > MAX_NUMBER_LENGTH:
        raise ValidationDomainError(f"'{column}' is not a number (write it like 1250.00)")
    if raw[0] == "-" and _NUMBER.fullmatch(raw[1:]):
        raise ValidationDomainError(f"'{column}' cannot be negative")
    if _NUMBER.fullmatch(raw) is None:
        raise ValidationDomainError(f"'{column}' is not a number (write it like 1250.00)")
    whole, _, decimals = raw.partition(".")
    if len(whole.lstrip("0")) > 20:
        raise ValidationDomainError(f"'{column}' is too large")
    decimals = decimals.rstrip("0")
    if len(decimals) > places:
        raise ValidationDomainError(f"'{column}' can have at most {places} decimals")
    value = Decimal(f"{whole or '0'}.{decimals or '0'}")
    if value >= limit:
        raise ValidationDomainError(f"'{column}' is too large")
    return value


def csv_flag(raw: str, column: str) -> bool | None:
    """Yes or no, None when empty; a typing error must not switch a control off."""
    if not raw:
        return None
    if raw.lower() in {"1", "true", "yes", "y"}:
        return True
    if raw.lower() in {"0", "false", "no", "n"}:
        return False
    raise ValidationDomainError(f"'{column}' must be true or false (or yes / no)")


def needs_date_order(raw: str) -> bool:
    """A date with the year last; day and month could be either way round."""
    return _LOCAL_DATE.fullmatch(raw) is not None


def csv_date(raw: str, column: str, *, order: DateOrder | None = None) -> date | None:
    """``2027-03-31``, or with ``order`` also ``31/03/2027`` or ``03/31/2027``."""
    if not raw:
        return None
    wrong = ValidationDomainError(
        f"'{column}' must be a date like 2027-03-31, not '{raw[:40]}'"
    )
    local = _LOCAL_DATE.fullmatch(raw)
    try:
        if _ISO_DATE.fullmatch(raw):
            return date.fromisoformat(raw)
        if local is None or order is None:
            raise wrong
        first, second, year = int(local[1]), int(local[3]), int(local[4])
        day, month = (first, second) if order == "dmy" else (second, first)
        return date(year, month, day)
    except ValueError as exc:
        raise wrong from exc
