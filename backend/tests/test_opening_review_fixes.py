"""Findings of the accounting and security reviews of the opening imports."""

import time
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.domain.branch_scope import BranchScope
from app.domain.pricing import business_today
from app.models.auth import User
from app.schemas.accounting import CsvTextImportRequest, OpeningImportUndoRequest
from app.services import barcode_import_service, settings_service
from app.services.opening_stock_undo import undo_opening_stock
from tests.conftest import set_role_permissions
from tests.opening_setup import SETUP, STOCK, Opening, key
from tests.test_batches import day
from tests.test_concurrent_documents import Actor, actor
from tests.test_document_posting_characterization import INV, shop

__all__ = ["actor", "shop"]  # fixtures
D = Decimal
EQUITY = "opening_equity"
CODES = "sku,name,unit,unit_factor,barcode,kind,primary,buy_default,sell_default"
CHANGED = "cost of these products changed since: 'PAN'"


@pytest.fixture()
def setup(shop: Any) -> Opening:
    return Opening(shop)


def run(setup: Opening, statement: str, **values: Any) -> None:
    setup.db.execute(text(statement), values)
    setup.db.commit()


# ---------------------------------------------------------------- undo: value and cost


def test_a_late_bill_after_everything_else_was_sold(setup: Opening) -> None:
    """The import is all that is left at the place, but the bill made it worth more."""
    pan = setup.item("PAN")
    po = setup.order({"item_id": pan, "quantity_ordered": "7", "unit_cost": "10"})
    receipt = setup.receive(po, {"quantity_received": "7"})
    setup.sell(pan, "7")
    batch = setup.open("PAN,MAIN,7,,10,,,,")
    setup.bill({"po_receipt_line_id": receipt["lines"][0]["id"], "quantity": "7",
                "unit_price": "12"})
    assert setup.at_location(pan)[1] > 10
    before = setup.everything()
    assert CHANGED in setup.undo(batch, status=409)
    assert setup.everything() == before


def test_less_than_a_step_is_a_change_too(setup: Opening) -> None:
    setup.item("PAN", unit_of_measure="kg", whole_units_only=False)
    batch = setup.open("PAN,MAIN,0.4,,10,,,,")
    run(setup, "UPDATE inventory_balances SET unit_cost = 10.0001")
    assert CHANGED in setup.undo(batch, status=409)


def test_an_import_from_before_phase_40(setup: Opening) -> None:
    """It booked quantity x cost, not the average, and stored no costs."""
    setup.item("PAN")
    batch = setup.open("PAN,MAIN,7,,10,,,,")
    run(setup, "UPDATE stock_movements SET total_cost = 70.0003")
    run(setup, "UPDATE opening_import_batches SET total_value = 70.0003")
    assert CHANGED in setup.undo(batch, status=409)
    run(setup, "UPDATE opening_import_batches SET summary = '{}'")
    run(setup, "UPDATE inventory_balances SET unit_cost = 10.0002")
    assert "or cannot be taken out exactly" in setup.undo(batch, status=409)
    run(setup, "UPDATE inventory_balances SET unit_cost = 10")
    setup.undo(batch)


def test_the_cost_of_the_product_goes_back(setup: Opening) -> None:
    def cost(item: str) -> Decimal:
        return D(setup.ok(f"/api/items/{item}", method="GET")["unit_cost"])

    pan, pot = setup.item("PAN", unit_cost="5"), setup.item("POT", unit_cost="5")
    jar = setup.item("JAR", unit_cost="5")
    setup.open("JAR,B2WH,1,,8,,,,", branch="all")
    lines = ("PAN,MAIN,2,,50,,,,", "POT,MAIN,2,,50,,,,", "JAR,MAIN,1,,50,,,,")
    batch = setup.open(*lines)
    assert [cost(i) for i in (pan, pot, jar)] == [50, 50, 29]
    setup.ok(f"/api/items/{pot}", {"unit_cost": "60"}, method="PATCH")
    setup.undo(batch)
    # Before the import; typed by hand since; the stock in the other branch.
    assert [cost(i) for i in (pan, pot, jar)] == [5, 60, 8]
    assert setup.audit("setup.undo_opening_stock")["restored_costs_of"] == ["PAN"]
    listed = setup.at("all", "GET", f"{SETUP}/imports")
    assert not any("item_costs" in b["summary"] for b in [batch, *listed])
    assert "item_costs" not in setup.audit("setup.import_opening_stock")
    setup.check()


