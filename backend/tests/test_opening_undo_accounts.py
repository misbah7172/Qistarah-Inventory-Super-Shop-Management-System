"""Taking an opening stock import back, and the opening balances of accounts."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.core.exceptions import ConflictError
from app.domain.pricing import business_today
from app.models.auth import User
from app.schemas.accounting import OpeningImportUndoRequest
from app.services.opening_stock_undo import undo_opening_stock
from tests.conftest import set_role_permissions
from tests.opening_setup import SETUP, Opening, key
from tests.test_batches import day
from tests.test_concurrent_batches import _sell
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_document_posting_characterization import INV, shop

__all__ = ["actor", "shop"]  # fixtures
D = Decimal
EQUITY = "opening_equity"
ACCOUNTS = "account_code,debit,credit,description"


@pytest.fixture()
def setup(shop: Any) -> Opening:
    return Opening(shop)


FILE = [
    "PHONE,MAIN,2,,100,S-1;S-2,,,", "PHONE,MAIN,1,,103,,,,", "PAN,MAIN,3,,10,,,,",
    f"MILK,MAIN,3,,10,,A,,{day(90)}", f"MILK,MAIN,4,,11,,B,,{day(-1)}",
]


def products(setup: Opening) -> tuple[str, str, str]:
    return (
        setup.item("PHONE", is_serialized=True), setup.item("PAN"),
        setup.tracked("MILK", unit_of_measure="kg", whole_units_only=False),
    )


def test_undo_and_import_again(setup: Opening) -> None:
    phone, pan, milk = products(setup)
    batch = setup.open(*FILE)
    again = key()
    undone = setup.undo(batch, key=again)
    assert undone["undone_at"] and undone["undo_reason"] == "Wrong file"
    assert undone["undone_by_username"] == "shop_admin"
    assert sum(D(c) for _, _, c in setup.journal(undone["undo_journal_entry_id"])) == D(
        batch["total_value"])
    for item in (phone, pan, milk):
        assert setup.at_location(item) == (0, 0)
    assert setup.lots(milk) == {} and setup.balance(INV) == setup.balance(EQUITY) == 0
    assert D(setup.ok(f"/api/items/{pan}", method="GET")["unit_cost"]) == 0
    assert setup.db.scalar(text("SELECT count(*) FROM serial_units")) == 0
    assert setup.db.scalar(text("SELECT count(*) FROM barcodes")) == 0
    numbers = setup.audit("setup.undo_opening_stock")["deleted_serial_numbers"]["PHONE"]
    assert {"S-1", "S-2"} < set(numbers) and len(numbers) == 3
    dates = setup.db.execute(text(
        "SELECT count(DISTINCT entry_date), count(*) FROM journal_entries")).one()
    assert tuple(dates) == (1, 2)
    setup.check()

    assert setup.undo(batch, key=again) == undone
    assert "already undone" in setup.undo(batch, status=409)
    setup.open(*FILE)
    assert not setup.warnings() and setup.at_location(phone) == (3, 101)
    setup.check()


def test_the_cost_before_the_import_comes_back(setup: Opening) -> None:
    pan = setup.stocked("PAN", "7", "9.77")
    batch = setup.open("PAN,MAIN,3,,13.3333,,,,")
    setup.check()
    setup.undo(batch)
    assert setup.at_location(pan) == (7, D("9.77"))
    setup.check()


def test_undo_with_a_bill_that_changed_the_cost(setup: Opening) -> None:
    """The bill put a price difference on the mixed stock: the undo could not be exact."""
    pan = setup.item("PAN")
    po = setup.order({"item_id": pan, "quantity_ordered": "7", "unit_cost": "9.77"})
    receipt = setup.receive(po, {"quantity_received": "7"})
    batch = setup.open("PAN,MAIN,3,,13.3333,,,,")
    setup.bill({"po_receipt_line_id": receipt["lines"][0]["id"], "quantity": "7",
                "unit_price": "10.0133"})
    before = setup.everything()
    assert "cost of these products changed since: 'PAN'" in setup.undo(batch, status=409)
    assert setup.everything() == before


def test_undo_is_refused_when_something_happened(setup: Opening) -> None:
    phone, pan, milk = products(setup)
    batch = setup.open(*FILE)
    before = setup.everything()

    def refused(message: str) -> None:
        nonlocal before
        before = setup.everything()
        assert message in setup.undo(batch, status=409)
        assert setup.everything() == before

    setup.db.execute(text("UPDATE inventory_balances SET quantity_reserved = 1 "
                          "WHERE item_id = :i"), {"i": pan})
    setup.db.commit()
    refused("are reserved: 'PAN'")
    setup.db.execute(text("UPDATE inventory_balances SET quantity_reserved = 0"))
    setup.db.commit()

    setup.start()
    setup.enter(pan, "3")
    refused("being counted")
    setup.do("cancel", {"reason": "Not now"})

    setup.db.execute(text("UPDATE serial_units SET status = 'damaged' "
                          "WHERE serial_number = 'S-1'"))
    setup.db.commit()
    refused("'S-1' is 'damaged'")
    setup.db.execute(text("UPDATE serial_units SET status = 'in_stock'"))
    setup.db.commit()

    moved = setup.move({"from_batch_id": setup.batch_id(milk, "A"),
                        "to": {"batch_id": setup.batch_id(milk, "B")}, "quantity": "1"})
    assert moved.status_code in (200, 201), moved.text
    refused("sold, moved or corrected since: 'MILK'")
    setup.sell(pan, "1")
    refused("'MILK', 'PAN'")
    assert phone


def test_undo_and_a_sale_at_the_same_moment(
    setup: Opening, actor: Actor, test_engine: Engine
) -> None:
    pan, pot = setup.item("PAN"), setup.item("POT")
    batches = [setup.open(f"{sku},MAIN,3,,5,,,,") for sku in ("PAN", "POT")]

    def undo(batch: Any) -> Call:
        payload = OpeningImportUndoRequest(reason="Wrong file")
        return lambda db: undo_opening_stock(
            db, uuid.UUID(batch["id"]), payload, actor=db.get(User, actor.id), **actor.args)

    undone, sale = overlap(test_engine, undo(batches[0]), _sell(setup, actor, pan, "1"))
    assert undone.undone_at is not None and isinstance(sale, ConflictError)
    sale, refused = overlap(test_engine, _sell(setup, actor, pot, "1"), undo(batches[1]))
    assert isinstance(refused, ConflictError) and "sold, moved or corrected" in refused.message
    assert setup.at_location(pan) == (0, 0) and setup.at_location(pot) == (2, 5)
    setup.check()


def test_undo_in_a_closed_period(setup: Opening) -> None:
    setup.item("PAN")
    batch = setup.open("PAN,MAIN,3,,0,,,,")
    setup.db.execute(text("UPDATE accounting_periods SET status = 'closed' "
                          "WHERE start_date <= :d AND end_date >= :d"), {"d": business_today()})
    setup.db.commit()
    before = setup.everything()
    done = setup.http.post(f"{SETUP}/imports/{batch['id']}/undo", json={"reason": "Wrong"})
    assert done.status_code in (409, 422) and "CLOSED" in done.text
    assert setup.everything() == before


def test_which_imports_can_be_undone(setup: Opening) -> None:
    setup.item("PAN")
    own = setup.open("PAN,MAIN,1,,5,,,,", branch=setup.ho)
    both = setup.open("PAN,B2WH,1,,5,,,,", branch="all")
    assert both["branch_id"] == setup.b2
    setup.undo(both, branch=setup.b2)
    both = setup.open("PAN,B2WH,1,,5,,,,", branch="all")
    setup.item("POT")
    several = setup.open("POT,B2WH,1,,5,,,,", "POT,MAIN,1,,5,,,,", branch="all")
    assert "All branches" in setup.undo(several, status=422, branch=setup.ho)
    setup.undo(several, branch="all")
    made = setup.load("products", "sku,name", "NEW,New")
    assert "Only opening stock" in setup.undo(made, status=422)

    set_role_permissions(setup.db, "branch_manager", add={"opening:import", "costs:read"})
    manager = setup.user("branch_manager", setup.b2)
    setup.undo(own, status=404, by=manager)
    setup.undo(several, status=404, by=manager)
    setup.undo(both, by=manager, branch=setup.b2)
    cashier = setup.user("cashier", setup.ho)
    setup.undo(own, status=403, by=cashier)
    setup.check()


# ------------------------------------------------------------- balances of accounts


def accounts(setup: Opening, *lines: str, **how: Any) -> Any:
    return setup.load(
        "opening-balances", *lines, header=ACCOUNTS,
        **{"as_of_date": business_today().isoformat(), "branch": setup.ho, **how},
    )


def test_account_balances(setup: Opening) -> None:
    code = setup.db.scalar(text(
        "SELECT code FROM accounts WHERE account_subtype = 'cash_bank' ORDER BY code LIMIT 1"))
    loss = setup.db.scalar(text(
        "SELECT code FROM accounts WHERE account_subtype = 'retained_earnings' LIMIT 1"))
    inventory = setup.db.scalar(text(
        "SELECT code FROM accounts WHERE account_subtype = 'inventory' LIMIT 1"))
    before = setup.everything()
    accounts(setup, f"{code},100,0,", "", "0000,1,,", f"{inventory},1,,", f"{loss},5,5,",
             f"{loss},,1.23456,", status=404)
    assert [p["row"] for p in setup.last_check["problems"]] == [4, 5, 6, 7]
    assert "control account" in setup.messages()[1]
    assert setup.last_check["problems"][0]["sku"] == "0000"
    assert setup.everything() == before
    assert "do not balance" in accounts(
        setup, f"{code},100,,", status=422, auto_balance_opening_equity=False)

    batch = accounts(setup, f"{code},100,0,Till", f"{loss},0,30,")
    assert D(batch["total_value"]) == 100 and "goes to Opening" in setup.last_check["notes"][0]
    assert setup.balance(EQUITY) == 70
    assert "already has an opening balance" in accounts(setup, f"{code},5,,", status=409)
    accounts(setup, f"{code},5,,", branch=setup.b2)
    accounts(setup, f"{code},5,,", branch="all", status=422)
    setup.ok(f"/api/accounting/journal-entries/{batch['journal_entry_id']}/reverse",
             {"reason": "Wrong numbers"})
    accounts(setup, f"{code},60,,", f"{loss},,60,")
    setup.reconcile()
