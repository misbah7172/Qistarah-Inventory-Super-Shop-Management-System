"""Barcodes (phase 35): pack codes, primary codes, scale labels, labels, migration."""

import importlib.util
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.barcodes import build_internal, check_digit
from app.domain.branch_scope import BranchScope
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem
from app.models.manufacturing import SerialSequence
from app.models.settings import AuditLog
from app.services.barcode_service import INTERNAL_COUNTER, find_scan
from app.services.role_service import get_role_by_code
from tests.conftest import set_role_permissions
from tests.test_document_posting_characterization import shop
from tests.test_prices import WHOLESALE, Prices, _alembic, prices

__all__ = ["prices", "shop"]  # fixtures

PIECE, CARTON = "8901234567890", "18901234567897"
WEIGHT = {
    "prefix": "20", "item_digits": 5, "value_type": "weight", "value_digits": 5, "divisor": 1000
}
PRICE = WEIGHT | {"prefix": "21", "value_type": "price", "divisor": 100}


def _add(p: Prices, value: str, *, by: Any = None, status: int = 201, **extra: Any) -> Any:
    body = {"barcode_value": value, "entity_type": "item", "item_id": p.pan, **extra}
    res = (by or p.http).post("/api/barcodes", json=body)
    assert res.status_code == status, f"{res.status_code} {res.text}"
    return res.json()


def _refused(p: Prices, value: str, status: int, **extra: Any) -> str:
    return str(_add(p, value, status=status, **extra)["detail"])