@pytest.mark.parametrize("order", ["012", "021", "102", "120", "201", "210"])
def test_several_imports_undone_in_any_order(setup: Opening, order: str) -> None:
    pan = setup.item("PAN", unit_cost="5")
    setup.ok("/api/locations", {"code": "EXTRA", "name": "Extra"})
    batches = [
        setup.open(f"PAN,{place},2,,{cost},,,,", branch="all")
        for place, cost in (("MAIN", 50), ("B2WH", 50), ("EXTRA", 10))
    ]
    for number in order:
        setup.undo(batches[int(number)], branch="all")
    assert D(setup.ok(f"/api/items/{pan}", method="GET")["unit_cost"]) == 5
    setup.check()


def test_a_cost_that_a_purchase_confirmed_stays(setup: Opening) -> None:
    pan = setup.item("PAN", unit_cost="5")
    batch = setup.open("PAN,B2WH,2,,50,,,,", branch="all")
    po = setup.order({"item_id": pan, "quantity_ordered": "2", "unit_cost": "50"})
    setup.receive(po, {"quantity_received": "2"})
    setup.sell(pan, "2")
    setup.undo(batch, branch="all")
    assert D(setup.ok(f"/api/items/{pan}", method="GET")["unit_cost"]) == 50
    setup.check()


# ----------------------------------------------------------- undo: which movements


def test_a_reference_that_looks_like_an_import(setup: Opening) -> None:
    pan = setup.item("PAN")
    body = {"item_id": pan, "location_id": setup.main, "quantity": "1", "unit_cost": "5",
            "movement_type": "opening_balance", "reference_id": " open-stk-00001"}
    assert setup.http.post("/api/inventory/receive", json=body).status_code == 422
    setup.ok("/api/inventory/receive", {**body, "reference_id": "OLD-1"})
    # As it was possible before.
    run(setup, "UPDATE stock_movements SET reference_id = 'OPEN-STK-00001'")
    pot = setup.item("POT")
    batch = setup.open("POT,MAIN,2,,5,,,,")
    assert batch["batch_code"] == "OPEN-STK-00001"
    linked = setup.db.execute(text(
        "SELECT item_id, journal_entry_id IS NOT NULL FROM stock_movements")).tuples()
    assert {str(i): has for i, has in linked} == {pan: False, pot: True}
    assert "do not match" in setup.undo(batch, status=409)
    run(setup, "UPDATE stock_movements SET reference_id = 'OLD-1' WHERE item_id = :i", i=pan)
    setup.undo(batch)


def test_undo_commits_once_after_its_locks(
    setup: Opening, actor: Actor, test_engine: Engine
) -> None:
    setup.item("PAN")
    batch = setup.open("PAN,MAIN,2,,5,,,,")
    # Something for bootstrap_accounting_defaults to repair, which it commits.
    run(setup, "UPDATE system_settings SET default_bank_account_id = NULL")
    seen: list[str] = []

    def statement(_c: Any, _cur: Any, sql: str, *_: Any) -> None:
        if "qistarah_opening_stock" in sql:
            seen.append("lock")

    def commit(_c: Any) -> None:
        seen.append("commit")

    event.listen(test_engine, "before_cursor_execute", statement)
    event.listen(test_engine, "commit", commit)
    try:
        with Session(test_engine) as db:
            undo_opening_stock(
                db, uuid.UUID(batch["id"]), OpeningImportUndoRequest(reason="Wrong file"),
                actor=db.get(User, actor.id), **actor.args,
            )
    finally:
        event.remove(test_engine, "before_cursor_execute", statement)
        event.remove(test_engine, "commit", commit)
    assert seen == ["commit", "lock", "commit"]


