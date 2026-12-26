"""Barcode text: clean-up, the lookup key, check digits, weighing scale labels, own codes.

Pure functions, no database. Every code is looked up by ``scan_key``, so all forms of one number
(UPC-A and EAN-13, lower and upper case, Bangla digits) find the same row.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Any

BARCODE_LENGTH = 128
# Longest scan that is looked up; a full item QR text fits.
MAX_SCAN_LENGTH = 1024
# EAN-13 numbers this system makes: 29 + counter + check digit. GS1 keeps 20-29 for use inside a
# shop; 29 can never be a scale prefix.
INTERNAL_PREFIX = "29"
SCALE_PREFIXES = ("02", *(str(n) for n in range(20, 29)))
SCALE_DIVISORS = (1, 10, 100, 1000, 10000)
MAX_SCALE_FORMATS = 10
MAX_SCALE_CODE = 999_999
# Base units a weighed item can have, and how many of them make one kg.
UNITS_PER_KG = {
    "kg": Decimal("1"), "g": Decimal("1000"), "gm": Decimal("1000"), "gram": Decimal("1000")
}

_AIM_ID = re.compile(r"\][A-Za-z][0-9A-Za-z]")
_INVISIBLE = frozenset("\u200b\u200c\u200d\u200e\u200f\u2060\ufeff")
_FOUR_PLACES = Decimal("0.0001")


class BarcodeKind(StrEnum):
    """Where an item code comes from. A carton code is any of these with a pack unit."""

    MANUFACTURER = "manufacturer"
    INTERNAL = "internal"
    LEGACY = "legacy"


def clean_scan(raw: str) -> str:
    """Text of a scan without what scanners and keyboards add to it: line ends, invisible
    characters, an AIM symbology id (``]E0``) and Bangla or other digits."""
    text = "".join(
        ch for ch in raw if ch not in _INVISIBLE and unicodedata.category(ch) != "Cc"
    ).strip()
    if _AIM_ID.match(text):
        text = text[3:].strip()
    return "".join(
        str(unicodedata.decimal(ch)) if unicodedata.category(ch) == "Nd" else ch for ch in text
    )


def is_digits(value: str) -> bool:
    return value.isascii() and value.isdigit()


def check_digit(body: str) -> str:
    """GS1 check digit for the digits before it."""
    total = sum(int(ch) * (3 if i % 2 == 0 else 1) for i, ch in enumerate(reversed(body)))
    return str(-total % 10)


def looks_like_gtin(value: str) -> bool:
    """Only digits, in a length of EAN-8, UPC-A, EAN-13 or ITF-14."""
    return len(value) in (8, 12, 13, 14) and is_digits(value)


def is_gtin(value: str) -> bool:
    return looks_like_gtin(value) and check_digit(value[:-1]) == value[-1]


def scan_key(value: str) -> str:
    """What a code is stored and looked up by. EAN-8 stays as it is: padding it would make it
    equal to another product's number."""
    code = clean_scan(value) or value
    if is_gtin(code):
        if len(code) == 12:
            return "0" + code
        if len(code) == 14 and code[0] == "0":
            return code[1:]
    return code.lower()


def same_code_texts(value: str) -> set[str]:
    """Lower-case texts another list (SKUs) may hold the same code as: the typed text, the lookup
    key, and the UPC-A and ITF-14 forms of a product number."""
    key = scan_key(value)
    texts = {value.strip().lower(), key}
    if len(key) == 13 and is_gtin(key):
        texts.add("0" + key)
        if key[0] == "0":
            texts.add(key[1:])
    return texts


def is_shop_number(key: str) -> bool:
    """GTIN ranges every shop may use for itself (they do not name a manufacturer's product)."""
    if len(key) == 8:
        return key[0] in "02"
    number = key[1:] if len(key) == 14 else key
    return number[:2] in ("02", "04") or number[0] == "2"


def guess_kind(value: str) -> BarcodeKind:
    """For a code registered without a kind."""
    key = scan_key(value)
    if is_gtin(key) and not is_shop_number(key):
        return BarcodeKind.MANUFACTURER
    return BarcodeKind.INTERNAL


def symbology_for(value: str) -> str:
    """How a code is printed: as the number it is, else Code 128 (QR when it does not fit)."""
    if is_gtin(value):
        return {8: "EAN8", 12: "UPCA", 13: "EAN13", 14: "ITF14"}[len(value)]
    return "CODE128" if value.isascii() and len(value) <= 48 else "QR"


def build_internal(number: int) -> str:
    """EAN-13 of our own for a counter value."""
    if not 0 < number < 10**10:
        raise ValueError("The internal barcode counter is used up")
    body = f"{INTERNAL_PREFIX}{number:010d}"
    return body + check_digit(body)


# ------------------------------------------------------------------------- scale labels


@dataclass(frozen=True)
class ScaleFormat:
    """How a weighing scale fills the 13 digits: prefix, scale code of the item, value, check
    digit. The value is the weight in kg or the price of the label, times ``divisor``."""

    prefix: str
    item_digits: int
    value_type: str  # "weight" | "price"
    value_digits: int
    divisor: int
    verify_check_digit: bool = True


@dataclass(frozen=True)
class ScaleRead:
    format: ScaleFormat
    scale_code: int
    value: Decimal  # kg or money
    check_ok: bool


def scale_formats(stored: Iterable[dict[str, Any]] | None) -> list[ScaleFormat]:
    return [ScaleFormat(**row) for row in stored or ()]


def scale_format_of(key: str, formats: Iterable[ScaleFormat]) -> ScaleFormat | None:
    """The format whose range the code lies in, whatever its check digit."""
    if len(key) != 13 or not is_digits(key):
        return None
    return next((f for f in formats if key.startswith(f.prefix)), None)


def parse_scale(key: str, formats: Iterable[ScaleFormat]) -> ScaleRead | None:
    """Parts of a scale label; None when the code is not one."""
    found = scale_format_of(key, formats)
    if found is None:
        return None
    split = 2 + found.item_digits
    return ScaleRead(
        format=found,
        scale_code=int(key[2:split]),
        value=Decimal(key[split:12]) / found.divisor,
        check_ok=not found.verify_check_digit or check_digit(key[:12]) == key[12],
    )


def price_label_line(label_total: Decimal, list_price: Decimal) -> tuple[Decimal, Decimal] | None:
    """Quantity and unit price of a label that shows a price; None when the label is worth less
    than the smallest quantity.

    Both are rounded down, in this order: the unit price is then never below the list price (no
    false "below minimum") and the line never above the label.
    """
    quantity = (label_total / list_price).quantize(_FOUR_PLACES, rounding=ROUND_FLOOR)
    if quantity <= 0:
        return None
    return quantity, (label_total / quantity).quantize(_FOUR_PLACES, rounding=ROUND_FLOOR)


# -------------------------------------------------------------------------- scan messages


def has_bangla_letters(text: str) -> bool:
    """A scanner types keys; with a Bangla keyboard layout its letters cannot be recovered."""
    return any("\u0980" <= ch <= "\u09ff" and unicodedata.category(ch) != "Nd" for ch in text)
