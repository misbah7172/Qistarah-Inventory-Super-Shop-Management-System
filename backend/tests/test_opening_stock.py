"""Opening stock from a CSV file. Every import ends with the books equal to the stock
(``Opening.check``), exactly."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine

from app.core.exceptions import ConflictError
from app.domain.pricing import business_today
from app.models.auth import User
from app.models.inventory import StockMovement
from app.schemas.accounting import CsvTextImportRequest
from app.services.opening_stock_service import import_opening_stock_csv
from tests.conftest import set_role_permissions
from tests.opening_setup import SETUP, STOCK, Opening, key
from tests.test_batches import INVOICES, day
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_document_posting_characterization import INV, cr, dr, shop

__all__ = ["actor", "shop"]  # fixtures
D = Decimal
EQUITY = "opening_equity"
URL = f"{SETUP}/import/opening-stock"


@pytest.fixture()
def setup(shop: Any) -> Opening:
    return Opening(shop)


def movements(setup: Opening) -> list[tuple[Decimal, Decimal, Decimal, str]]:
    setup.db.expire_all()
    return [
        (m.quantity_delta, m.unit_cost or D(0), m.total_cost or D(0), m.reason or "")
        for m in setup.db.scalars(
            select(StockMovement).order_by(StockMovement.created_at, StockMovement.id)
        )
    ]


# ------------------------------------------------------------------- quantity and value


def test_a_carton_and_loose_pieces(setup: Opening) -> None:
    pan = setup.item("PAN")
    setup.ok(f"/api/items/{pan}/units", {"unit_code": "carton", "factor_to_base": "12"})
    batch = setup.open("PAN,MAIN,2,carton,7800,,,,", "pan,main,5,,650,,,,", branch=setup.ho)
    assert setup.at_location(pan) == (29, 650)
    assert D(batch["total_value"]) == 18850 and batch["branch_id"] == setup.ho
    assert setup.journal(batch["journal_entry_id"]) == [dr(INV, "18850"), cr(EQUITY, "18850")]
    assert [(m[0], m[3]) for m in movements(setup)] == [
        (24, f"2 carton; Opening stock setup {batch['batch_code']} at MAIN"),
        (5, f"Opening stock setup {batch['batch_code']} at MAIN"),
    ]
    assert setup.last_check["warehouses"] == [
        {"warehouse_code": "MAIN", "branch_code": "HO", "rows": 2, "value": "18850.0000"}]
    assert D(setup.last_check["total_value"]) == 18850
    setup.check()


def test_the_cost_of_a_piece_is_rounded_before_the_journal(setup: Opening) -> None:
    pan = setup.item("PAN")
    setup.ok(f"/api/items/{pan}/units", {"unit_code": "carton", "factor_to_base": "12"})
    batch = setup.open("PAN,,2,carton,1000,,,,", branch=setup.ho)
    assert setup.at_location(pan) == (24, D("83.3333"))
    assert D(batch["total_value"]) == D("1999.9992")
    setup.check()


@pytest.mark.parametrize("before", [None, ("7", "9.77")])
def test_rows_at_other_costs_leave_no_difference(
    setup: Opening, before: tuple[str, str] | None
) -> None:
    """3 at 10 and 4 at 11 are 7 at 10.5714: 73.9998, not 74."""
    rice = setup.item("RICE", unit_of_measure="kg", whole_units_only=False)
    oil = setup.tracked("OIL", unit_of_measure="kg", whole_units_only=False)
    if before is not None:
        setup.buy(rice, *before)
    batch = setup.open(
        f"OIL,MAIN,3,,10,,A,,{day(90)}", f"OIL,MAIN,4,,11,,B,,{day(90)}",
        "RICE,MAIN,2.3333,,7.7777,,,,", branch=setup.ho,
    )
    assert setup.at_location(oil) == (7, D("10.5714"))
    booked = sum(m[2] for m in movements(setup) if "Opening" in m[3])
    assert booked == D(batch["total_value"])
    # The check shows the same with and without stock.
    assert D(setup.last_check["total_value"]) == D("73.9998") + D("18.1477")
    if before is None:
        assert D(batch["total_value"]) == D("73.9998") + D("18.1477")
    setup.check()


def test_blank_and_zero_costs(setup: Opening) -> None:
    setup.item("KNOWN", unit_cost="40")
    setup.item("NEW")
    assert "has no cost yet" in setup.open("NEW,MAIN,1,,,,,,", status=422)
    batch = setup.open("KNOWN,MAIN,2,,,,,,", "NEW,MAIN,3,,0,,,,", branch=setup.ho)
    assert D(batch["total_value"]) == 80
    assert not setup.warnings()
    setup.check()


def test_goods_without_value_have_no_journal(setup: Opening) -> None:
    pan = setup.item("PAN")
    batch = setup.open("PAN,MAIN,3,,0,,,,")
    assert batch["journal_entry_id"] is None and setup.at_location(pan) == (3, 0)
    setup.check()


def test_a_cost_far_from_the_usual_one_is_a_warning(setup: Opening) -> None:
    setup.item("PAN", unit_cost="650")
    setup.item("POT", unit_cost="100")
    setup.open("PAN,MAIN,1,,7800,,,,", "POT,MAIN,1,,200,,,,")
    (warning,) = setup.last_check["warnings"]
    assert warning["row"] == 2 and "7800 for one pcs; the product has 650" in warning["message"]


def test_quantities_of_zero_are_left_out(setup: Opening) -> None:
    pan = setup.item("PAN")
    pot = setup.item("POT")
    batch = setup.open("PAN,MAIN,0,,,,,,", "POT,MAIN,2,,5,,,,")
    assert batch["row_count"] == 1
    assert "Rows with quantity 0, left out: 1" in setup.last_check["notes"]
    assert setup.at_location(pot) == (2, 5) and pan
    assert "Every quantity" in setup.open("PAN,MAIN,0,,,,,,", status=422)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("PAN,MAIN,1.23456,,5,,,,", "at most 4 decimals"),
        ("PAN,MAIN,1.5,,5,,,,", "whole pcs"),
        ("PAN,MAIN,-1,,5,,,,", "cannot be negative"),
        ("PAN,MAIN,,,5,,,,", "'quantity' is required"),
        ("PAN,MAIN,1,carton,5,,,,", "has no unit 'carton'"),
        ("PAN,MAIN,1,box,5,,,,", "switched off"),
        ("PAN,MAIN,1,,5,S-1,,,", "cannot accept serial numbers"),
        ("PAN,MAIN,1,,5,,LOT,,", "does not track"),
        ("PAN,MAIN,1,,5,,,,\nPAN,MAIN,2,,6,,,,", "also in row 2 for the same place"),
        ("PAN,NOPE,1,,5,,,,", "'NOPE' not found"),
        ("WORK,MAIN,1,,5,,,,", "service item 'WORK' cannot hold"),
        ("GONE,MAIN,1,,5,,,,", "archived item 'GONE' cannot receive"),
        ("PHONE,MAIN,2,,5,A,,,", "Expected 2 serial number(s)"),
        ("PHONE,MAIN,1,,5,A,,,\nPHONE,MAIN,1,,5,a,,,", "'a' is also in row 2"),
        ("PHONE,MAIN,1,,5,PAN,,,", "SKU of an item"),
        ("MILK,MAIN,1,,5,,A,,", "expiry date"),
        (f"MILK,MAIN,1,,5,,,,{day(9)}", "batch number"),
        (f"MILK,MAIN,1,,5,,A,,{day(9)}\nMILK,MAIN,1,,5,,A,,{day(8)}", "known with the expiry"),
        (f"MILK,MAIN,1,,5,,A,,{day(9)}\nMILK,MAIN,2,,5,,a,,{day(9)}", "also in row 2"),
        (f"MILK,MAIN,1,,5,,A,{day(1)},{day(9)}", "in the future"),
        ("PAN,MAIN,9999999999,,9999999999,,,,", "too large"),
    ],
)
def test_rows_that_are_refused(setup: Opening, line: str, message: str) -> None:
    pan = setup.item("PAN", unit_cost="5")
    box = setup.ok(f"/api/items/{pan}/units", {"unit_code": "box", "factor_to_base": "6"})
    setup.ok(f"/api/items/{pan}/units/{box['id']}", {"is_active": False}, method="PATCH")
    setup.item("WORK", item_type="service")
    setup.item("PHONE", is_serialized=True)
    setup.tracked("MILK")
    gone = setup.item("GONE")
    setup.db.execute(
        text("UPDATE inventory_items SET status = 'archived' WHERE id = :i"), {"i": gone})
    setup.db.commit()
    before = setup.everything()
    done = setup.send_file(URL, f"{STOCK}\n{line}")
    assert done.status_code in (404, 409, 422), done.text
    assert message in " ".join(setup.messages()), setup.messages()
    assert setup.everything() == before


def test_all_or_nothing_and_a_check_that_leaves_nothing(setup: Opening) -> None:
    setup.item("PAN")
    before = setup.everything()
    setup.open("PAN,MAIN,2,,5,,,,", "NONE,MAIN,2,,5,,,,", status=404)
    assert setup.everything() == before
    checked = setup.ok(f"{URL}/check", {"csv_content": f"{STOCK}\nPAN,MAIN,2,,5,,,,"})
    assert checked["problem_count"] == 0 and D(checked["total_value"]) == 10
    assert setup.everything() == before


# --------------------------------------------------------------- serials and batches


def test_serial_numbers_typed_and_made(setup: Opening) -> None:
    phone = setup.item("PHONE", is_serialized=True)
    batch = setup.open("PHONE,MAIN,2,,100,S-1|S-2,,,", "PHONE,MAIN,3,,100,,,,")
    assert "Serial numbers that the system will make: 3" in setup.last_check["notes"]
    assert setup.serial_status("S-1") == "in_stock" and batch["row_count"] == 2
    assert setup.db.scalar(text("SELECT count(*) FROM serial_units")) == 5
    assert setup.db.scalar(text("SELECT count(*) FROM barcodes")) == 5
    assert setup.at_location(phone) == (5, 100)
    setup.item("PHONE2", is_serialized=True)
    assert "already registered" in setup.open("PHONE2,MAIN,1,,100,s-1,,,", status=409)
    setup.check()


def test_a_serial_that_looks_like_a_product_number(setup: Opening) -> None:
    setup.item("PHONE", is_serialized=True)
    set_role_permissions(
        setup.db, "branch_manager", add={"opening:import", "costs:read"},
        remove={"barcodes:write"},
    )
    manager = setup.user("branch_manager", setup.ho)
    line = "PHONE,MAIN,1,,100,8941234567896,,,"
    assert "product barcode number" in setup.open(line, by=manager, branch=setup.ho, status=403)
    setup.open(line)


def test_expired_goods_come_in_but_are_not_sold(setup: Opening) -> None:
    milk = setup.tracked("MILK")
    setup.open(f"MILK,MAIN,4,,10,,OLD-1,,{day(-3)}", f"MILK,MAIN,5,,10,,NEW-1,,{day(60)}")
    assert setup.lots(milk) == {"OLD-1": 4, "NEW-1": 5}
    setup.sell(milk, "5")
    setup.refused("POST", INVOICES, setup.sale(milk, "1"))
    setup.check()


def test_a_batch_that_is_known_with_other_dates(setup: Opening) -> None:
    milk = setup.tracked("MILK")
    setup.buy_lots(milk, {"batch_no": "A", "quantity": "2", "expiry_date": day(50)}, cost="10")
    assert "known with the expiry date" in setup.open(
        f"MILK,B2WH,1,,10,,a,,{day(51)}", branch=setup.b2, status=409)
    setup.open(f"MILK,B2WH,1,,10,,a,{day(-9)},{day(50)}", branch=setup.b2)
    assert setup.lots(milk, setup.b2_loc) == {"A": 1}
    setup.check()


# ------------------------------------------------------------------------------- dates


def test_the_day_of_the_journal(setup: Opening) -> None:
    setup.item("PAN")
    tomorrow = business_today() + timedelta(days=1)
    assert "in the future" in setup.open(
        "PAN,MAIN,1,,5,,,,", status=422, as_of_date=tomorrow.isoformat())
    batch = setup.open("PAN,MAIN,1,,5,,,,")
    assert batch["as_of_date"] == business_today().isoformat()


@pytest.mark.parametrize("cost", ["5", "0"])
def test_a_closed_period(setup: Opening, cost: str) -> None:
    setup.item("PAN")
    start = business_today().replace(day=1)
    setup.db.execute(
        text("UPDATE accounting_periods SET status = 'closed' WHERE start_date <= :d "
             "AND end_date >= :d"), {"d": start})
    setup.db.commit()
    before = setup.everything()
    done = setup.send_file(URL, f"{STOCK}\nPAN,MAIN,1,,{cost},,,,", as_of_date=start.isoformat())
    assert done.status_code in (409, 422) and "CLOSED" in done.text
    assert setup.everything() == before


def test_dates_as_a_spreadsheet_shows_them(setup: Opening) -> None:
    milk = setup.tracked("MILK")
    year = business_today().year + 1
    line = f"MILK,MAIN,1,,10,,A,,03/04/{year}"
    assert "must be a date like" in setup.open(line, status=422)
    assert setup.last_check["needs_date_order"] is True
    setup.open(line, date_order="dmy")
    setup.open(line.replace(",A,", ",B,").replace("MAIN", "B2WH"), date_order="mdy",
               branch=setup.b2)
    dates = dict(setup.db.execute(
        text("SELECT batch_no, expiry_date FROM item_batches")).tuples().all())
    assert dates == {"A": date(year, 4, 3), "B": date(year, 3, 4)} and milk


# ---------------------------------------------------------------- what is already there


def test_the_same_goods_cannot_come_in_twice(setup: Opening) -> None:
    pan = setup.item("PAN")
    setup.item("POT")
    again = key()
    line = "PAN,MAIN,3,,5,,,,"
    first = setup.open(line, branch=setup.ho, key=again)
    retry = setup.http.post(
        URL, json={"csv_content": f"{STOCK}\n{line}"},
        headers={"X-Branch-Id": setup.ho, "Idempotency-Key": again},
    )
    assert retry.status_code == 201 and retry.json() == first
    refused = setup.open("POT,MAIN,1,,5,,,,", line, branch=setup.ho, status=409)
    assert "Row 3: 'PAN' already had opening stock at MAIN" in refused
    setup.open("PAN,B2WH,3,,5,,,,", branch=setup.b2)

    # Sold out: a second opening is unusual, but nothing is counted twice.
    setup.sell(pan, "3")
    setup.open(line, branch=setup.ho)
    assert "already had opening stock" in setup.warnings()[0]
    setup.check()


def test_two_people_import_the_same_file(
    setup: Opening, actor: Actor, test_engine: Engine
) -> None:
    pan = setup.item("PAN")
    payload = CsvTextImportRequest(csv_content=f"{STOCK}\nPAN,MAIN,3,,5,,,,")

    def load() -> Call:
        def run(db: Any) -> Any:
            user = db.get(User, actor.id)
            return import_opening_stock_csv(
                db, payload, actor=user, idempotency_key=key(), **actor.args)

        return run

    first, second = overlap(test_engine, load(), load())
    assert first.row_count == 1
    assert isinstance(second, ConflictError) and "already had opening stock" in second.message
    assert setup.at_location(pan) == (3, 5)
    setup.check()


def test_below_zero_and_being_counted(setup: Opening) -> None:
    setup.allow()
    pan, pot = setup.stocked("PAN", "1", "10"), setup.stocked("POT", "4", "10")
    setup.sell(pan, "3")
    assert "below zero" in setup.open("PAN,MAIN,5,,10,,,,", status=409)
    setup.start()
    setup.enter(pot, "4")
    assert "being counted" in setup.open("POT,MAIN,5,,10,,,,", status=409)
    setup.do("cancel", {"reason": "Not now"})
    setup.open("POT,MAIN,5,,13,,,,")
    assert setup.at_location(pot) == (9, D("11.6667"))
    setup.check()


# ---------------------------------------------------------------------------- branches


def test_places_of_the_active_branch(setup: Opening) -> None:
    pan = setup.item("PAN")
    assert "another branch" in setup.open("PAN,B2WH,1,,5,,,,", branch=setup.ho, status=422)
    setup.open("PAN,,1,,5,,,,", branch=setup.b2)
    assert setup.at_location(pan, setup.b2_loc) == (1, 5)
    assert "required under 'All branches'" in setup.open("PAN,,1,,5,,,,", branch="all", status=422)
    set_role_permissions(setup.db, "branch_manager", add={"opening:import", "costs:read"})
    manager = setup.user("branch_manager", setup.b2)
    assert "'MAIN' not found" in setup.open(
        "PAN,MAIN,1,,5,,,,", branch=setup.b2, by=manager, status=404)


def test_several_branches_in_one_file(setup: Opening) -> None:
    setup.item("PAN")
    set_role_permissions(setup.db, "branch_manager", add={"opening:import", "accounting:read"})
    manager = setup.user("branch_manager", setup.ho)
    both = setup.open("PAN,MAIN,1,,5.5,,,,", "PAN,B2WH,2,,7,,,,", branch="all")
    own = setup.open("PAN,,0,,,,,,", "PAN,B2WH,0,,,,,,", branch="all", status=422)
    assert both["branch_id"] is None and own
    setup.load("products", "sku,name", "NEW,New")
    assert len(setup.at("all", "GET", f"{SETUP}/imports")) == 2
    # A user of one branch does not see stock of several; products belong to everybody.
    seen = setup.at(setup.ho, "GET", f"{SETUP}/imports", by=manager)
    assert [b["import_type"] for b in seen] == ["products"]
    values = setup.db.execute(text(
        "SELECT count(DISTINCT branch_id), sum(debit) FROM journal_lines")).one()
    assert tuple(values) == (2, D("19.5"))
    setup.check()


def test_who_may_import(setup: Opening) -> None:
    pan = setup.item("PAN")
    body = {"csv_content": f"{STOCK}\nPAN,MAIN,1,,5,,,,"}
    set_role_permissions(
        setup.db, "branch_manager", add={"opening:import"}, remove={"costs:read"})
    manager, cashier = setup.user("branch_manager", setup.ho), setup.user("cashier", setup.ho)
    for http in (manager, cashier):
        for url in (URL, f"{URL}/check"):
            assert http.post(url, json=body).status_code == 403
    assert setup.db.scalar(select(func.count()).select_from(StockMovement)) == 0
    assert uuid.UUID(pan)