def test_the_same_key_after_an_undo(setup: Opening) -> None:
    setup.item("PAN")
    again = key()
    line = "PAN,MAIN,2,,5,,,,"
    batch = setup.open(line, key=again)
    body = {"csv_content": f"{STOCK}\n{line}"}

    def retry(url: str, body: Any) -> Any:
        return setup.http.post(url, json=body, headers={"Idempotency-Key": again})

    url = f"{SETUP}/import/opening-stock"
    assert retry(url, body).json() == batch
    setup.undo(batch)
    refused = retry(url, body)
    assert refused.status_code == 409 and "was undone" in refused.text
    setup.open(line)

    url = f"{SETUP}/import/opening-balances"
    code = setup.db.scalar(text(
        "SELECT code FROM accounts WHERE account_subtype = 'cash_bank' ORDER BY code LIMIT 1"))
    body = {"csv_content": f"account_code,debit\n{code},5",
            "as_of_date": business_today().isoformat()}
    first = retry(url, body)
    assert first.status_code == 201 and retry(url, body).json() == first.json()
    setup.ok(f"/api/accounting/journal-entries/{first.json()['journal_entry_id']}/reverse",
             {"reason": "Wrong numbers"})
    refused = retry(url, body)
    assert refused.status_code == 409 and "was undone" in refused.text


def test_undo_of_goods_that_are_expired_now(setup: Opening) -> None:
    setup.tracked("MILK")
    expired = setup.open(f"MILK,MAIN,3,,10,,A,,{day(-1)}", branch=setup.ho)
    setup.tracked("RICE")
    fresh = setup.open(f"RICE,MAIN,3,,10,,A,,{day(1)}", branch=setup.ho)
    set_role_permissions(
        setup.db, "branch_manager", add={"opening:import", "costs:read"},
        remove={"stock:batch_correct"},
    )
    manager = setup.user("branch_manager", setup.ho)
    assert "expired goods: 'MILK'" in setup.undo(expired, status=403, by=manager)
    setup.undo(fresh, by=manager)
    setup.undo(expired)


# ------------------------------------------------------------------------ accounts


def test_a_typed_opening_balance_counts_too(setup: Opening) -> None:
    ids = {code: i for code, i in setup.db.execute(
        text("SELECT code, CAST(id AS text) FROM accounts"))}
    cash, equity = "1000", "3000"

    def load(code: str, status: int = 201) -> Any:
        return setup.load(
            "opening-balances", f"{code},5", header="account_code,debit", status=status,
            as_of_date=business_today().isoformat(), branch=setup.ho,
        )

    typed = setup.ok("/api/accounting/journal-entries", {
        "entry_date": business_today().isoformat(), "memo": "Opening", "is_opening": True,
        "post_immediately": True,
        "lines": [{"account_id": ids[cash], "debit": "9"},
                  {"account_id": ids[equity], "credit": "9"}],
    })
    message = load(cash, status=409)
    assert typed["entry_number"] in message and "with the same date" in message
    load("1010")  # the balancing account 3000 is in both
    setup.ok(f"/api/accounting/journal-entries/{typed['id']}/reverse", {"reason": "Wrong"})
    load(cash)