def _scan(p: Prices, code: str, *, by: Any = None, branch: str | None = None) -> Any:
    headers = {"X-Branch-Id": branch} if branch else {}
    res = (by or p.http).post("/api/barcodes/resolve", json={"code": code}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _entry(scan: Any, price: str | None = None) -> dict[str, Any]:
    """The line a screen sends for a scan."""
    entry = {
        "unit_code": scan["unit"]["unit_code"], "unit_factor": scan["unit"]["unit_factor"],
        "quantity": scan["quantity"],
    }
    value = price or scan["unit_price"]
    return entry if value is None else entry | {"unit_price": value}


def _codes(p: Prices, item: str | None = None, **params: Any) -> list[Any]:
    res = p.http.get("/api/barcodes", params={"item_id": item or p.pan, **params})
    assert res.status_code == 200
    return list(res.json())


def _formats(p: Prices, *formats: dict[str, Any], status: int = 200) -> Any:
    res = p.http.patch("/api/settings", json={"scale_barcode_formats": list(formats)})
    assert res.status_code == status, res.text
    return res.json()


def _label(prefix: str, scale_code: int, value: int) -> str:
    body = f"{prefix}{scale_code:05d}{value:05d}"
    return body + check_digit(body)


def _audits(p: Prices, action: str) -> list[dict[str, Any]]:
    p.db.rollback()
    return list(
        p.db.scalars(
            select(AuditLog.details).where(AuditLog.action == action).order_by(AuditLog.created_at)
        )
    )


@pytest.fixture()
def coded(prices: Prices) -> Prices:
    """The pan with a piece code and a code on its carton of 12, 60 pieces in stock at 50."""
    p = prices
    _add(p, PIECE)
    _add(p, CARTON, item_unit_id=p.carton)
    order = p.order({"item_id": p.pan, "quantity_ordered": "60", "unit_cost": "50"})
    p.receive(order, {"quantity_received": "60"})
    return p


# ------------------------------------------------------------------------------ scans


def test_scan_gives_unit_factor_and_quantity(coded: Prices) -> None:
    p = coded
    for code in (PIECE, "]E08901234567890\r", "৮৯০১২৩৪৫৬৭৮৯০"):
        piece = _scan(p, code)
        assert (piece["status"], piece["source"]) == ("matched", "barcode")
        assert piece["unit"] == {"unit_code": "pcs", "unit_factor": "1", "is_active": True}
        assert piece["quantity"] == "1" and piece["unit_price"] is None
    carton = _scan(p, CARTON)
    assert carton["unit"] == {
        "unit_code": "carton", "unit_factor": "12.000000", "is_active": True
    }
    assert carton["quantity"] == "1" and carton["item"]["sku"] == "PAN"
    # A SKU still scans as one base unit, a Bangla keyboard gives a hint.
    sku = _scan(p, "pan")
    assert (sku["source"], sku["unit"]["unit_code"]) == ("sku", "pcs")
    assert "keyboard to English" in _scan(p, "কখগ")["message"]
    assert _scan(p, "nothing\x00")["status"] == "unknown"


def test_upc_and_ean_forms_are_one_code(prices: Prices) -> None:
    p = prices
    _add(p, "012345678905")
    assert _scan(p, "0012345678905")["item"]["id"] == p.pan
    assert _scan(p, "012345678905")["item"]["id"] == p.pan
    other = p.item("LID")
    assert "already belongs to SKU PAN" in _refused(p, "0012345678905", 409, item_id=other)
    _add(p, "Ab-1")
    assert "SKU PAN" in _refused(p, "aB-1", 409, item_id=other)


def test_carton_scan_sells_twelve_pieces(coded: Prices) -> None:
    p = coded
    p.set("1150", unit_code="carton")
    line = {"item_id": p.pan, "entry": _entry(_scan(p, CARTON))}
    invoice = p.invoice(line)
    assert Decimal(invoice["total"]) == 1150
    assert Decimal(invoice["lines"][0]["quantity"]) == 12
    assert p.stock(p.pan)[0] == "48.0000"
    # The same for quick sale, at the calculated price when the carton has none.
    p.set(None, unit_code="carton")
    sale = p.ok("/api/sales/quick-sale", {"lines": [line]})
    assert Decimal(sale["invoice"]["total"]) == 1200
    assert p.stock(p.pan)[0] == "36.0000"
    p.reconcile()


def test_carton_scan_receives_twelve_pieces(coded: Prices) -> None:
    p = coded
    order = p.order({"item_id": p.pan, "quantity_ordered": "24", "unit_cost": "50"})
    p.receive(order, {"entry": _entry(_scan(p, CARTON))})
    assert p.stock(p.pan)[0] == "72.0000"
    p.reconcile()


def test_carton_scan_transfers_twelve_pieces(coded: Prices) -> None:
    p = coded
    store = p.ok("/api/locations", {"code": "STORE2", "name": "Store 2"})["id"]
    transfer = p.ok(
        "/api/transfers",
        {
            "source_location_id": p.main, "dest_location_id": store, "dispatch_immediately": True,
            "lines": [{"item_id": p.pan, "entry": _entry(_scan(p, CARTON))}],
        },
    )
    p.ok(
        f"/api/transfers/{transfer['id']}/receive",
        {"lines": [{
            "transfer_line_id": transfer["lines"][0]["id"], "entry": _entry(_scan(p, CARTON)),
        }]},
    )
    rows = p.db.execute(
        text("SELECT quantity_on_hand FROM inventory_balances ORDER BY quantity_on_hand")
    ).scalars().all()
    assert rows == [12, 48]


def test_shipment_scan_counts_base_units(coded: Prices) -> None:
    p = coded
    assert Decimal(p.ok("/api/shipments/scan", {"code": CARTON})["quantity"]) == 12
    assert Decimal(p.ok("/api/shipments/scan", {"code": PIECE})["quantity"]) == 1


def test_switched_off_carton(coded: Prices) -> None:
    p = coded
    order = p.order({"item_id": p.pan, "entry": {"unit_code": "carton", "quantity": "1"}})
    p.ok(f"/api/items/{p.pan}/units/{p.carton}", {"is_active": False}, method="PATCH")
    scan = _scan(p, CARTON)
    assert scan["status"] == "matched" and scan["unit"]["is_active"] is False
    assert "switched off" in scan["message"]
    line = {"item_id": p.pan, "entry": _entry(scan)}
    res = p.send("POST", "/api/sales/quick-sale", {"lines": [line]})
    assert res.status_code == 422 and "switched off" in res.json()["detail"]
    # An order in cartons can still be received by scanning.
    p.receive(order, {"entry": _entry(scan)})
    assert p.stock(p.pan)[0] == "72.0000"
    assert "switched off" in _refused(p, "CARTON-2", 422, item_unit_id=p.carton)


def test_ordinary_scan_is_one_query(coded: Prices, test_engine: Engine) -> None:
    p = coded
    p.db.commit()
    scope = BranchScope.single(uuid.UUID(p.ho))
    statements: list[tuple[str, Any]] = []

    def count(_c: Any, _cur: Any, statement: str, params: Any, *_rest: Any) -> None:
        statements.append((statement, params))

    event.listen(test_engine, "before_cursor_execute", count)
    try:
        with Session(test_engine) as db:
            for code, factor in ((PIECE, 1), (CARTON, 12)):
                statements.clear()
                match = find_scan(db, code, scope)
                assert (match.sku, match.unit_factor) == ("PAN", factor)
                assert len(statements) == 1
                scan = statements[0]
            assert find_scan(db, "").status == "unknown"
    finally:
        event.remove(test_engine, "before_cursor_execute", count)
    # The real statement can use the unique index (seen on a small table without other plans).
    p.db.execute(text("SET LOCAL enable_seqscan = off"))
    rows = p.db.connection().exec_driver_sql(f"EXPLAIN {scan[0]}", scan[1])
    plan = "\n".join(row[0] for row in rows)
    assert "uq_barcodes_scan_key_active" in plan


# ------------------------------------------------------------------------ duplicates


def test_duplicate_names_the_owner(coded: Prices) -> None:
    p = coded
    other = p.item("LID")
    assert _refused(p, PIECE, 409, item_id=other) == (
        f"Barcode {PIECE} already belongs to SKU PAN (PAN)"
    )
    assert _refused(p, CARTON, 409, item_id=other).endswith("SKU PAN (PAN), carton")
    # One code cannot mean a piece and a carton; adding it again changes nothing.
    _refused(p, PIECE, 409, item_unit_id=p.carton, is_primary=True)
    _refused(p, PIECE, 409, is_primary=True)
    assert [(c["barcode_value"], c["is_primary"]) for c in _codes(p)] == [
        (CARTON, True), (PIECE, True)
    ]
    p.ok(f"/api/items/{p.pan}", {"status": "archived"}, method="PATCH")
    assert _refused(p, PIECE, 409, item_id=other).endswith("(archived)")


def test_duplicate_hides_what_the_caller_may_not_see(coded: Prices) -> None:
    p = coded
    router = p.item("ROUTER", is_serialized=True)
    b2_store = p.ok(
        "/api/locations", {"code": "B2-ST", "name": "B2 store", "branch_id": p.b2}
    )["id"]
    res = p.http.post(
        "/api/inventory/receive",
        json={"item_id": router, "location_id": b2_store, "quantity": "1",
              "serial_numbers": ["SN-B2-7"]},
        headers={"X-Branch-Id": p.b2},
    )
    assert res.status_code == 201, res.text
    keeper = p.user("warehouse_keeper", p.ho)
    hidden = _add(p, "sn-b2-7", by=keeper, status=409)["detail"]
    assert hidden == "Barcode sn-b2-7 is already in use"
    # A scan does not tell either: it reads like any unknown code.
    assert _scan(p, "SN-B2-7", by=keeper) == _scan(p, "SN-B2-8", by=keeper) | {
        "barcode_value": "SN-B2-7"
    }
    named = p.http.post(
        "/api/barcodes",
        json={"barcode_value": "SN-B2-7", "entity_type": "item", "item_id": p.pan},
        headers={"X-Branch-Id": p.b2},
    )
    assert "serial SN-B2-7 of SKU ROUTER" in named.json()["detail"]
    # Without items:read not even the item is named.
    set_role_permissions(p.db, "warehouse_keeper", remove={"items:read"})
    assert _add(p, PIECE, by=keeper, status=409)["detail"] == (
        f"Barcode {PIECE} is already in use"
    )


def test_scan_hides_costs_and_minimum_prices(coded: Prices) -> None:
    p = coded
    p.set("100", "90")
    _formats(p, PRICE)
    rice = p.item(
        "RICE", unit_of_measure="kg", selling_price="99", scale_code=12345, unit_cost="70"
    )
    p.set("99", "88", item_id=rice)
    cashier = p.user("cashier", p.ho)
    for code in (PIECE, CARTON, "2112345125008"):
        scan = _scan(p, code, by=cashier)
        assert scan["status"] == "matched"
        assert scan["item"]["unit_cost"] is None and scan["item"]["total_stock_value"] is None
        dump = json.dumps(scan)
        assert "min_price" not in dump and "88.0000" not in dump and "70.0000" not in dump
    labels = cashier.post("/api/barcodes/labels", json={"items": [{"item_id": p.pan}]}).json()
    assert labels[0]["price"] == "100.0000" and "cost" not in json.dumps(labels)


def test_code_rules(prices: Prices) -> None:
    p = prices
    assert "check digit" in _refused(p, "8901234567891", 422)
    old = _add(p, "8901234567891", kind="legacy")
    assert (old["kind"], old["symbology"]) == ("legacy", "CODE128")
    assert _add(p, PIECE)["kind"] == "manufacturer"
    assert _add(p, "SHELF-7")["kind"] == "internal"
    _refused(p, "\u200b \u200b", 422)
    _refused(p, "x\r\n", 422)
    _refused(p, "ABC", 422, colour="red")
    _refused(p, "ABC", 422, item_unit_id=p.carton, entity_type="serial_unit")
    _refused(p, "ABC", 404, item_id=str(uuid.uuid4()))
    # Codes are stored clean.
    assert _add(p, "]C1Ab-9\r")["barcode_value"] == "Ab-9"
    # A unit of another item, also not in the database itself.
    lid = p.item("LID")
    _refused(p, "ABC", 404, item_id=lid, item_unit_id=p.carton)
    with pytest.raises(IntegrityError, match="fk_barcodes_unit_of_item"):
        p.db.execute(
            text("UPDATE barcodes SET item_unit_id = :u, item_id = :i "
                 "WHERE barcode_value = 'Ab-9'"),
            {"u": p.carton, "i": lid},
        )
    p.db.rollback()
    # SKUs and barcodes do not take each other's text.
    assert _refused(p, "lid", 409) == "lid is the SKU of another item"
    for sku in ("SHELF-7", PIECE):
        res = p.send("POST", "/api/items", {"sku": sku, "name": "New"})
        assert res.status_code == 409 and "barcode of another item" in res.json()["detail"]


# ----------------------------------------------------------------- primary, delete, generate


def test_one_primary_per_unit(coded: Prices) -> None:
    p = coded
    second = _add(p, "PAN-SHELF")
    assert second["is_primary"] is False
    moved = p.ok(f"/api/barcodes/{second['id']}", {"is_primary": True}, method="PATCH")
    assert moved["is_primary"] is True
    primary = {c["barcode_value"] for c in _codes(p) if c["is_primary"]}
    assert primary == {"PAN-SHELF", CARTON}
    third = _add(p, "PAN-NEW", is_primary=True)
    # The manufacturer's code comes next, not the newest one.
    assert p.send("DELETE", f"/api/barcodes/{third['id']}").status_code == 204
    assert {c["barcode_value"] for c in _codes(p) if c["is_primary"]} == {PIECE, CARTON}
    assert _scan(p, "PAN-NEW")["status"] == "unknown"
    audit = _audits(p, "barcode.set_primary")
    assert [(a["barcode_value"], a["previous_primary"], a["sku"]) for a in audit] == [
        ("PAN-SHELF", PIECE, "PAN")
    ]
    created = _audits(p, "barcode.create")
    assert (created[1]["unit"], created[1]["kind"]) == ("carton", "manufacturer")
    assert created[-1]["previous_primary"] == "PAN-SHELF"
    assert _audits(p, "barcode.delete")[0]["new_primary"] == PIECE
    for body in ({"is_primary": False}, {}, {"is_primary": True, "kind": "legacy"}):
        assert p.send("PATCH", f"/api/barcodes/{second['id']}", body).status_code == 422
    missing = f"/api/barcodes/{uuid.uuid4()}"
    assert p.send("PATCH", missing, {"is_primary": True}).status_code == 404


def test_pack_with_a_barcode_keeps_its_size(coded: Prices) -> None:
    p = coded
    url = f"/api/items/{p.pan}/units/{p.carton}"
    res = p.send("PATCH", url, {"factor_to_base": "10"})
    assert res.status_code == 409 and CARTON in res.json()["detail"]
    p.ok(url, {"factor_to_base": "12", "is_sale_default": True}, method="PATCH")
    res = p.send("DELETE", url)
    assert res.status_code == 409 and CARTON in res.json()["detail"]
    code = next(c for c in _codes(p) if c["barcode_value"] == CARTON)
    assert p.send("DELETE", f"/api/barcodes/{code['id']}").status_code == 204
    p.ok(url, {"factor_to_base": "10"}, method="PATCH")
    assert p.send("DELETE", url).status_code == 204


def test_variants_copy_no_codes(prices: Prices) -> None:
    p = prices
    oil = p.item("OIL", unit_of_measure="kg", scale_code=77)
    _add(p, PIECE, item_id=oil)
    made = p.ok(
        f"/api/items/{oil}/variants/generate",
        {"axes": [{"key": "colour", "values": ["Red"]}],
         "variants": [{"attributes": {"colour": "Red"}, "sku": "OIL-R", "name": "Oil red"}]},
    )["created"][0]
    assert made["scale_code"] is None and _codes(p, made["id"]) == []
    res = p.send(
        "POST", f"/api/items/{oil}/variants/generate",
        {"axes": [{"key": "colour", "values": ["Blue"]}],
         "variants": [{"attributes": {"colour": "Blue"}, "sku": PIECE, "name": "Oil blue"}]},
    )
    assert res.status_code == 409 and "barcode of another item" in res.json()["detail"]


def test_generated_codes(prices: Prices) -> None:
    p = prices
    url = f"/api/barcodes/items/{p.pan}/generate"
    first = p.ok(url)
    assert first["barcode_value"] == build_internal(1)
    assert (first["kind"], first["symbology"], first["is_primary"]) == ("internal", "EAN13", True)
    assert p.ok(url)["id"] == first["id"]  # no second label for the same product
    # Taken numbers are skipped, as a barcode and as a SKU.
    lid = p.item("LID")
    _add(p, build_internal(2), item_id=lid)
    p.item(build_internal(3))
    carton = p.ok(url, {"item_unit_id": p.carton})
    assert carton["barcode_value"] == build_internal(4) and carton["unit_code"] == "carton"
    newer = p.ok(url, {"force_new": True})
    assert newer["barcode_value"] == build_internal(5) and newer["is_primary"] is True
    assert _scan(p, first["barcode_value"])["status"] == "matched"
    # No scale format can use prefix 29.
    _formats(p, WEIGHT | {"prefix": "29"}, status=422)
    _formats(p, *(WEIGHT | {"prefix": str(n)} for n in range(20, 29)), WEIGHT | {"prefix": "02"})
    assert p.ok(url, {"force_new": True})["barcode_value"] == build_internal(6)
    # A manufacturer's code is not replaced by accident.
    pot = p.item("POT")
    _add(p, PIECE, item_id=pot)
    assert p.ok(f"/api/barcodes/items/{pot}/generate")["barcode_value"] == PIECE
    assert _audits(p, "barcode.create")[0]["auto_generated"] is True
    p.db.rollback()
    assert p.db.get(SerialSequence, INTERNAL_COUNTER).last_number == 6
    assert p.send("POST", url, {"item_unit_id": str(uuid.uuid4())}).status_code == 404


def test_deleting_an_item_removes_and_logs_its_codes(prices: Prices) -> None:
    p = prices
    mug = p.item("MUG")
    unit = p.ok(f"/api/items/{mug}/units", {"unit_code": "box", "factor_to_base": "6"})["id"]
    _add(p, "MUG-BOX", item_id=mug, item_unit_id=unit)
    pot = p.item("POT")
    box = p.ok(f"/api/items/{pot}/units", {"unit_code": "box", "factor_to_base": "6"})["id"]
    _add(p, "POT-BOX", item_id=pot, item_unit_id=box)
    assert p.send("DELETE", f"/api/items/{mug}").status_code == 204
    assert p.send("DELETE", f"/api/items/{pot}?force=true").status_code == 204
    for action, value in (("item.delete", "MUG-BOX"), ("item.force_delete", "POT-BOX")):
        assert _audits(p, action)[0]["barcodes"] == [
            {"barcode_value": value, "kind": "internal", "unit": "box"}
        ]
    p.db.rollback()
    assert p.db.scalar(select(func.count()).select_from(Barcode)) == 0


def test_item_search_finds_the_exact_barcode(coded: Prices) -> None:
    p = coded
    p.item("LID")

    def found(search: str) -> list[str]:
        rows = p.http.get("/api/items", params={"search": search}).json()["items"]
        return [row["sku"] for row in rows]

    assert found(CARTON) == found("]E0" + PIECE) == ["PAN"]
    assert found("890123") == []


def test_serials_and_barcodes_share_one_space(prices: Prices) -> None:
    p = prices
    phone = p.item("PHONE", is_serialized=True)
    _add(p, "012345678905")
    body = {"item_id": phone, "quantity": "1"}
    res = p.send("POST", "/api/inventory/receive", body | {"serial_numbers": ["0012345678905"]})
    assert res.status_code == 409
    both = {"quantity": "2", "serial_numbers": ["885909950805", "0885909950805"]}
    res = p.send("POST", "/api/inventory/receive", body | both)
    assert res.status_code == 422 and "Duplicate serial" in res.json()["detail"]
    p.ok("/api/inventory/receive", body | {"serial_numbers": ["SN-1"]})
    assert "serial SN-1 of SKU PHONE" in _refused(p, "sn-1", 409)
    scan = _scan(p, "sn-1")
    assert (scan["entity_type"], scan["quantity"]) == ("serial_unit", "1")


def test_permissions(coded: Prices) -> None:
    p = coded
    code = _codes(p)[0]["id"]
    viewer = p.user("viewer", p.ho)
    assert viewer.get("/api/barcodes").status_code == 200
    generate = f"/api/barcodes/items/{p.pan}/generate"
    writes: tuple[tuple[str, str, Any], ...] = (
        ("POST", "/api/barcodes", {"barcode_value": "V-1", "entity_type": "item",
                                   "item_id": p.pan}),
        ("PATCH", f"/api/barcodes/{code}", {"is_primary": True}),
        ("DELETE", f"/api/barcodes/{code}", None),
        ("POST", generate, None),
        ("PATCH", "/api/settings", {"scale_barcode_formats": []}),
    )
    for method, url, body in (*writes, ("POST", "/api/barcodes/resolve", {"code": PIECE})):
        assert viewer.request(method, url, json=body).status_code == 403, url
    # Owner decision: cashiers do not change product barcodes. They scan, print and receive.
    cashier = p.user("cashier", p.ho)
    for method, url, body in writes:
        assert cashier.request(method, url, json=body).status_code == 403, url
    assert _scan(p, PIECE, by=cashier)["status"] == "matched"
    assert cashier.get("/api/barcodes", params={"item_id": p.pan}).status_code == 200
    labels = {"items": [{"item_id": p.pan}]}
    assert cashier.post("/api/barcodes/labels", json=labels).json()[0]["barcode_value"] == PIECE
    phone = p.item("PHONE", is_serialized=True)
    received = cashier.post(
        "/api/inventory/receive",
        json={"item_id": phone, "quantity": "1", "serial_numbers": ["SN-77"]},
    )
    assert received.status_code == 201, received.text
    assert _scan(p, "SN-77", by=cashier)["entity_type"] == "serial_unit"
    keeper = p.user("warehouse_keeper", p.ho)
    assert keeper.post(generate).status_code == 201
    set_role_permissions(p.db, "cashier", remove={"items:read"})
    assert cashier.post("/api/barcodes/labels", json=labels).status_code == 403


def test_migration_revokes_cashier_barcodes(prices: Prices) -> None:
    db = prices.db
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    spec = importlib.util.spec_from_file_location(
        "cashier_barcodes", path / "c3e8a1f5d702_phase35_cashier_barcodes.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run(step: str) -> bool:
        """Runs a step; whether the cashier has the permission afterwards."""
        with Operations.context(MigrationContext.configure(db.connection())):
            getattr(module, step)()
        db.commit()
        db.expire_all()
        return "barcodes:write" in get_role_by_code(db, "cashier").permission_codes

    def audits() -> list[tuple[str, uuid.UUID | None]]:
        rows = db.scalars(select(AuditLog).order_by(AuditLog.created_at))
        ours = [a for a in rows if a.details.get("migration") == "phase35_cashier_barcodes"]
        return [(a.action, a.actor_id) for a in ours]

    revoked, granted = ("role.system_revoke", None), ("role.system_grant", None)
    # Nothing to revoke: the downgrade gives nothing back.
    assert run("upgrade") is False and audits() == []
    assert run("downgrade") is False and audits() == []

    set_role_permissions(db, "cashier", add={"barcodes:write"})
    assert run("upgrade") is False and audits() == [revoked]
    assert "barcodes:scan" in get_role_by_code(db, "cashier").permission_codes
    for other in ("branch_manager", "warehouse_keeper"):
        assert "barcodes:write" in get_role_by_code(db, other).permission_codes
    assert run("downgrade") is True and audits() == [revoked, granted]
    assert run("downgrade") is True and len(audits()) == 2

    # Granted again by an admin in between: kept, without a second row.
    assert run("upgrade") is False
    set_role_permissions(db, "cashier", add={"barcodes:write"})
    assert run("downgrade") is True and len(audits()) == 3


# ------------------------------------------------------------------------- scale labels


@pytest.fixture()
def scale(prices: Prices) -> Prices:
    p = prices
    _formats(p, WEIGHT, PRICE)
    p.rice = p.item("RICE", unit_of_measure="kg", scale_code=12345)  # type: ignore[attr-defined]
    p.ok("/api/inventory/receive",
         {"item_id": p.rice, "quantity": "50", "unit_cost": "70"})  # type: ignore[attr-defined]
    return p


def test_weight_label(scale: Prices) -> None:
    p = scale
    scan = _scan(p, "2012345012509")
    assert (scan["status"], scan["source"]) == ("matched", "scale")
    assert Decimal(scan["quantity"]) == Decimal("1.25") and scan["unit"]["unit_code"] == "kg"
    assert scan["unit_price"] is None and scan["label_total"] is None
    wrong = _scan(p, "2012345012508")
    assert (wrong["status"], wrong["message"]) == ("invalid", "Check digit is wrong, scan again")
    assert wrong["item"] is None and wrong["unit"] is None
    _formats(p, WEIGHT | {"verify_check_digit": False})
    assert Decimal(_scan(p, "2012345012508")["quantity"]) == Decimal("1.25")
    zero = _scan(p, _label("20", 12345, 0))
    assert zero["status"] == "invalid" and "12345" in zero["message"]
    missing = _scan(p, _label("20", 321, 500))
    assert missing["status"] == "invalid" and "Scale code 321" in missing["message"]
    # Grams, and a product that is not weighed any more.
    tea = p.item("TEA", unit_of_measure="gm", scale_code=7)
    assert Decimal(_scan(p, _label("20", 7, 450))["quantity"]) == 450
    p.db.execute(text("UPDATE inventory_items SET whole_units_only = true WHERE id = :i"),
                 {"i": tea})
    p.db.commit()
    assert "not sold by weight" in _scan(p, _label("20", 7, 450))["message"]
    # Off: nothing is read as a scale label.
    _formats(p)
    assert _scan(p, "2012345012509")["status"] == "unknown"


def test_price_label(scale: Prices) -> None:
    p, rice = scale, scale.rice  # type: ignore[attr-defined]
    code = "2112345125008"
    no_price = _scan(p, code)
    assert no_price["status"] == "invalid" and "set a price per kg" in no_price["message"]
    p.set("99", "99", item_id=rice)
    scan = _scan(p, code)
    assert (Decimal(scan["quantity"]), Decimal(scan["unit_price"])) == (
        Decimal("1.2626"), Decimal("99.0020")
    )
    assert Decimal(scan["label_total"]) == 125
    # Exactly the list price as minimum: rounding does not refuse it, and 125.00 in cash pays it.
    sale = p.ok(
        "/api/sales/quick-sale",
        {"lines": [{"item_id": rice, "entry": _entry(scan)}], "amount_tendered": "125.00"},
    )
    assert Decimal(sale["invoice"]["total"]) == Decimal("124.9999")
    # The price of the active branch; head office in "All branches".
    p.set("125", item_id=rice, branch_id=p.b2)
    assert Decimal(_scan(p, code, branch=p.b2)["quantity"]) == 1
    assert Decimal(_scan(p, code, branch="all")["quantity"]) == Decimal("1.2626")


def test_a_typed_scale_price_gets_no_trust(scale: Prices) -> None:
    """The label only fills the line: a lower price from a client is refused like any other."""
    p, rice = scale, scale.rice  # type: ignore[attr-defined]
    p.set("99", "95", item_id=rice)
    entry = _entry(_scan(p, "2112345125008"), price="50")
    res = p.send("POST", "/api/sales/quick-sale", {"lines": [{"item_id": rice, "entry": entry}]})
    assert res.status_code == 422 and res.json()["code"] == "below_min_price"
    wrong_factor = _entry(_scan(p, "2012345012509")) | {"unit_factor": "2"}
    line = {"item_id": rice, "entry": wrong_factor}
    assert p.send("POST", "/api/sales/quick-sale", {"lines": [line]}).status_code == 409


def test_exact_codes_win_over_scale_labels(prices: Prices) -> None:
    p = prices
    p.item("RICE", unit_of_measure="kg", scale_code=12345)
    code = "2012345012509"
    p.item(code)  # an old SKU that looks like a label
    _formats(p, WEIGHT)
    assert _scan(p, code)["item"]["sku"] == code
    # New codes stay out of the range, also without a valid check digit.
    assert "weighing scale" in _refused(p, "2012345009998", 422, kind="legacy")


def test_scale_prefix_in_use_is_refused(prices: Prices) -> None:
    p = prices
    _add(p, "2012345012509")
    detail = _formats(p, WEIGHT, status=409)["detail"]
    assert "2012345012509 (PAN)" in detail
    _formats(p, PRICE)
    changed = _audits(p, "settings.update")[-1]["scale_barcode_formats"]
    assert changed["from"] == [] and changed["to"][0]["prefix"] == "21"
    assert p.http.get("/api/settings").json()["scale_barcode_formats"] == [
        PRICE | {"verify_check_digit": True}
    ]


def test_scale_codes_of_items(prices: Prices) -> None:
    p = prices
    rice = p.item("RICE", unit_of_measure="kg", scale_code=123)
    kg = {"name": "X", "unit_of_measure": "kg"}
    for body, status in (
        ({"sku": "A", **kg, "scale_code": 123}, 409),
        ({"sku": "A", "name": "X", "scale_code": 5}, 422),
        ({"sku": "A", **kg, "scale_code": 5, "whole_units_only": True}, 422),
        ({"sku": "A", **kg, "scale_code": 0}, 422),
        ({"sku": "A", **kg, "scale_code": 1000000}, 422),
    ):
        res = p.send("POST", "/api/items", body)
        assert res.status_code == status, res.text
        if status == 409:
            assert res.json()["detail"] == "Scale code 123 already belongs to SKU RICE"
    salt = p.item("SALT", unit_of_measure="kg")
    taken = p.send("PATCH", f"/api/items/{salt}", {"scale_code": 123})
    assert taken.status_code == 409 and "SKU RICE" in taken.json()["detail"]
    # An item with a scale code stays a weighed one.
    whole = p.send("PATCH", f"/api/items/{rice}", {"whole_units_only": True})
    assert whole.status_code == 422
    p.ok(f"/api/items/{rice}", {"name": "Rice"}, method="PATCH")
    cleared = p.ok(f"/api/items/{rice}", {"scale_code": None}, method="PATCH")
    assert cleared["scale_code"] is None
    last = _audits(p, "item.update")[-1]
    assert (last["before"]["scale_code"], last["after"]["scale_code"]) == ("123", None)
    p.ok(f"/api/items/{salt}", {"scale_code": 123}, method="PATCH")


# ------------------------------------------------------------------------------ labels


def test_label_data(coded: Prices) -> None:
    p = coded
    p.set("110", branch_id=p.b2)
    p.set("80", tier_id=WHOLESALE)
    plain = p.item("PLAIN", name_bn="কড়াই")
    targets = [
        {"item_id": p.pan}, {"item_id": p.pan, "item_unit_id": p.carton}, {"item_id": plain}
    ]
    rows = p.ok("/api/barcodes/labels", {"items": targets})
    assert [(r["barcode_value"], r["symbology"], r["price"]) for r in rows] == [
        (PIECE, "EAN13", "100.0000"), (CARTON, "ITF14", "1200.0000"), (None, None, None)
    ]
    assert (rows[1]["unit_code"], rows[1]["unit_factor"], rows[1]["base_unit"]) == (
        "carton", "12.000000", "pcs"
    )
    assert rows[2]["name_bn"] == "কড়াই"
    in_b2 = p.http.post(
        "/api/barcodes/labels", json={"items": targets[:1]}, headers={"X-Branch-Id": p.b2}
    )
    assert in_b2.json()[0]["price"] == "110.0000"
    for bad, status in (
        ([], 422), (targets[:1] * 201, 422), ([{"item_id": str(uuid.uuid4())}], 404),
        ([{"item_id": plain, "item_unit_id": p.carton}], 404), ([{"item_id": plain, "x": 1}], 422),
    ):
        assert p.send("POST", "/api/barcodes/labels", {"items": bad}).status_code == status
    log = {"barcode_value": PIECE, "label_size": "38x25mm", "copies": 500}
    assert p.send("POST", "/api/barcodes/reprint-log", log).status_code == 204
    assert p.send("POST", "/api/barcodes/reprint-log", log | {"copies": 501}).status_code == 422


# --------------------------------------------------------------------------- migration

BEFORE = "a8c2e6f4b917"


def _old_code(db: Session, value: str, item: str, minute: int, active: bool = True) -> None:
    db.execute(
        text(
            "INSERT INTO barcodes (id, barcode_value, symbology, entity_type, item_id, is_active, "
            "created_at) VALUES (gen_random_uuid(), :v, 'CODE128', 'item', :i, :a, "
            "timestamptz '2026-01-01' + :m * interval '1 minute')"
        ),
        {"v": value, "i": item, "a": active, "m": minute},
    )


def test_migration_of_old_barcodes(prices: Prices) -> None:
    p, db = prices, prices.db
    lid = p.item("LID")
    phone = p.item("PHONE", is_serialized=True)
    p.ok("/api/inventory/receive",
         {"item_id": phone, "quantity": "1", "serial_numbers": ["SN-1"]})
    db.close()
    try:
        _alembic("downgrade", BEFORE)
        _old_code(db, "012345678905", p.pan, 1)
        _old_code(db, "0012345678905", p.pan, 2)
        _old_code(db, "QST-ITM-PAN", p.pan, 3)
        _old_code(db, "Old-Number", p.pan, 4)
        _old_code(db, "old-lid", lid, 5)
        _old_code(db, "2012345012509", lid, 6)
        _old_code(db, "gone", lid, 7, active=False)
        # The same number on another product stops the upgrade; nothing is changed.
        _old_code(db, "OLD-number", lid, 8)
        db.commit()
        with pytest.raises(RuntimeError, match=r"Old-Number \(SKU PAN\) / OLD-number \(SKU LID\)"):
            _alembic("upgrade", "head")
        db.rollback()
        assert db.scalar(text("SELECT version_num FROM alembic_version")) == BEFORE
        db.execute(text("DELETE FROM barcodes WHERE barcode_value = 'OLD-number'"))
        db.commit()
    finally:
        db.close()
        db.execute(text("DELETE FROM barcodes WHERE barcode_value = 'OLD-number'"))
        db.commit()
        _alembic("upgrade", "head")
    rows = {
        r.barcode_value: (r.scan_key, r.barcode_kind, r.is_primary, r.is_active)
        for r in db.scalars(select(Barcode)).all()
    }
    assert rows == {
        "012345678905": ("0012345678905", "manufacturer", True, True),
        "0012345678905": ("0012345678905", "manufacturer", False, False),
        "QST-ITM-PAN": ("qst-itm-pan", "internal", False, True),
        "Old-Number": ("old-number", "legacy", False, True),
        "old-lid": ("old-lid", "legacy", False, True),
        "2012345012509": ("2012345012509", "legacy", True, True),
        "gone": ("gone", "legacy", False, False),
        "SN-1": ("sn-1", None, False, True),
    }
    db.rollback()
    for form in ("012345678905", "0012345678905"):
        assert _scan(p, form)["item"]["sku"] == "PAN"
    audit = db.scalars(
        select(AuditLog.details).where(AuditLog.action == "barcode.system_deactivate")
    ).one()
    assert audit["barcodes"] == ["0012345678905 (SKU PAN)"]
    db.rollback()
    assert len(_codes(p)) == 3 and len(_codes(p, include_inactive=True)) == 4
    # Deleting the code also removes its other form, so it can be used again.
    upc = next(c for c in _codes(p) if c["barcode_value"] == "012345678905")
    assert p.send("DELETE", f"/api/barcodes/{upc['id']}").status_code == 204
    assert _add(p, "0012345678905", item_id=lid)["is_primary"] is False


def test_downgrade_refuses_to_lose_pack_codes(coded: Prices) -> None:
    p, db = coded, coded.db
    p.item("RICE", unit_of_measure="kg", scale_code=1)
    _formats(p, WEIGHT)
    db.close()
    with pytest.raises(
        RuntimeError, match="1 pack barcodes, 1 items with a scale code, 1 scale formats"
    ):
        _alembic("downgrade", BEFORE)
    try:
        _alembic("downgrade", BEFORE, drop_barcodes="yes")
        assert db.scalars(text("SELECT barcode_value FROM barcodes")).all() == [PIECE]
    finally:
        db.close()
        _alembic("upgrade", "head")
    assert _scan(p, PIECE)["unit"]["unit_code"] == "pcs"
    assert _codes(p)[0]["is_primary"] is True
    assert db.scalar(select(InventoryItem.scale_code).where(InventoryItem.sku == "RICE")) is None
