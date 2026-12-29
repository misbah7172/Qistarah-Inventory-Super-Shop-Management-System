"""Barcode text rules (``app.domain.barcodes``): no database."""

import random
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.domain.barcodes import (
    BarcodeKind,
    ScaleFormat,
    build_internal,
    check_digit,
    clean_scan,
    guess_kind,
    has_bangla_letters,
    is_gtin,
    parse_scale,
    price_label_line,
    scan_key,
    symbology_for,
)
from app.schemas.settings import SystemSettingUpdateRequest

WEIGHT = ScaleFormat("20", 5, "weight", 5, 1000)
PRICE = ScaleFormat("21", 5, "price", 5, 100)
FORMAT = {
    "prefix": "20", "item_digits": 5, "value_type": "weight", "value_digits": 5, "divisor": 1000
}


@pytest.mark.parametrize(
    ("scan", "key"),
    [
        ("8901234567890", "8901234567890"),
        ("18901234567897", "18901234567897"),
        ("012345678905", "0012345678905"),
        ("0012345678905", "0012345678905"),
        ("00012345678905", "0012345678905"),
        ("]E08901234567890\r\n", "8901234567890"),
        ("]C1AB-12\t", "ab-12"),
        ("]Q3\u200bHello World\x00\x1d", "hello world"),
        ("৮৯০১২৩৪৫৬৭৮৯০", "8901234567890"),
        ("٨٩٠١٢٣٤٥٦٧٨٩٠", "8901234567890"),
        ("  96385074 ", "96385074"),
        ("QST-ITM-Pan-24", "qst-itm-pan-24"),
        # Wrong check digit: not a UPC-A, so it is not padded.
        ("012345678900", "012345678900"),
        ("00012345678900", "00012345678900"),
        ("x", "x"),
    ],
)
def test_scan_key(scan: str, key: str) -> None:
    assert scan_key(scan) == key
    assert scan_key(key) == key  # stable


def test_clean_scan_keeps_ordinary_text() -> None:
    url = "https://tag.qistarah.test?id=42&lot=A,1"
    assert clean_scan(url) == url
    assert clean_scan("কড়াই ২৪") == "কড়াই 24"
    # Nothing but invisible characters still gives a key of its own.
    assert clean_scan("\u200b\u200b") == "" and scan_key("\u200b\u200b") == "\u200b\u200b"


@pytest.mark.parametrize(
    "code", ["96385074", "012345678905", "8901234567890", "18901234567897", "2012345012509"]
)
def test_check_digits(code: str) -> None:
    assert is_gtin(code)
    for digit in "0123456789":
        assert is_gtin(code[:-1] + digit) == (digit == code[-1])
    # Any single wrong digit is found.
    for i, ch in enumerate(code):
        wrong = code[:i] + str((int(ch) + 1) % 10) + code[i + 1 :]
        assert not is_gtin(wrong)


def test_not_gtins() -> None:
    assert not any(is_gtin(c) for c in ("", "123", "890123456789a", "৮৯০১২৩৪৫৬৭৮৯০", "0" * 11))


def test_kinds_and_symbologies() -> None:
    assert guess_kind("8901234567890") is BarcodeKind.MANUFACTURER
    assert guess_kind("18901234567897") is BarcodeKind.MANUFACTURER
    assert guess_kind("012345678905") is BarcodeKind.MANUFACTURER
    for own in ("SUP-1", "2012345012509", build_internal(1), "20000004", "0212345000006"[:13]):
        assert guess_kind(own) is BarcodeKind.INTERNAL, own
    assert [symbology_for(c) for c in ("96385074", "012345678905", "8901234567890")] == [
        "EAN8", "UPCA", "EAN13"
    ]
    assert symbology_for("18901234567897") == "ITF14"
    assert symbology_for("8901234567891") == "CODE128"
    assert symbology_for("কড়াই") == "QR" and symbology_for("x" * 60) == "QR"


