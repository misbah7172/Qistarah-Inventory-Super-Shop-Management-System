"""Products, packs and barcodes from CSV files."""

import json
from typing import Any

import pytest
from sqlalchemy import select, text

from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem, ItemUnit
from tests.conftest import set_role_permissions
from tests.opening_setup import SETUP, Opening, key
from tests.test_document_posting_characterization import shop
from tests.test_phase2_barcodes import WEIGHT, _label

__all__ = ["shop"]  # fixture
PRODUCTS = "sku,name,category,brand,unit_of_measure,unit_cost,selling_price"
CODES = "sku,name,unit,unit_factor,barcode,kind,primary,buy_default,sell_default"
EAN = "8941234567896"
UPC = "036000291452"


@pytest.fixture()
def setup(shop: Any) -> Opening:
    return Opening(shop)


@pytest.fixture()
def pan(setup: Opening) -> Opening:
    setup.item("PAN")
    setup.item("POT")
    return setup


def codes(setup: Opening) -> dict[str, tuple[str, str | None, bool, str]]:
    setup.db.expire_all()
    return {
        value: (sku, unit, primary, kind)
        for value, sku, unit, primary, kind in setup.db.execute(
            select(
                Barcode.barcode_value, InventoryItem.sku, ItemUnit.unit_code, Barcode.is_primary,
                Barcode.barcode_kind,
            )
            .join(InventoryItem, InventoryItem.id == Barcode.item_id)
            .outerjoin(ItemUnit, ItemUnit.id == Barcode.item_unit_id)
        ).tuples()
    }


# ---------------------------------------------------------------------------- products


def test_all_problems_at_once_and_nothing_saved(setup: Opening) -> None:
    setup.item("OLD")
    before = setup.everything()
    refused = setup.load(
        "products",
        "A-1,Pan,Pots,Kiam,box,10,20",  # fine, with a new unit, category and brand
        "OLD,Pan,,,,,",
        "A-1,Pan,,,,,",
        ",Pan,,,,,",
        "A-2,??????,,,,,",
        'A-3,Pan,,,,"1,250.00",',
        "A-4,Pan,,,,1.23456,",
        "A-5,Pan,,,,#N/A,",
        "1.23E+12,Pan,,,,,",
        header=PRODUCTS, status=409,
    )
    assert refused.startswith("Row 3: SKU 'OLD' already exists") and "7 more problems" in refused
    assert [p["row"] for p in setup.last_check["problems"]] == [3, 4, 5, 6, 7, 8, 9, 10]
    assert setup.last_check["rows"] == 9
    assert setup.everything() == before


def test_the_check_leaves_nothing_and_the_import_follows(setup: Opening) -> None:
    before = setup.everything()
    body = {"csv_content": f"{PRODUCTS}\nA-1,Pan,Pots,Kiam,box,10,20\nA-2,Pot,Pots,kiam,box,1,2"}
    checked = setup.ok(f"{SETUP}/import/products/check", body)
    assert (checked["rows"], checked["problem_count"], checked["problems"]) == (2, 0, [])
    assert any("box" in n for n in checked["notes"])
    assert setup.everything() == before
    batch = setup.load("products", *body["csv_content"].splitlines())
    assert batch["row_count"] == 2 and batch["branch_id"] is None
    assert "box" in setup.ok("/api/settings", method="GET")["allowed_units"]


# ---------------------------------------------------------------------------- barcodes


def test_packs_and_codes_and_the_same_file_again(pan: Opening) -> None:
    lines = [
        f"PAN,Pan,,,{EAN},,yes,,",
        "PAN,,carton,12,INNER12,internal,,yes,no",
        "PAN,,Carton,12,INNER12B,internal,,,",
        "POT,,box,6,,,,,yes",
        f"POT,,,,{UPC},,,,",
    ]
    batch = pan.load("barcodes", *lines, header=CODES)
    assert batch["import_type"] == "barcodes"
    assert {k: batch["summary"][k] for k in ("packs", "barcodes", "unchanged")} == {
        "packs": 2, "barcodes": 4, "unchanged": 0}
    found = codes(pan)
    assert found[EAN] == ("PAN", None, True, "manufacturer")
    # Without "primary" the first code of a unit is the primary one.
    assert found["INNER12"][:3] == ("PAN", "carton", True)
    assert found["INNER12B"][:3] == ("PAN", "carton", False)
    assert found[UPC][:3] == ("POT", None, True)
    carton = pan.db.scalar(select(ItemUnit).where(ItemUnit.unit_code == "carton"))
    assert carton is not None and carton.factor_to_base == 12
    assert carton.is_purchase_default and not carton.is_sale_default
    assert pan.ok(f"/api/barcodes/resolve/{EAN}", method="GET")

    # The other form of the same number is the same code. Typing 'yes' for the default again.
    again = pan.load("barcodes", *lines[:4], "POT,,,,0" + UPC + ",,,,", header=CODES)
    assert again["summary"]["unchanged"] == 4 and again["summary"]["barcodes"] == 0
    assert again["summary"]["packs"] == 0 and codes(pan) == found