def test_inventory_accounts_of_an_item_and_a_place(setup: Opening) -> None:
    for code in ("1201", "1202"):
        setup.ok("/api/accounting/accounts", {
            "code": code, "name": f"Stock {code}", "account_type": "asset",
            "account_subtype": "inventory", "normal_balance": "debit",
        })
    for sku in ("PAN", "POT", "JAR"):
        setup.item(sku)
    account = "(SELECT id FROM accounts WHERE code = '{}')"
    run(setup, "UPDATE inventory_items SET inventory_account_id = "
               f"{account.format('1201')} WHERE sku = 'PAN'")
    run(setup, "UPDATE locations SET inventory_account_id = "
               f"{account.format('1202')} WHERE code = 'B2WH'")

    def values() -> dict[str, Decimal]:
        setup.db.expire_all()
        return {code: balance for code, balance in setup.db.execute(text(
            "SELECT code, current_balance FROM accounts WHERE account_subtype = 'inventory' "
            "AND current_balance <> 0"))}

    batch = setup.open(
        "PAN,B2WH,1,,1,,,,", "POT,B2WH,1,,20,,,,", "JAR,MAIN,1,,300,,,,", branch="all")
    assert values() == {"1201": 1, "1202": 20, "1200": 300}
    setup.check()
    setup.undo(batch, branch="all")
    assert values() == {} and setup.balance(INV) == setup.balance(EQUITY) == 0
    setup.check()


@pytest.mark.parametrize(
    "extra",
    [
        '"rows":[{"account_code":"1000","debit":"1E+900000000"}]',
        '"rows":[{"account_code":"1000","debit":"1E-900000000"}]',
        '"rows":[{"account_code":"1000","credit":10000000000}]',
        '"rows":[{"account_code":"10\\u000000","debit":1}]',
        '"rows":[{"account_code":"1000","debit":1,"description":"\\u0000"}]',
        '"rows":[' + ",".join(['{"account_code":"1000"}'] * 20_001) + "]",
        '"file_name":"a\\u0000.csv","csv_content":"account_code,debit\\n1000,1"',
    ],
    ids=["large", "small", "number", "nul-code", "nul-text", "rows", "nul-name"],
)
def test_account_rows_have_limits(setup: Opening, extra: str) -> None:
    for tail in ("", "/check"):
        started = time.perf_counter()
        done = setup.http.post(
            f"{SETUP}/import/opening-balances{tail}",
            content=f'{{"as_of_date":"{business_today()}",{extra}}}',
            headers={"Content-Type": "application/json", "X-Branch-Id": setup.ho},
        )
        assert done.status_code == 422, done.text[:300]
        assert time.perf_counter() - started < 2


def test_no_nul_in_a_file_name(setup: Opening) -> None:
    setup.item("PAN")
    for url in ("setup/import/products", "setup/import/opening-stock", "setup/import/barcodes",
                "inventory/reorder-settings/import"):
        done = setup.http.post(f"/api/{url}", json={"csv_content": "sku", "file_name": "a\x00"})
        assert done.status_code == 422 and "Control characters" in done.text, url


# --------------------------------------------------------------------- large files


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("sku,name,unit_cost\nA,Pan," + "1" * 131_000 + "x", "not a number"),
        (",".join(["sku"] * 100_000) + "\nA", "Too many columns"),
        ("sku" + "," * 1_000_000 + "\nA" * 1000, "Too many columns"),
    ],
    ids=["digits", "doubles", "blanks"],
)
def test_a_file_made_to_be_slow(setup: Opening, content: str, message: str) -> None:
    started = time.perf_counter()
    done = setup.http.post(f"{SETUP}/import/products", json={"csv_content": content})
    assert done.status_code == 422 and message in done.json()["detail"]
    assert time.perf_counter() - started < 1


def test_a_cell_with_many_serial_numbers(setup: Opening) -> None:
    """Two numbers that differ only in an invisible character, at the end of a long list."""
    setup.item("PHONE", is_serialized=True)
    numbers = [f"N{i}" for i in range(18_000)] + ["LAST", "LA\u200bST"]
    started = time.perf_counter()
    done = setup.http.post(f"{SETUP}/import/opening-stock", json={
        "csv_content": f"{STOCK}\nPHONE,MAIN,{len(numbers)},,5,{';'.join(numbers)},,,"})
    assert done.status_code == 422 and "Duplicate serial number" in done.text
    assert time.perf_counter() - started < 5