def test_internal_codes() -> None:
    assert build_internal(1) == "2900000000018"
    codes = {build_internal(n) for n in (1, 2, 10, 9_999_999_999)}
    assert len(codes) == 4
    assert all(is_gtin(c) and c.startswith("29") and len(c) == 13 for c in codes)
    for bad in (0, 10**10):
        with pytest.raises(ValueError):
            build_internal(bad)


def test_scale_labels() -> None:
    read = parse_scale("2012345012509", [WEIGHT, PRICE])
    assert read is not None and read.check_ok
    assert (read.scale_code, read.value) == (12345, Decimal("1.250"))
    # The old roadmap example has a wrong check digit.
    wrong = parse_scale("2012345012508", [WEIGHT])
    assert wrong is not None and not wrong.check_ok
    loose = parse_scale("2012345012508", [ScaleFormat("20", 5, "weight", 5, 1000, False)])
    assert loose is not None and loose.check_ok and loose.value == Decimal("1.250")
    price = parse_scale("2112345125008", [WEIGHT, PRICE])
    assert price is not None and price.check_ok and price.value == Decimal("125")
    # 0123 and 123 are one scale code.
    body = "200012300450"
    padded = parse_scale(body + check_digit(body), [WEIGHT])
    assert padded is not None and (padded.scale_code, padded.value) == (123, Decimal("0.450"))
    for other in ("8901234567890", "201234501250", "20123450125091", "20-2345012509"):
        assert parse_scale(other, [WEIGHT, PRICE]) is None
    assert parse_scale("2012345012509", []) is None


def test_price_label_example() -> None:
    line = price_label_line(Decimal("125"), Decimal("99"))
    assert line == (Decimal("1.2626"), Decimal("99.0020"))
    assert line[0] * line[1] <= 125
    assert price_label_line(Decimal("0.01"), Decimal("999")) is None


def test_price_label_rounding_never_favours_a_side() -> None:
    """Never above the label, never below the list price, and close to the label."""
    rng = random.Random(29)
    for _ in range(3000):
        label = Decimal(rng.randint(1, 999_999)) / 100
        price = Decimal(rng.randint(1, 50_000_000)) / 10_000
        line = price_label_line(label, price)
        if line is None:
            assert label / price < Decimal("0.0001")
            continue
        quantity, unit_price = line
        total = (quantity * unit_price).quantize(Decimal("0.0001"))
        assert unit_price >= price
        assert total <= label
        assert label - quantity * unit_price <= Decimal("0.0001") * quantity


def test_bangla_letters() -> None:
    assert has_bangla_letters("কখ-1") and not has_bangla_letters("৮৯০ ABC")


@pytest.mark.parametrize(
    "change",
    [
        {"prefix": "29"}, {"prefix": "2"}, {"prefix": "30"}, {"prefix": "০২"}, {"prefix": 20},
        {"item_digits": 6}, {"item_digits": "5"}, {"item_digits": 8, "value_digits": 2},
        {"item_digits": 5.0}, {"value_type": "count"}, {"divisor": 0}, {"divisor": 7},
        {"divisor": True}, {"verify_check_digit": "yes"}, {"extra": 1},
    ],
)
def test_bad_scale_formats(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SystemSettingUpdateRequest.model_validate({"scale_barcode_formats": [FORMAT | change]})


def test_scale_format_lists() -> None:
    ok = SystemSettingUpdateRequest.model_validate(
        {"scale_barcode_formats": [FORMAT, FORMAT | {"prefix": "02", "value_type": "price"}]}
    )
    assert ok.scale_barcode_formats is not None
    assert ok.scale_barcode_formats[0].verify_check_digit is True
    with pytest.raises(ValidationError, match="20"):
        SystemSettingUpdateRequest.model_validate({"scale_barcode_formats": [FORMAT, FORMAT]})
    eleven = [FORMAT | {"prefix": str(20 + i % 9)} for i in range(11)]
    with pytest.raises(ValidationError):
        SystemSettingUpdateRequest.model_validate({"scale_barcode_formats": eleven})
