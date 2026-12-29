"""Reorder levels per branch from a CSV file."""

from decimal import Decimal
from typing import Any

import pytest

from tests.conftest import set_role_permissions
from tests.opening_setup import Opening, key
from tests.test_document_posting_characterization import shop
from tests.test_reorder_settings import SETTINGS

__all__ = ["shop"]  # fixture
HEADER = "sku,name,branch_code,reorder_level,reorder_qty,max_level"
URL = f"{SETTINGS}/import"


@pytest.fixture()
def setup(shop: Any) -> Opening:
    opening = Opening(shop)
    opening.item("PAN", min_stock_threshold="5")
    opening.item(
        "RICE", unit_of_measure="kg", whole_units_only=False)
    return opening


def load(setup: Opening, *lines: str, status: int = 200, **how: Any) -> Any:
    done = setup.send_file(URL, "\n".join([HEADER, *lines]), **{"branch": setup.ho, **how})
    assert done.status_code == status, done.text
    return done.json() if status == 200 else done.json()["detail"]


def levels(setup: Opening) -> dict[tuple[str, str], tuple[str | None, ...]]:
    out = {}
    for branch in (setup.ho, setup.b2):
        for r in setup.at(branch, "GET", f"{SETTINGS}?only_own=true")["items"]:
            out[r["sku"], r["branch_code"]] = tuple(
                None if r[f] is None else f"{Decimal(r[f]).normalize():f}"
                for f in ("reorder_level", "reorder_qty", "max_level"))
    return out


def test_several_branches_and_blank_rows(setup: Opening) -> None:
    done = load(setup, "PAN,Pan,HO,10,24,60", "pan,Pan,b2,4,,", "RICE,Rice,B2,2.5,,", "RICE,,HO,,,",
                branch="all")
    assert done == {"rows": 4, "changed": 3}
    assert "left as they are: 1" in setup.last_check["notes"][0]
    assert levels(setup) == {
        ("PAN", "HO"): ("10", "24", "60"), ("PAN", "B2"): ("4", None, None),
        ("RICE", "B2"): ("2.5", None, None)}
    # A row without numbers changes nothing; a number replaces all three.
    assert load(setup, "PAN,,,12,,", "RICE,,,,,") == {"rows": 2, "changed": 1}
    assert levels(setup)["PAN", "HO"] == ("12", None, None)
    assert setup.audit("item.reorder_settings")["before"]["max_level"] == "60"


@pytest.mark.parametrize(
    ("line", "branch", "message"),
    [
        ("PAN,,B2,1,,", "ho", "another branch than the active one"),
        ("PAN,,,1,,", "all", "'branch_code' is required"),
        ("PAN,,XX,1,,", "all", "branch 'XX' not found"),
        ("PAN,,,10,,10", "ho", "above its reorder level"),
        ("PAN,,,,,4", "ho", "above its reorder level (5)"),
        ("PAN,,,1.5,,", "ho", "whole numbers"),
        ("PAN,,,1,0,", "ho", "must be above 0"),
        ("PAN,,,1,,\nPAN,,HO,2,,", "ho", "also in row 2"),
        ("NONE,,,1,,", "ho", "'NONE' not found"),
    ],
)
def test_rows_that_are_refused(setup: Opening, line: str, branch: str, message: str) -> None:
    before = setup.everything()
    done = setup.send_file(
        URL, f"{HEADER}\n{line}", branch="all" if branch == "all" else setup.ho)
    assert done.status_code in (404, 409, 422), done.text
    assert message in " ".join(setup.messages())
    assert setup.everything() == before


def test_the_export_goes_back_in(setup: Opening) -> None:
    load(setup, "PAN,,HO,10,,60", "RICE,,B2,2.5,,", branch="all")
    res = setup.http.get(f"{SETTINGS}/export", headers={"X-Branch-Id": "all"})
    lines = res.text.removeprefix("\ufeff").splitlines()
    assert lines == [HEADER, "PAN,PAN,B2,,,", "PAN,PAN,HO,10,,60", "RICE,RICE,B2,2.5,,",
                     "RICE,RICE,HO,,,"]
    assert load(setup, *lines[1:], branch="all") == {"rows": 4, "changed": 0}


def test_rights_and_retry(setup: Opening) -> None:
    again = key()
    first = load(setup, "PAN,,,3,,", key=again)
    retry = setup.http.post(URL, json={"csv_content": f"{HEADER}\nPAN,,,3,,"},
                            headers={"X-Branch-Id": setup.ho, "Idempotency-Key": again})
    assert retry.json() == first == {"rows": 1, "changed": 1}
    set_role_permissions(setup.db, "branch_manager", add={"items:write"})
    manager = setup.user("branch_manager", setup.b2)
    assert "'HO' not found" in load(setup, "PAN,,HO,1,,", by=manager, branch=setup.b2, status=404)
    cashier = setup.user("cashier", setup.ho)
    for url in (URL, f"{URL}/check"):
        assert cashier.post(url, json={"csv_content": HEADER}).status_code == 403
