"""Barcode review fixes (phase 35): received serials, QR texts, rounding of cash, permissions."""

import time
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text

from app.domain.barcodes import MAX_SCAN_LENGTH
from app.domain.permissions import PERMISSION_CATALOG
from app.models.auth import Role
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem
from app.models.manufacturing import SerialUnit
from app.services.barcode_service import (
    MAX_QR_CANDIDATES,
    build_item_qr_payload,
    extract_qr_lookup_candidates,
)
from app.services.unit_service import lock_item
from tests.conftest import set_role_permissions
from tests.test_document_posting_characterization import shop
from tests.test_phase2_barcodes import (
    CARTON,
    PIECE,
    WEIGHT,
    _add,
    _audits,
    _codes,
    _formats,
    _label,
    _refused,
    _scan,
    coded,
)
from tests.test_prices import Prices, _alembic, prices

__all__ = ["coded", "prices", "shop"]  # fixtures

FREE_EAN = "4006381333931"  # valid, registered on nothing


def _post(client: Any, url: str, body: Any, status: int) -> str:
    res = client.post(url, json=body)
    assert res.status_code == status, f"{url}: {res.status_code} {res.text}"
    return str(res.json().get("detail", ""))


# --------------------------------------------------------------------- received serials


def _phone_order(p: Prices) -> tuple[str, dict[str, str]]:
    """A cheap serialized item, and per receiving path the request with one typed serial."""
    phone = p.item("PHONE", is_serialized=True)
    order = p.order({"item_id": phone, "quantity_ordered": "5", "unit_cost": "1"})
    return phone, {"po": order["id"], "line": order["items"][0]["id"]}


def _paths(phone: str, ids: dict[str, str], serial: str) -> list[tuple[str, Any]]:
    return [
        ("/api/inventory/receive",
         {"item_id": phone, "quantity": "1", "serial_numbers": [serial]}),
        (f"/api/purchase-orders/{ids['po']}/receive",
         {"lines": [{"po_item_id": ids["line"], "quantity_received": "1",
                     "serial_numbers": [serial]}]}),
        ("/api/setup/import/opening-stock",
         {"csv_content": "sku,warehouse_code,quantity,unit_cost,serial_numbers\n"
                         f"PHONE,MAIN,1,1,{serial}\n"}),
        ("/api/inventory/adjustments",
         {"reason_category": "cycle_count", "reason_notes": "Found one",
          "lines": [{"item_id": phone, "counted_qty": "1", "direction": "increase",
                     "serial_numbers": [serial]}]}),
    ]


def test_a_serial_cannot_take_a_product_code(prices: Prices) -> None:
    p = prices
    _formats(p, WEIGHT)
    p.item("KW-PAN-24", selling_price="5000")
    phone, ids = _phone_order(p)
    for serial, message in (
        ("kw-pan-24", "is the SKU of an item"),
        ("KW-PAN-24\u200b", "is the SKU of an item"),
        (_label("20", 77, 450), "weighing scale"),
        ("2000077004501", "weighing scale"),  # also with a wrong check digit
    ):
        for url, body in _paths(phone, ids, serial):
            assert message in _post(p.http, url, body, 409 if "SKU" in message else 422), url
    assert p.db.scalar(select(SerialUnit.id)) is None
    assert _scan(p, "KW-PAN-24")["item"]["sku"] == "KW-PAN-24"


def test_product_number_as_serial_needs_barcodes_write(prices: Prices) -> None:
    p = prices
    phone, ids = _phone_order(p)
    cashier = p.user("cashier", p.ho)
    set_role_permissions(p.db, "branch_manager", add={"stock:adjust", "opening:import"},
                         remove={"barcodes:write"})
    manager = p.user("branch_manager", p.ho)
    paths = _paths(phone, ids, FREE_EAN)
    for client, some in ((cashier, paths[:2]), (manager, paths)):
        for url, body in some:
            assert "product barcode number" in _post(client, url, body, 403), url
    # Ordinary serials, also long numbers with a wrong check digit, are not affected.
    ok = {"item_id": phone, "quantity": "2", "serial_numbers": ["SN-1", "35209900176148"]}
    assert _post(cashier, "/api/inventory/receive", ok, 201) == ""
    # With the permission a real serial may look like a product number.
    keeper = p.user("warehouse_keeper", p.ho)
    assert _post(keeper, *paths[0], 201) == ""
    assert _scan(p, FREE_EAN)["serial"]["serial_number"] == FREE_EAN