def test_export_goes_back_in_unchanged(pan: Opening) -> None:
    pan.item("=ODD", name="@Odd ফ্রাইং")
    pan.load(
        "barcodes", f"PAN,,,,{EAN},,,,", "PAN,,carton,12.5,C-1,internal,,yes,", "POT,,box,6,,,,,",
        header=CODES,
    )
    res = pan.http.get(f"{SETUP}/export/barcodes")
    assert res.status_code == 200 and res.text.startswith("\ufeffsku,name,unit,unit_factor")
    assert "POT" in res.text and "'=ODD" in res.text and ",12.5," in res.text
    before = codes(pan)
    batch = pan.load("barcodes", *res.text.splitlines())
    assert batch["summary"] == {"packs": 0, "barcodes": 0, "unchanged": 2}
    assert codes(pan) == before


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("PAN,,,,8.94E+12,,,,", "long number that the spreadsheet shortened"),
        ("PAN,,,,1234567890123450000,,,,", "last digits"),
        ("PAN,,,,36000291452,,,,", "zero at the start seems to be missing: 036000291452"),
        ("PAN,,,,8941234567895,manufacturer,,,", "check digit"),
        ("PAN,,,,POT,internal,,,", "SKU of another item"),
        ("PAN,,,,OTHER,internal,,,", "already belongs to SKU POT"),
        ("PAN,,carton,,,,,,", "how many pcs are in one carton"),
        ("PAN,,carton,1,,,,,", "cannot be 1"),
        ("PAN,,carton,0,,,,,", "cannot be 0"),
        ("PAN,,,12,X1,internal,,,", "base unit"),
        ("PAN,,,,X1,internal,,yes,", "Only a pack"),
        ("PAN,,,,X1,box,,,", "'kind' must be"),
        ("PAN,,,,X1,internal,maybe,,", "'primary' must be"),
        ("POT,,box,10,,,,,", "Box of 'POT' is 6 pcs, not 10"),
        ("POT,,box,,,,,yes,", "change it on the item page"),
        ("POT,,,,OTHER,,no,,\nPOT,,,,OTHER2,internal,,,\nPOT,,,,OTHER2,internal,,,",
         "also in row 3"),
        ("NONE,,,,X1,internal,,,", "'NONE' not found"),
    ],
)
def test_rows_that_are_refused(pan: Opening, line: str, message: str) -> None:
    pan.load("barcodes", "POT,,,,OTHER,internal,,,", "POT,,box,6,,,,,", header=CODES)
    before = pan.everything()
    headers = {"csv_content": f"{CODES}\n{line}"}
    done = pan.send_file(f"{SETUP}/import/barcodes", headers["csv_content"])
    assert done.status_code in (404, 409, 422), done.text
    assert message in " ".join(pan.messages()), pan.messages()
    assert pan.everything() == before


def test_a_code_without_its_zero_can_be_meant(pan: Opening) -> None:
    pan.load("barcodes", "PAN,,,,36000291452,internal,,,", header=CODES)
    assert codes(pan)["36000291452"][3] == "internal"


def test_primary_and_defaults(pan: Opening) -> None:
    pan.load("barcodes", "PAN,,,,ONE,internal,,,", "PAN,,box,6,,,,yes,", header=CODES)
    both = pan.load(
        "barcodes", "PAN,,,,TWO,internal,yes,,", "PAN,,,,THREE,internal,yes,,", header=CODES,
        status=422,
    )
    assert "already in row 2" in both
    assert "already has 'buy_default' on box" in pan.load(
        "barcodes", "PAN,,carton,12,,,,yes,", header=CODES, status=422)
    old = pan.load("barcodes", "PAN,,,,TWO,internal,yes,,", header=CODES)
    assert old["summary"]["barcodes"] == 1
    assert {v: c[2] for v, c in codes(pan).items()} == {"ONE": False, "TWO": True}
    assert "not the primary code" in pan.load(
        "barcodes", "PAN,,,,ONE,,yes,,", header=CODES, status=422)
    pan.load("barcodes", "PAN,,,,ONE,legacy,,,", header=CODES)
    assert "known as internal" in pan.warnings()[0]


def test_a_code_of_a_serial_number_and_of_a_scale(pan: Opening) -> None:
    phone = pan.item("PHONE", is_serialized=True)
    pan.open("PHONE,MAIN,1,,100,SN-77,,,")
    assert phone and "SN-77" in pan.load(
        "barcodes", "PAN,,,,SN-77,internal,,,", header=CODES, status=409)
    pan.db.execute(
        text("UPDATE system_settings SET scale_barcode_formats = CAST(:f AS jsonb)"),
        {"f": json.dumps([WEIGHT])},
    )
    pan.db.commit()
    label = _label(WEIGHT["prefix"], 1, 500)
    refused = pan.load("barcodes", f"PAN,,,,{label},,,,", header=CODES, status=422)
    assert "scale" in refused


def test_who_may_import_codes(pan: Opening) -> None:
    body = {"csv_content": f"{CODES}\nPAN,,,,ONE,internal,,,"}
    cashier = pan.user("cashier", pan.ho)
    for url in ("import/barcodes", "import/barcodes/check"):
        assert cashier.post(f"{SETUP}/{url}", json=body).status_code == 403
    assert cashier.get(f"{SETUP}/export/barcodes").status_code == 403
    set_role_permissions(
        pan.db, "branch_manager", add={"opening:import", "items:write"}, remove={"barcodes:write"}
    )
    manager = pan.user("branch_manager", pan.ho)
    res = manager.post(f"{SETUP}/import/barcodes", json=body)
    assert res.status_code == 403 and "barcodes:write" in res.text


def test_retry_with_the_same_key(pan: Opening) -> None:
    again = key()
    body = {"csv_content": f"{CODES}\nPAN,,,,ONE,internal,,,"}
    headers = {"Idempotency-Key": again}
    first, second = (
        pan.http.post(f"{SETUP}/import/barcodes", json=body, headers=headers).json()
        for _ in range(2)
    )
    assert first == second and len(pan.ok(f"{SETUP}/imports", method="GET")) == 1
