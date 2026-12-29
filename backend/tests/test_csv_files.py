"""The CSV reader of the imports: what a spreadsheet writes is read, what it damaged is refused."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.core.exceptions import ValidationDomainError
from app.services.csv_files import csv_date, csv_flag, csv_number, needs_date_order, read_csv

COLUMNS = ("sku", "name", "cost")


def read(content: str, **how: Any) -> list[tuple[int, dict[str, str]]]:
    file = read_csv(
        content, **{"columns": COLUMNS, "required": ("sku",), "max_rows": 5, **how}
    )
    return [(r.line, r.cells) for r in file.rows]


def refused(content: str, **how: Any) -> str:
    with pytest.raises(ValidationDomainError) as exc:
        read(content, **how)
    return exc.value.message


@pytest.mark.parametrize(
    "content",
    [
        "sku,name,cost\nA,প্যান,1.5\n",
        "\ufeffsku,name,cost\r\nA,প্যান,1.5\r\n",
        "SKU; Name ;Cost\nA;প্যান;1.5",
        "sku\tname\tcost\nA\tপ্যান\t1.5",
        "sku,name,cost\rA,প্যান,1.5\r",
        '"sku","name","cost"\n"A","প্যান","1.5"',
        "sku,name,cost,,\nA,প্যান,1.5,,\n",
    ],
)
def test_the_forms_a_spreadsheet_saves(content: str) -> None:
    assert read(content) == [(2, {"sku": "A", "name": "প্যান", "cost": "1.5"})]


def test_row_numbers_are_those_of_the_spreadsheet() -> None:
    rows = read('sep=;\nsku;name\n\nA;"two\nlines"\n;\nB;x\n')
    assert rows == [(3, {"sku": "A", "name": "two\nlines"}), (5, {"sku": "B", "name": "x"})]


def test_a_price_with_a_thousands_comma_is_seen() -> None:
    file = read_csv(
        "sku,name,cost\nA,Pan,1,250.00", columns=COLUMNS, required=("sku",), max_rows=5
    )
    assert file.rows[0].has_extra_cells


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("sku,nmae\nA,Pan", "Unknown column: nmae"),
        ("sku,cost,Cost\nA,1,2", "Column twice: cost"),
        ("name\nPan", "Column missing: sku"),
        ("sku,name\n", "no data rows"),
        ("", "no data rows"),
        ("sku\nA\ufffd", "damaged characters"),
        ("sku\nA\x00", "damaged characters"),
        ("PK\x03\x04rest", "Excel workbook"),
        ('sku,name\nA,"open\n', "cannot be read"),
        ("sku,name\nA,a\rb\n", "cannot be read"),
        ("sku" + "\nA" * 6, "Too many rows"),
    ],
)
def test_a_file_that_is_refused(content: str, message: str) -> None:
    assert message in refused(content)


def test_a_price_list_may_have_columns_of_its_own() -> None:
    assert read("sku,nmae\nA,Pan", strict=False) == [(2, {"sku": "A", "nmae": "Pan"})]


@pytest.mark.parametrize(
    ("raw", "value"), [("1250.00", "1250"), ("007", "7"), (".5", "0.5"), ("1.50000", "1.5")]
)
def test_numbers(raw: str, value: str) -> None:
    assert csv_number(raw, "cost") == Decimal(value)


@pytest.mark.parametrize(
    "raw", ["1,250.00", "1.250,00", "1e5", "-5", "NaN", "৫", "1.23456", "9" * 11, "9" * 40, "5 kg"]
)
def test_numbers_that_are_refused(raw: str) -> None:
    with pytest.raises(ValidationDomainError):
        csv_number(raw, "cost")


def test_flags_and_dates() -> None:
    assert [csv_flag(r, "x") for r in ("yes", "N", "TRUE", "0", "")] == [
        True, False, True, False, None]
    with pytest.raises(ValidationDomainError):
        csv_flag("ja", "x")
    assert csv_date("2027-03-01", "d") == date(2027, 3, 1)
    assert csv_date("01/03/2027", "d", order="dmy") == date(2027, 3, 1)
    assert csv_date("01/03/2027", "d", order="mdy") == date(2027, 1, 3)
    assert needs_date_order("1.3.2027") and not needs_date_order("2027-03-01")
    for raw, order in (("01/03/2027", None), ("31/12/27", "dmy"), ("31/12/2027", "mdy"),
                       ("2027-02-30", None)):
        with pytest.raises(ValidationDomainError):
            csv_date(raw, "d", order=order)  # type: ignore[arg-type]