def test_exact_sku_wins_over_an_old_serial(prices: Prices) -> None:
    p = prices
    phone = p.item("PHONE", is_serialized=True)
    p.ok("/api/inventory/receive",
         {"item_id": phone, "quantity": "3", "serial_numbers": ["OLD-1", "OLD-2", "OLD-3"]})
    # Older versions let these in: with and without the barcode row, and the item's own SKU.
    for old, new in (("OLD-1", "PAN"), ("OLD-3", "PHONE")):
        p.db.execute(text("UPDATE barcodes SET barcode_value = :n, scan_key = :k "
                          "WHERE barcode_value = :o"), {"n": new, "k": new.lower(), "o": old})
        p.db.execute(text("UPDATE serial_units SET serial_number = :n WHERE serial_number = :o"),
                     {"n": new, "o": old})
    p.db.commit()
    assert _scan(p, "pan")["item"]["id"] == p.pan
    assert _scan(p, "pan")["entity_type"] == "item"
    p.db.execute(text("DELETE FROM barcodes"))
    p.db.commit()
    assert _scan(p, "PAN")["entity_type"] == "item"
    for code in ("OLD-2", "PHONE"):
        assert _scan(p, code)["entity_type"] == "serial_unit", code


def test_new_sku_cannot_be_a_serial(prices: Prices) -> None:
    p = prices
    phone = p.item("PHONE", is_serialized=True)
    p.ok("/api/inventory/receive",
         {"item_id": phone, "quantity": "2", "serial_numbers": ["SN-1", "SN-2"]})
    p.db.execute(text("DELETE FROM barcodes WHERE barcode_value = 'SN-2'"))
    p.db.commit()
    for sku in ("sn-1", "sn-2"):
        detail = _post(p.http, "/api/items", {"sku": sku, "name": "New"}, 409)
        assert "serial number" in detail


def test_serial_barcode_cannot_take_a_product_code(prices: Prices) -> None:
    p = prices
    _formats(p, WEIGHT)
    phone = p.item("PHONE", is_serialized=True)
    p.ok("/api/inventory/receive",
         {"item_id": phone, "quantity": "1", "serial_numbers": ["SN-1"]})
    serial = str(p.db.scalar(select(SerialUnit.id)))
    extra = {"entity_type": "serial_unit", "item_id": None, "serial_unit_id": serial}
    assert "SKU of another item" in _refused(p, "pan", 409, **extra)
    assert "weighing scale" in _refused(p, _label("20", 77, 450), 422, **extra)
    _add(p, "35209900176148", **extra)


# ------------------------------------------------------------------------------ QR texts