def test_too_many_new_serial_numbers(setup: Opening) -> None:
    setup.item("PHONE", is_serialized=True)
    assert "1,000,000,000 serial numbers" in setup.open(
        "PHONE,MAIN,1000000000,,5,,,,", status=422)


def test_many_products_with_a_default_pack(setup: Opening, actor: Actor) -> None:
    count = 10_000
    run(setup, """
        INSERT INTO inventory_items (id, sku, name, item_type, unit_of_measure, whole_units_only,
            min_stock_threshold, unit_cost, is_serialized, status, negative_stock_policy, vat_rate,
            attributes)
        SELECT gen_random_uuid(), 'P' || n, 'P' || n, 'goods', 'pcs', true, 0, 0, false, 'active',
            'inherit', 0, '{}' FROM generate_series(1, :n) n
    """, n=count)
    lines = "\n".join(f"P{n},,carton,12,,,,yes,yes" for n in range(1, count + 1))
    scope: BranchScope = actor.args["scope"]
    started = time.perf_counter()
    checked = barcode_import_service.check_barcodes_csv(
        setup.db, CsvTextImportRequest(csv_content=f"{CODES}\n{lines}"), scope=scope)
    assert checked.problem_count == 0 and time.perf_counter() - started < 5


def test_the_unit_list_is_written_once(
    setup: Opening, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = []
    read = settings_service.allowed_units_of
    monkeypatch.setattr(
        settings_service, "allowed_units_of", lambda s: reads.append(1) or read(s))
    user = setup.db.scalar(text("SELECT id FROM users LIMIT 1"))
    settings_service.append_allowed_units(
        setup.db, ["bag", "pcs", "tin", "bag"], actor_id=user)
    settings = settings_service.get_system_settings(setup.db)
    assert len(reads) == 1 and settings.allowed_units[-2:] == ["bag", "tin"]
    assert settings.allowed_units.count("pcs") == 1


# ------------------------------------------------------------------------- rights


def test_rights_that_the_item_pages_need_too(setup: Opening) -> None:
    setup.item("PAN")
    codes = {"csv_content": f"{CODES}\nPAN,,,,ONE,internal,,,"}
    names = {"csv_content": "sku,name\nNEW,New"}
    everything = {"opening:import", "costs:read", "items:read", "items:write", "barcodes:write"}
    manager = setup.user("branch_manager", setup.ho)

    def refused(missing: str, method: str, url: str, body: Any = None) -> None:
        set_role_permissions(
            setup.db, "branch_manager", add=everything - {missing}, remove={missing})
        res = manager.request(method, f"{SETUP}/{url}", json=body)
        assert res.status_code == 403 and missing in res.text, url

    refused("items:read", "GET", "export/barcodes")
    for tail in ("", "/check"):
        refused("items:read", "POST", f"import/barcodes{tail}", codes)
        refused("items:write", "POST", f"import/products{tail}", names)


def test_a_check_does_not_tell_what_is_in_stock(setup: Opening) -> None:
    pan = setup.item("PAN", unit_of_measure="kg", whole_units_only=False)
    setup.buy(pan, "7", "9.77")
    body = {"csv_content": f"{STOCK}\nPAN,MAIN,3.3333,,13.3333,,,,"}
    checked = setup.ok(f"{SETUP}/import/opening-stock/check", body)
    typed = (D("3.3333") * D("13.3333")).quantize(D("0.0001"))
    assert D(checked["total_value"]) == D(checked["warehouses"][0]["value"]) == typed

    body = {"csv_content": f"{STOCK}\nPAN,MAIN,9999999995,,0.0001,,,,"}
    assert setup.ok(f"{SETUP}/import/opening-stock/check", body)["problems"] == []
    done = setup.http.post(f"{SETUP}/import/opening-stock", json=body)
    assert done.status_code == 422 and "quantity of 'PAN' is too large" in done.text
    assert setup.at_location(pan) == (7, D("9.77"))