@pytest.mark.parametrize(
    "code",
    [
        "a" + " " * 4094 + "b",
        "a" + " " * (MAX_SCAN_LENGTH - 2) + "b",
        "{" + "a " * (MAX_SCAN_LENGTH // 2 - 1) + "}",
        "a \t" * (MAX_SCAN_LENGTH // 3),
        "\n".join(["a" + " " * 30] * 32),
        "a:" * (MAX_SCAN_LENGTH // 2),
        "QST-ITM-" + "-" * 1000,
    ],
)
def test_qr_text_is_read_fast(code: str) -> None:
    start = time.perf_counter()
    assert len(extract_qr_lookup_candidates(code)) <= MAX_QR_CANDIDATES
    assert time.perf_counter() - start < 0.1


def test_scan_length_is_limited(coded: Prices) -> None:
    p = coded
    for url in ("/api/barcodes/resolve", "/api/shipments/scan"):
        for code, status in (("x" * MAX_SCAN_LENGTH, 200), ("x" * (MAX_SCAN_LENGTH + 1), 422)):
            assert p.http.get(f"{url}/{code}").status_code == status, url
            assert p.send("POST", url, {"code": code}).status_code == status, url


def test_long_item_qr_payload_fits(coded: Prices) -> None:
    p = coded
    item = lock_item(p.db, uuid.UUID(p.pan))
    item.name = "Long name " * 25
    item.attributes = {f"field {i}": "value " * 100 for i in range(6)}
    item.description = "text " * 50
    payload = build_item_qr_payload(item, PIECE)
    assert len(payload) <= MAX_SCAN_LENGTH and payload.startswith(f"barcode={PIECE};sku=PAN;")
    assert not payload.endswith(";")
    p.db.rollback()
    assert _scan(p, payload)["barcode_value"] == PIECE


def test_few_candidates_without_control_characters() -> None:
    many = ";".join(f"{key}=V{n}" for n in range(20) for key in ("barcode", "serial"))
    assert len(extract_qr_lookup_candidates(many)) == MAX_QR_CANDIDATES
    assert extract_qr_lookup_candidates('{"barcode":"AB\\u0000\\n12\\ud800"}') == ["AB12"]


def test_broken_json_is_an_unknown_code(coded: Prices) -> None:
    p = coded
    for code in (
        '{"barcode":"AB\\u000012"}',
        '{"barcode":"\\ud800"}',
        '{"a":' * 170 + "1" + "}" * 170,
        "{" + "[" * 1000 + "}",
        '{"sku":' + "9" * 1000 + "}",
    ):
        assert _scan(p, code)["status"] == "unknown", code[:30]
        assert p.ok("/api/shipments/scan", {"code": code})["scan_kind"] == "unknown"
    assert extract_qr_lookup_candidates('{"sku":' + "9" * 5000 + "}") is not None
    assert extract_qr_lookup_candidates('{"a":' * 100_000 + "}") is not None


def test_a_deleted_carton_code_is_not_a_piece(coded: Prices) -> None:
    p = coded
    carton = next(c for c in _codes(p) if c["barcode_value"] == CARTON)
    payload = carton["qr_payload"]
    assert _scan(p, payload)["unit"]["unit_code"] == "carton"
    assert p.send("DELETE", f"/api/barcodes/{carton['id']}").status_code == 204
    for code in (payload, f'{{"barcode":"{CARTON}","sku":"PAN"}}',
                 f"{{barcode:{CARTON},sku:PAN,ünit:pcs}}"):
        assert _scan(p, code)["status"] == "unknown", code
        assert p.ok("/api/shipments/scan", {"code": code})["scan_kind"] == "unknown", code
    # A text without a barcode still means the item, and so does the SKU as the barcode.
    assert _scan(p, "sku=PAN;name=Pan")["item"]["id"] == p.pan
    assert _scan(p, "barcode=PAN;sku=PAN")["item"]["id"] == p.pan


# ------------------------------------------------------------------------------ quick sale


def test_quick_sale_takes_the_cash_it_shows(prices: Prices) -> None:
    p = prices
    rice = p.item("RICE", unit_of_measure="kg", selling_price="91")
    order = p.order({"item_id": rice, "quantity_ordered": "50", "unit_cost": "70"})
    p.receive(order, {"quantity_received": "50"})

    def sell(quantity: str, cash: str | None) -> Any:
        body = {"lines": [{"item_id": rice, "quantity": quantity}], "amount_tendered": cash}
        return p.send("POST", "/api/sales/quick-sale", body)

    # 0.451 x 91 = 41.0410; 0.4505 x 91 = 40.9955 is shown as 41.00.
    for quantity, total, cash, change in (
        ("0.451", "41.0410", "41.04", "0"),
        ("0.451", "41.0410", "50", "8.96"),
        ("0.4505", "40.9955", "41", "0"),
        ("0.451", "41.0410", None, "0"),
    ):
        res = sell(quantity, cash)
        assert res.status_code == 201, res.text
        sale = res.json()
        assert Decimal(sale["change_due"]) == Decimal(change)
        assert Decimal(sale["invoice"]["total"]) == Decimal(total)
        assert Decimal(sale["payment"]["total_amount"]) == Decimal(total)
        assert Decimal(sale["invoice"]["balance_due"]) == 0
        assert p.journal(sale["payment"]["journal_entry_id"])[0][1] == total
    for quantity, cash in (("0.451", "41.03"), ("0.4505", "40.99")):
        res = sell(quantity, cash)
        assert res.status_code == 422 and "less than the sale total 41.0" in res.json()["detail"]
    assert p.balance("ar") == 0
    p.reconcile()


def test_labels_say_what_is_sold_by_weight(prices: Prices) -> None:
    p = prices
    rice = p.item("RICE", unit_of_measure="kg", selling_price="91")
    rows = p.ok("/api/barcodes/labels", {"items": [{"item_id": p.pan}, {"item_id": rice}]})
    assert [(r["base_unit"], r["whole_units_only"]) for r in rows] == [
        ("pcs", True), ("kg", False)
    ]


# -------------------------------------------------------------------- what a scan may show


def _shipment(p: Prices) -> str:
    customer = p.ok("/api/recipients", {
        "recipient_type": "customer", "name": "Rahim",
        "initial_address": {"label": "Home", "address_line": "1 Road", "city": "Dhaka",
                            "country": "BD"},
    })
    return str(p.ok("/api/shipments", {
        "recipient_id": customer["id"], "address_id": customer["addresses"][0]["id"],
        "items": [{"item_id": p.pan, "quantity": "1"}],
    })["shipment_code"])


def test_scan_shows_only_what_the_role_may_read(coded: Prices) -> None:
    p = coded
    p.ok(f"/api/items/{p.pan}", {"supplier": "Secret Ltd"}, method="PATCH")
    phone = p.item("PHONE", is_serialized=True, supplier="Secret Ltd")
    p.ok("/api/inventory/receive",
         {"item_id": phone, "quantity": "1", "serial_numbers": ["SN-1"]})
    code = _shipment(p)
    cashier = p.user("cashier", p.ho)
    assert _scan(p, code, by=cashier)["entity_type"] == "shipment"
    assert _scan(p, PIECE, by=cashier)["item"]["supplier"] == "Secret Ltd"

    set_role_permissions(p.db, "cashier", remove={"shipments:read", "items:read"})
    hidden = _scan(p, code, by=cashier)
    assert hidden == _scan(p, "QST-NONE", by=cashier) | {"barcode_value": code}
    shipping = cashier.post("/api/shipments/scan", json={"code": code}).json()
    assert (shipping["scan_kind"], shipping["shipment"]) == ("unknown", None)
    for scanned, sku in ((CARTON, "PAN"), ("SN-1", "PHONE")):
        scan = _scan(p, scanned, by=cashier)
        assert scan["status"] == "matched" and scan["unit"] and scan["quantity"] == "1"
        assert scan["item"]["sku"] == sku
        assert "Secret" not in str(scan)
        assert not [key for key in scan["item"] if key.startswith("total") or key == "supplier"]
        assert "stock_status" not in scan["item"]
    assert _scan(p, "SN-1", by=cashier)["serial"]["shipment_history"] == []


def test_deleting_a_shipment_code_is_head_office_work(coded: Prices) -> None:
    p = coded
    code = _shipment(p)
    bc = str(p.db.scalar(select(Barcode.id).where(Barcode.barcode_value == code)))
    p.db.rollback()
    branch = p.user("branch_manager", p.b2)
    assert branch.delete(f"/api/barcodes/{bc}").status_code == 404
    assert p.send("DELETE", f"/api/barcodes/{bc}").status_code == 204
    phone = p.item("PHONE", is_serialized=True)
    p.ok("/api/inventory/receive",
         {"item_id": phone, "quantity": "1", "serial_numbers": ["SN-1"]})
    serial = str(p.db.scalar(select(Barcode.id).where(Barcode.barcode_value == "SN-1")))
    p.db.rollback()
    assert p.send("DELETE", f"/api/barcodes/{serial}").status_code == 204
    assert _audits(p, "barcode.delete") == [
        {"barcode_value": code, "target_type": "shipment", "shipment_code": code},
        {"barcode_value": "SN-1", "target_type": "serial_unit", "serial_number": "SN-1",
         "sku": "PHONE"},
    ]


# ------------------------------------------------------------------------------ small rules


def test_barcode_permission_is_sensitive() -> None:
    found = PERMISSION_CATALOG["barcodes:write"]
    assert found.sensitive and found.label_en == "Add, change and delete barcodes"


def test_new_codes_have_no_invisible_characters(prices: Prices) -> None:
    p = prices
    for value in ("AB\u202e12", "AB\u00ad12", "AB\u206612"):
        assert "invisible" in _refused(p, value, 422)
    # What scanners add is removed as before.
    assert _add(p, "\ufeffAB-12\u200b\r")["barcode_value"] == "AB-12"


def test_base_unit_stays_while_there_is_a_barcode(prices: Prices) -> None:
    p = prices
    lid = p.item("LID")
    code = _add(p, "LID-1", item_id=lid)
    res = p.send("PATCH", f"/api/items/{lid}", {"unit_of_measure": "set"})
    assert res.status_code == 409 and "the item has a barcode" in res.json()["detail"]
    p.send("DELETE", f"/api/barcodes/{code['id']}")
    p.ok(f"/api/items/{lid}", {"unit_of_measure": "set"}, method="PATCH")


def test_migrations_list_what_an_admin_should_know(
    coded: Prices, capsys: pytest.CaptureFixture[str]
) -> None:
    db = coded.db
    for code, held in (("shelf_team", ["barcodes:write"]), ("scan_team", ["barcodes:scan"])):
        role = Role(code=code, name=code, data_scope="assigned")
        db.add(role)
        db.commit()
        set_role_permissions(db, code, add=set(held))

    def run(step: str, revision: str, **x: str) -> str:
        capsys.readouterr()
        _alembic(step, revision, **x)
        return str(capsys.readouterr().err)

    db.close()
    try:
        out = run("downgrade", "a8c2e6f4b917", drop_barcodes="yes")
        assert CARTON in out and "PAN" in out and "carton" in out and PIECE not in out
    finally:
        db.close()
        out = run("upgrade", "head")
    assert "shelf_team" in out and "scan_team" not in out
    held = "SELECT count(*) FROM role_permissions WHERE permission = 'barcodes:write'"
    assert db.scalar(text(held)) >= 2
    assert db.scalar(select(InventoryItem.id).where(InventoryItem.sku == "PAN")) is not None
