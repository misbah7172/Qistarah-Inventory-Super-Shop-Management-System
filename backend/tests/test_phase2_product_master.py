"""Phase 2a: goods, brands, item status, two-level categories, photos and variants."""

import csv
import importlib.util
import io
import json
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.exceptions import AppError, ConflictError, ValidationDomainError
from app.domain.text import match_key
from app.main import app
from app.models.accounting import JournalEntry, JournalLine
from app.models.barcode import Barcode
from app.models.catalogue import Brand, Category, InventoryItem, ItemImage, ItemVariantGroup
from app.models.inventory import InventoryBalance, StockMovement
from app.models.settings import AuditLog
from app.schemas.catalogue import (
    CategoryUpdateRequest,
    ItemCreateRequest,
    VariantGenerateRequest,
)
from app.services import (
    attachment_service,
    catalogue_service,
    image_storage,
    item_image_service,
    opening_import_service,
    variant_service,
)
from app.services.accounting_service import bootstrap_accounting_defaults
from app.services.shipment_service import SHIPPABLE_ITEM_TYPES
from tests.conftest import (
    TEST_DATABASE_URL,
    login_client,
    make_user,
    reset_schema,
    resolve_test_db_name,
    set_role_permissions,
)

BANGLA_POT = "হাঁড়ি"
BANGLA_PAN = "কড়াই"


def _client(username: str) -> TestClient:
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    return tc


@pytest.fixture()
def admin(client: TestClient, db_session: Session) -> TestClient:
    _ = client
    make_user(db_session, username="boss", role="super_admin")
    return _client("boss")


def _ok(resp: Any, code: int = 200) -> Any:
    assert resp.status_code == code, resp.text
    return resp.json() if resp.content else None


def _item(tc: TestClient, sku: str, code: int = 201, **extra: Any) -> Any:
    return _ok(tc.post("/api/items", json={"sku": sku, "name": f"Item {sku}", **extra}), code)


def _brand(tc: TestClient, name: str) -> Any:
    return _ok(tc.post("/api/brands", json={"name": name}), 201)


def _count(db: Session, model: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


def _run_together(calls: list[Callable[[], Any]]) -> list[Any]:
    """Run the calls in parallel threads; an AppError is returned as the result."""
    barrier = threading.Barrier(len(calls))
    results: list[Any] = [None] * len(calls)

    def run(index: int, call: Callable[[], Any]) -> None:
        barrier.wait(timeout=10)
        try:
            results[index] = call()
        except AppError as exc:
            results[index] = exc

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


# ------------------------------------------------------------------------------ test set-up


def test_test_database_name_is_restricted() -> None:
    assert resolve_test_db_name(None) == "qistarah_inventory_test"
    assert resolve_test_db_name("qistarah_inventory_test_3") == "qistarah_inventory_test_3"
    for bad in ("qistarah_inventory", "postgres", 'qistarah_inventory_test"; DROP', "x_test"):
        with pytest.raises(RuntimeError):
            resolve_test_db_name(bad)


def test_schema_reset_checks_the_connected_database() -> None:
    """Only connects to the maintenance database; the refusal comes before the DROP."""
    engine = create_engine(make_url(TEST_DATABASE_URL).set(database="postgres"))
    try:
        with engine.connect() as conn, pytest.raises(RuntimeError):
            reset_schema(conn)
    finally:
        engine.dispose()


@pytest.mark.parametrize("path", ["/api/items/{id}/image", "/api/setup/import/products"])
def test_oversized_requests_are_refused_before_sign_in(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr("app.core.body_limit.max_body_bytes", lambda: 1000)
    url = path.replace("{id}", str(uuid.uuid4()))
    method = "PUT" if "image" in path else "POST"
    kind = {"Content-Type": "application/json" if method == "POST" else "multipart/form-data"}
    if method == "PUT":
        kind["Content-Type"] += "; boundary=x"
    part = b'--x\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'
    chunks = [part, *[b"0" * 400] * 5]
    known = client.request(method, url, content=b"".join(chunks), headers=kind)
    assert known.status_code == 413 and known.json() == {"detail": "The request is too large"}
    unknown = client.request(method, url, content=iter(chunks), headers=kind)
    assert "content-length" not in unknown.request.headers
    assert unknown.status_code == 413, unknown.text
    small = client.request(
        method, url, files={"file": b"0"} if method == "PUT" else None,
        json={"csv_content": "sku"} if method == "POST" else None,
    )
    assert small.status_code == 401


def test_body_limit_leaves_room_for_the_largest_import() -> None:
    from app.core.body_limit import max_body_bytes

    largest = json.dumps({"csv_content": "\u0995" * 5_000_000}, ensure_ascii=False).encode()
    assert len(largest) < max_body_bytes()
    assert get_settings().attachment_max_upload_mb * 1024 * 1024 < max_body_bytes()


# ------------------------------------------------------------------------------------ goods


def test_goods_is_the_default_and_behaves_as_a_simple_product(admin: TestClient) -> None:
    pan = _item(admin, "PAN-1")
    assert pan["item_type"] == "goods" and pan["is_serialized"] is False
    assert pan["status"] == "active" and Decimal(pan["vat_rate"]) == 0

    child = _item(admin, "PART-1", item_type="component")
    bom = [{"child_item_id": child["id"], "quantity_per_unit": "1"}]
    assert "cannot define a BOM" in str(_item(admin, "PAN-2", 422, bom_lines=bom))
    resp = admin.post(
        "/api/disassembly", json={"source_item_id": pan["id"], "quantity": "1", "recoveries": []}
    )
    assert resp.status_code in (404, 422)

    # Serialized goods get their own serial prefix, which the scanner recognises.
    cooker = _item(admin, "COOK-1", is_serialized=True)
    _ok(
        admin.post("/api/inventory/receive", json={"item_id": cooker["id"], "quantity": "2"}), 201
    )
    serials = _ok(admin.get(f"/api/serials?item_id={cooker['id']}"))
    assert len(serials) == 2
    assert all(s["serial_number"].startswith("QST-GDS-") for s in serials)

    # A goods item inside an old-style BOM is counted like a component, not as an assembly.
    _item(
        admin,
        "SET-1",
        item_type="finished_device",
        bom_lines=[{"child_item_id": pan["id"], "quantity_per_unit": "2"}],
    )
    rows = {r["sku"]: r for r in _ok(admin.get("/api/boms/accounting/components"))}
    assert rows["PAN-1"]["item_type"] == "goods"


def test_goods_can_be_shipped() -> None:
    assert "goods" in SHIPPABLE_ITEM_TYPES


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "   "},
        {"name": "\u200d"},
        {"name": "Pan\x00"},
        {"name": "Pan\x07"},
        {"name_bn": "\x00"},
        {"notes": "a\x00b"},
        {"attributes": {"Size": ["\x00"]}},
        {"brand": "RF\x07L"},
        {"selling_price": "10000000000"},
        {"selling_price": "9999999999.99995"},
        {"unit_cost": "1e40"},
        {"unit_cost": "NaN"},
        {"min_stock_threshold": "10000000000"},
    ],
)
def test_item_input_that_cannot_be_stored_is_422(admin: TestClient, bad: dict[str, Any]) -> None:
    item = _item(admin, "OK-1")
    body = {"sku": "BAD-1", "name": "Pan", **bad}
    assert admin.post("/api/items", json=body).status_code == 422
    assert admin.patch(f"/api/items/{item['id']}", json=bad).status_code == 422


def test_item_input_that_worked_before_still_works(admin: TestClient) -> None:
    item = _item(
        admin, "OK-2", name="  Fry\tpan  24 ", unit_cost="1.23455", selling_price="9999999999.9999",
        notes="line 1\nline 2",
    )
    assert item["name"] == "Fry pan 24" and item["notes"] == "line 1\nline 2"
    # More than four decimals are rounded, not refused.
    assert Decimal(item["unit_cost"]) == Decimal("1.2346")
    joined = "\u09b0\u200d\u09cd\u09af\u09be\u0995"  # Bangla spelling with a zero-width joiner
    changed = _ok(
        admin.patch(
            f"/api/items/{item['id']}", json={"selling_price": "0.00005", "name_bn": joined}
        )
    )
    assert Decimal(changed["selling_price"]) == Decimal("0.0001") and changed["name_bn"] == joined
    for url in ("/api/brands", "/api/categories"):
        for name in ("  ", "A\x00", "A\x1b"):
            assert admin.post(url, json={"name": name}).status_code == 422
    # NUL in a search is ignored instead of failing.
    assert _ok(admin.get("/api/items", params={"search": "fry\x00"}))["total"] == 1


def test_disassembly_refuses_goods(admin: TestClient, db_session: Session) -> None:
    from app.schemas.disassembly import DisassemblyExecuteRequest
    from app.services.disassembly_service import execute_disassembly

    pan = _item(admin, "PAN-1")
    actor = db_session.scalar(select(AuditLog.actor_id).where(AuditLog.actor_id.is_not(None)))
    assert actor is not None
    payload = DisassemblyExecuteRequest.model_construct(
        source_item_id=uuid.UUID(pan["id"]), location_id=None
    )
    with pytest.raises(ValidationDomainError, match="cannot be disassembled"):
        execute_disassembly(db_session, payload, actor_id=actor)


# ----------------------------------------------------------------------------------- brands


def test_brand_master_and_legacy_brand_text(admin: TestClient, db_session: Session) -> None:
    kiam = _brand(admin, "  Kiam   Metal ")
    assert kiam["name"] == "Kiam Metal"
    for duplicate in ("KIAM METAL", "kiam  metal", "Ｋiam Metal"):
        assert admin.post("/api/brands", json={"name": duplicate}).status_code == 409
    assert admin.post("/api/brands", json={"name": "   "}).status_code == 422

    by_text = _item(admin, "A-1", brand=" kiam metal")
    assert (by_text["brand_id"], by_text["brand"]) == (kiam["id"], "Kiam Metal")
    created = _item(admin, "A-2", brand="RFL")
    assert created["brand"] == "RFL"
    assert _item(admin, "A-3", brand_id=kiam["id"], brand="KIAM METAL")["brand"] == "Kiam Metal"
    _item(admin, "A-4", 422, brand_id=kiam["id"], brand="RFL")
    _item(admin, "A-5", 404, brand_id=str(uuid.uuid4()))

    url = f"/api/items/{by_text['id']}"
    # Legacy null is ignored, brand_id null clears, contradiction is refused.
    assert _ok(admin.patch(url, json={"brand": None}))["brand"] == "Kiam Metal"
    assert admin.patch(url, json={"brand_id": None, "brand": "RFL"}).status_code == 422
    cleared = _ok(admin.patch(url, json={"brand_id": None}))
    assert cleared["brand"] is None and cleared["brand_id"] is None
    assert _ok(admin.patch(url, json={"brand": "rfl"}))["brand"] == "RFL"
    last = db_session.scalars(
        select(AuditLog).where(AuditLog.action == "item.update").order_by(
            AuditLog.created_at.desc()
        )
    ).first()
    assert last is not None
    assert last.details["before"]["brand"] is None and last.details["after"]["brand"] == "RFL"

    assert admin.delete(f"/api/brands/{kiam['id']}").status_code == 409  # A-3 uses it
    counts = {b["name"]: b["item_count"] for b in _ok(admin.get("/api/brands"))}
    assert counts == {"Kiam Metal": 1, "RFL": 2}
    unused = _brand(admin, "Unused")
    _ok(admin.delete(f"/api/brands/{unused['id']}"), 204)

    # Inactive: stays on its items, cannot be newly assigned, not suggested.
    _ok(admin.patch(f"/api/brands/{kiam['id']}", json={"is_active": False}))
    a3 = _ok(admin.get("/api/items?search=A-3"))["items"][0]
    assert _ok(
        admin.patch(f"/api/items/{a3['id']}", json={"brand_id": kiam["id"], "name": "New"})
    )["brand"] == "Kiam Metal"
    assert admin.patch(url, json={"brand_id": kiam["id"]}).status_code == 422
    assert _ok(admin.get("/api/items/suggestions"))["brands"] == ["RFL"]
    assert [b["name"] for b in _ok(admin.get("/api/brands"))] == ["RFL"]
    assert len(_ok(admin.get("/api/brands?include_inactive=true"))) == 2
    assert admin.patch(f"/api/brands/{kiam['id']}", json={"name": "rfl"}).status_code == 409


def test_new_brand_needs_categories_write(admin: TestClient, db_session: Session) -> None:
    _brand(admin, "Kiam")
    set_role_permissions(db_session, "branch_manager", remove={"categories:write"})
    make_user(db_session, username="mgr", role="branch_manager")
    mgr = _client("mgr")
    assert _item(mgr, "B-1", brand="KIAM")["brand"] == "Kiam"
    _item(mgr, "B-2", 403, brand="Unknown Co")
    item = _ok(mgr.get("/api/items?search=B-1"))["items"][0]
    assert mgr.patch(f"/api/items/{item['id']}", json={"brand": "Other"}).status_code == 403
    assert mgr.post("/api/brands", json={"name": "Other"}).status_code == 403
    assert _count(db_session, Brand) == 1
    make_user(db_session, username="view", role="viewer")
    viewer = _client("view")
    assert viewer.get("/api/brands").status_code == 200
    assert TestClient(app).get("/api/brands").status_code == 401


def _migration() -> ModuleType:
    path = next(
        (Path(__file__).resolve().parents[1] / "alembic" / "versions").glob("*_phase32_*.py")
    )
    spec = importlib.util.spec_from_file_location("phase32", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_brand_backfill_grouping() -> None:
    migration = _migration()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    texts = [
        "KIAM", "Kiam", " Kiam ",  # most used wins
        "rfl", "RFL",  # tie: earliest item wins
        BANGLA_PAN, f"{BANGLA_PAN} ",
        "", "   ", None,
    ]
    rows = [(value, start + timedelta(days=i)) for i, value in enumerate(texts)]
    groups = migration.group_brands(rows)
    assert {g["name"] for g in groups.values()} == {"Kiam", "rfl", groups[
        match_key(BANGLA_PAN)]["name"]}
    assert groups["kiam"]["spellings"] == ["KIAM", "Kiam"]
    assert len(groups) == 3
    same_day = [("b x", start), ("B X", start)]
    assert migration.group_brands(same_day)["b x"]["name"] == "B X"  # then alphabetical
    for value in ("KIAM  x", "Ｗalton", BANGLA_POT, "Straße"):
        assert migration.brand_key(value) == match_key(value)


# ----------------------------------------------------------------------------------- status


def test_status_and_legacy_archived_flag(admin: TestClient) -> None:
    item = _item(admin, "S-1")
    url = f"/api/items/{item['id']}"

    def patch(code: int = 200, **body: Any) -> Any:
        return _ok(admin.patch(url, json=body), code)

    archived = patch(is_archived=True)
    assert (archived["status"], archived["is_archived"]) == ("archived", True)
    assert _ok(admin.get("/api/items?search=S-1"))["total"] == 0
    assert _ok(admin.get("/api/items?status=archived"))["total"] == 1
    assert patch(is_archived=False)["status"] == "active"
    assert patch(status="discontinued")["is_archived"] is False
    assert patch(is_archived=False)["status"] == "discontinued"  # was not archived: no change
    patch(422, status="active", is_archived=True)
    patch(422, status="archived", is_archived=False)
    patch(422, status="gone")
    assert patch(status="archived", is_archived=True)["is_archived"] is True


def test_discontinued_can_be_sold_but_not_ordered(admin: TestClient, db_session: Session) -> None:
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    main = next(x for x in _ok(admin.get("/api/locations")) if x["code"] == "MAIN")
    item = _item(admin, "D-1", min_stock_threshold="5", unit_cost="10", selling_price="20")
    _ok(admin.post("/api/inventory/receive", json={"item_id": item["id"], "quantity": "3"}), 201)

    def order(submit: bool = True) -> Any:
        return admin.post(
            "/api/purchase-orders",
            json={
                "supplier_name": "Supplier",
                "destination_location_id": main["id"],
                "submit_immediately": submit,
                "items": [{"item_id": item["id"], "quantity_ordered": "2", "unit_cost": "10"}],
            },
        )

    open_po, draft_po = _ok(order(), 201), _ok(order(submit=False), 201)
    assert len(_ok(admin.get("/api/purchase-orders/reorder-suggestions"))) == 1
    _ok(admin.patch(f"/api/items/{item['id']}", json={"status": "discontinued"}))
    assert _ok(admin.get("/api/purchase-orders/reorder-suggestions")) == []
    refused = order()
    assert refused.status_code == 422 and "discontinued" in refused.text
    assert admin.post(f"/api/purchase-orders/{draft_po['id']}/submit").status_code == 422
    # What was already ordered can still arrive, and the rest can be sold.
    received = admin.post(
        f"/api/purchase-orders/{open_po['id']}/receive",
        json={"lines": [{"po_item_id": open_po["items"][0]["id"], "quantity_received": "2"}]},
    )
    assert received.status_code in (200, 201), received.text
    _sell(admin, item, main["id"])


@pytest.mark.parametrize("status", ["discontinued", "archived"])
def test_only_active_items_can_be_ordered(admin: TestClient, status: str) -> None:
    main = next(x for x in _ok(admin.get("/api/locations")) if x["code"] == "MAIN")
    item = _item(admin, "ORD-1")
    body = {
        "supplier_name": "Supplier",
        "destination_location_id": main["id"],
        "items": [{"item_id": item["id"], "quantity_ordered": "2", "unit_cost": "10"}],
    }
    drafts = [_ok(admin.post("/api/purchase-orders", json=body), 201) for _ in range(2)]
    _ok(admin.post(f"/api/purchase-orders/{drafts[0]['id']}/submit"))
    _ok(admin.patch(f"/api/items/{item['id']}", json={"status": status}))
    refused = admin.post(f"/api/purchase-orders/{drafts[1]['id']}/submit")
    assert refused.status_code == 422 and status in refused.text
    received = admin.post(
        f"/api/purchase-orders/{drafts[0]['id']}/receive",
        json={"lines": [{"po_item_id": drafts[0]["items"][0]["id"], "quantity_received": "2"}]},
    )
    assert received.status_code in (200, 201), received.text


def _sell(tc: TestClient, item: Any, location_id: str) -> uuid.UUID:
    """Post an invoice for one unit; returns the invoice id."""
    customer = _ok(
        tc.post(
            "/api/recipients",
            json={"recipient_type": "customer", "name": f"Buyer {item['sku']}"},
        ),
        201,
    )
    invoice = _ok(
        tc.post(
            "/api/sales/invoices",
            json={
                "customer_id": customer["id"],
                "location_id": location_id,
                "lines": [{"item_id": item["id"], "quantity": "1", "unit_price": "20"}],
            },
        ),
        201,
    )
    if invoice["status"] == "draft":
        _ok(tc.post(f"/api/sales/invoices/{invoice['id']}/post", json={}))
    return uuid.UUID(invoice["id"])


def test_vat_rate_never_reaches_the_ledger(admin: TestClient, db_session: Session) -> None:
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    main = next(x for x in _ok(admin.get("/api/locations")) if x["code"] == "MAIN")
    journals = []
    for sku, vat in (("V-0", "0"), ("V-15", "15")):
        item = _item(admin, sku, vat_rate=vat, hs_code=" 7615.10 ", unit_cost="8")
        assert item["hs_code"] == "7615.10" and Decimal(item["vat_rate"]) == Decimal(vat)
        _ok(
            admin.post("/api/inventory/receive", json={"item_id": item["id"], "quantity": "2"}),
            201,
        )
        invoice_id = _sell(admin, item, main["id"])
        lines = db_session.execute(
            select(JournalLine.account_id, JournalLine.debit, JournalLine.credit)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(JournalEntry.source_id == str(invoice_id))
        ).all()
        assert lines and sum(x.debit for x in lines) == sum(x.credit for x in lines)
        journals.append(sorted((str(a), d, c) for a, d, c in lines))
    assert journals[0] == journals[1]
    for bad in ({"vat_rate": "101"}, {"vat_rate": "-1"}, {"hs_code": "76/15"}):
        _item(admin, "V-BAD", 422, **bad)


# ------------------------------------------------------------------------------- categories


def test_categories_have_two_levels(admin: TestClient) -> None:
    def create(name: str, code: int = 201, **extra: Any) -> Any:
        return _ok(admin.post("/api/categories", json={"name": name, **extra}), code)

    def patch(category: Any, code: int = 200, **body: Any) -> Any:
        return _ok(admin.patch(f"/api/categories/{category['id']}", json=body), code)

    cookware = create("Cookware", name_bn=" রান্নার   পাত্র ")
    assert cookware["name_bn"] == "রান্নার পাত্র"
    pans = create("Pans", parent_id=cookware["id"])
    create("Deep", 422, parent_id=pans["id"])
    create(" PANS ", 409, parent_id=cookware["id"])
    kitchen = create("Kitchen")
    other_pans = create("Pans", parent_id=kitchen["id"])  # same name, other parent
    assert other_pans["slug"] == "pans-2"
    create("Something", 409, slug="pans")
    patch(cookware, 422, parent_id=kitchen["id"])  # has children
    patch(cookware, 422, parent_id=cookware["id"])
    patch(other_pans, 409, parent_id=cookware["id"])
    assert patch(other_pans, parent_id=None)["parent_id"] is None
    assert patch(other_pans, name_bn="প্যান")["name"] == "Pans"
    assert patch(other_pans, name_bn=None)["name_bn"] is None

    first, second = create(BANGLA_POT), create(BANGLA_PAN)
    assert first["slug"] != second["slug"]

    _item(admin, "C-1", category_id=pans["id"])
    _item(admin, "C-2", category_id=cookware["id"])
    listed = _ok(admin.get(f"/api/items?category_id={cookware['id']}"))
    assert {i["sku"] for i in listed["items"]} == {"C-1", "C-2"} and listed["total"] == 2
    child = next(i for i in listed["items"] if i["sku"] == "C-1")
    assert (child["category_name"], child["parent_category_name"]) == ("Pans", "Cookware")
    assert _ok(admin.get(f"/api/items?category_id={pans['id']}"))["total"] == 1
    assert _ok(admin.get("/api/items?search=cookware"))["total"] == 2


def test_concurrent_opposite_reparenting_cannot_make_a_cycle(
    admin: TestClient, db_session: Session, test_engine: Engine
) -> None:
    ids = [
        uuid.UUID(_ok(admin.post("/api/categories", json={"name": n}), 201)["id"])
        for n in ("Left", "Right")
    ]
    actor = db_session.scalar(select(AuditLog.actor_id).where(AuditLog.actor_id.is_not(None)))
    assert actor is not None
    db_session.commit()
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

    def place(child: uuid.UUID, parent: uuid.UUID) -> None:
        with make_session() as db:
            catalogue_service.update_category(
                db, child, CategoryUpdateRequest(parent_id=parent), actor_id=actor
            )

    results = _run_together([lambda: place(ids[0], ids[1]), lambda: place(ids[1], ids[0])])
    assert sum(isinstance(r, ValidationDomainError) for r in results) == 1
    parents = db_session.scalars(select(Category.parent_id)).all()
    assert sum(p is not None for p in parents) == 1


def test_concurrent_creates_with_the_same_sku(
    admin: TestClient, db_session: Session, test_engine: Engine
) -> None:
    _ = admin
    actor = db_session.scalar(select(AuditLog.actor_id).where(AuditLog.actor_id.is_not(None)))
    assert actor is not None
    db_session.commit()
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

    def create(sku: str) -> None:
        with make_session() as db:
            catalogue_service.create_item(
                db, ItemCreateRequest(sku=sku, name="Pan"), actor_id=actor
            )

    results = _run_together([lambda: create("same-sku"), lambda: create("SAME-SKU")])
    assert sum(isinstance(r, ConflictError) for r in results) == 1
    assert _count(db_session, InventoryItem) == 1


# ----------------------------------------------------------------------------------- photos


def _photo(size: tuple[int, int] = (1600, 800), fmt: str = "JPEG", **save: Any) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, format=fmt, **save)
    return out.getvalue()


def _put_photo(tc: TestClient, item: Any, data: bytes, name: str = "x.jpg") -> Any:
    return tc.put(f"/api/items/{item['id']}/image", files={"file": (name, data)})


def test_item_photo_rights_storage_and_replacement(
    admin: TestClient, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "attachments_dir_raw", str(tmp_path))
    item = _item(admin, "PH-1")
    assert admin.get(f"/api/items/{item['id']}/image").status_code == 404
    exif = Image.Exif()
    exif[0x0112] = 6  # rotated 90 degrees
    exif[0x010F] = "SecretCamera"
    exif.get_ifd(0x8825)[2] = (23.0, 48.0, 0.0)  # GPS latitude
    saved = _ok(_put_photo(admin, item, _photo(exif=exif), "../../evil name.php"))
    row = db_session.scalars(select(ItemImage)).one()
    assert (row.width, row.height) == (600, 1200)  # upright
    assert row.storage_path == f"catalogue/{row.id.hex}.webp"
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.*"))
    assert files == sorted([row.storage_path, row.thumb_path])
    for name in files:
        content = (tmp_path / name).read_bytes()
        assert b"SecretCamera" not in content and b"Exif" not in content
        with Image.open(io.BytesIO(content)) as img:
            assert img.format == "WEBP" and not dict(img.getexif())

    # items:read is enough, also without documents:read and without a branch header.
    set_role_permissions(db_session, "viewer", remove={"documents:read"})
    make_user(db_session, username="view", role="viewer")
    viewer = _client("view")
    shown = viewer.get(saved["thumb_url"])
    assert shown.status_code == 200 and shown.headers["content-type"] == "image/webp"
    assert shown.headers["x-content-type-options"] == "nosniff"
    with Image.open(io.BytesIO(shown.content)) as img:
        assert max(img.size) == 256
    assert _put_photo(viewer, item, _photo()).status_code == 403
    assert viewer.delete(f"/api/items/{item['id']}/image").status_code == 403
    assert TestClient(app).get(saved["image_url"]).status_code == 401
    assert _ok(admin.get("/api/attachments/folders")) == []

    replaced = _ok(_put_photo(admin, item, _photo((300, 300), "PNG")))
    assert replaced["image_url"] != saved["image_url"]
    assert _count(db_session, ItemImage) == 2  # the old one is kept
    _ok(admin.delete(f"/api/items/{item['id']}/image"), 204)
    assert admin.get(f"/api/items/{item['id']}/image").status_code == 404
    assert admin.delete(f"/api/items/{item['id']}/image").status_code == 404
    actions = db_session.scalars(
        select(AuditLog.action).where(AuditLog.action.like("item.image%"))
    ).all()
    assert sorted(actions) == ["item.image_remove", "item.image_set", "item.image_set"]


def test_bad_photos_are_refused_and_leave_nothing(
    admin: TestClient, db_session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "attachments_dir_raw", str(tmp_path))
    item = _item(admin, "PH-2")
    bad = {
        "pdf": b"%PDF-1.4 fake",
        "text": b"<svg onload=alert(1)>",
        "empty": b"",
        "cut": _photo()[:400],
        "tiny": _photo((4, 400)),
        "too long": _photo((20_001, 16), "PNG"),
    }
    for label, data in bad.items():
        assert _put_photo(admin, item, data).status_code == 422, label
    # A decompression bomb is refused from its header, before any pixel is decoded.
    monkeypatch.setattr(image_storage.Image, "MAX_IMAGE_PIXELS", None)
    bomb = _photo((16, 16), "PNG").replace(
        (16).to_bytes(4, "big") * 2, (15_000).to_bytes(4, "big") * 2, 1
    )
    assert _put_photo(admin, item, bomb).status_code == 422
    assert _put_photo(admin, {"id": uuid.uuid4()}, _photo()).status_code == 404

    def broken_audit(*_a: Any, **_k: Any) -> None:
        raise ConflictError("boom")

    with monkeypatch.context() as mp:
        mp.setattr("app.services.item_image_service.record_audit", broken_audit)
        assert _put_photo(admin, item, _photo()).status_code == 409
    assert _count(db_session, ItemImage) == 0
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_large_phone_photo_works_and_large_png_does_not(
    admin: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "attachments_dir_raw", str(tmp_path))
    item = _item(admin, "PH-3")
    phone = _photo((8160, 6120))
    _ok(_put_photo(admin, item, phone))
    document = image_storage.encode_webp(
        phone, edges=(2400,), message="x", limits=attachment_service.IMAGE_LIMITS
    )[0]
    assert (document.width, document.height) == (2400, 1800)
    png = _photo((7700, 7700), "PNG")
    refused = _put_photo(admin, item, png)
    assert refused.status_code == 422 and "JPG" in refused.text
    with pytest.raises(ValidationDomainError):
        image_storage.encode_webp(
            png, edges=(2400,), message="x", limits=attachment_service.IMAGE_LIMITS
        )


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "TIFF", "WEBP"])
@pytest.mark.parametrize("orientation", range(1, 9))
def test_every_exif_orientation_ends_upright(fmt: str, orientation: int) -> None:
    upright = Image.new("RGB", (1600, 800), "white")
    upright.paste("red", (0, 0, 800, 400))  # red top-left quarter
    undo = {
        2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
        4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
        6: Image.Transpose.ROTATE_90, 7: Image.Transpose.TRANSVERSE,
        8: Image.Transpose.ROTATE_270,
    }
    stored = upright.transpose(undo[orientation]) if orientation in undo else upright
    exif = Image.Exif()
    exif[0x0112] = orientation
    out = io.BytesIO()
    stored.save(out, fmt, exif=exif)
    result = image_storage.encode_webp(
        out.getvalue(), edges=(400,), message="x", limits=item_image_service.LIMITS
    )[0]
    picture = Image.open(io.BytesIO(result.data)).convert("RGB")
    assert picture.size == (400, 200)

    def is_red(x: int, y: int) -> bool:
        pixel = picture.getpixel((x, y))
        assert isinstance(pixel, tuple)
        return pixel[0] > 200 and pixel[1] < 80

    corners = [is_red(x, y) for x, y in ((50, 30), (350, 30), (50, 170), (350, 170))]
    assert corners == [True, False, False, False]


def test_encoding_is_limited_to_a_few_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_storage, "ENCODE_WAIT_SECONDS", 0)
    taken = [
        image_storage._encode_slots.acquire(timeout=5)
        for _ in range(image_storage.MAX_PARALLEL_ENCODES)
    ]

    def encode() -> Any:
        return image_storage.encode_webp(
            _photo(), edges=(100,), message="x", limits=item_image_service.LIMITS
        )

    try:
        assert all(taken)
        with pytest.raises(AppError) as busy:
            encode()
        assert busy.value.status_code == 503
    finally:
        for _ in taken:
            image_storage._encode_slots.release()
    assert encode()


# --------------------------------------------------------------------------------- variants

AXES = [
    {"key": "size", "values": ["20 cm", "24 cm", "28 cm"]},
    {"key": "colour", "values": ["Red", "Black"]},
]


def _preview(tc: TestClient, item: Any, code: int = 200, **body: Any) -> Any:
    return _ok(
        tc.post(f"/api/items/{item['id']}/variants/preview", json={"axes": AXES, **body}), code
    )


def _rows(preview: Any) -> list[dict[str, Any]]:
    return [
        {k: r[k] for k in ("attributes", "sku", "name")}
        for r in preview["rows"]
        if not r["exists"]
    ]


def _generate(tc: TestClient, item: Any, rows: Any, key: str | None = None, **body: Any) -> Any:
    return tc.post(
        f"/api/items/{item['id']}/variants/generate",
        json={"axes": AXES, "variants": rows, **body},
        headers={"Idempotency-Key": key} if key else {},
    )


def _source(tc: TestClient) -> Any:
    category = _ok(tc.post("/api/categories", json={"name": "Pans"}), 201)
    return _item(
        tc,
        "PAN",
        category_id=category["id"],
        brand="Kiam",
        supplier="Dhaka Supply",
        part_number="P-1",
        name_bn=BANGLA_PAN,
        hs_code="7615",
        vat_rate="7.5",
        min_stock_threshold="4",
        unit_cost="500",
        selling_price="900",
        description="Non-stick",
        notes="Fragile",
        attributes={"Color": "Any", "size": "Any", "coating": "Granite"},
    )


def test_generate_creates_plain_items(admin: TestClient, db_session: Session) -> None:
    source = _source(admin)
    _ok(_put_photo(admin, source, _photo((64, 64))))
    _ok(admin.post(f"/api/barcodes/items/{source['id']}/generate"), 201)
    before = {m: _count(db_session, m) for m in (Barcode, StockMovement, InventoryBalance)}
    _ok(admin.patch(f"/api/items/{source['id']}", json={"status": "discontinued"}))

    preview = _preview(admin, source)
    assert preview["new_count"] == 6 and _count(db_session, InventoryItem) == 1
    assert [r["sku"] for r in preview["rows"]][:2] == ["PAN-20CM-RED", "PAN-20CM-BLACK"]
    assert preview["rows"][0]["name"] == "Item PAN - 20 cm / Red"
    rows = _rows(preview)
    rows[0]["selling_price"] = "950"
    rows[1]["unit_cost"] = "480"
    result = _ok(_generate(admin, source, rows), 201)
    created = {i["sku"]: i for i in result["created"]}
    assert len(created) == 6 and len(result["group"]["members"]) == 6
    assert result["group"]["name"] == "Item PAN" and result["group"]["name_bn"] == BANGLA_PAN

    first = created["PAN-20CM-RED"]
    assert first["variant_attributes"] == {"size": "20 cm", "colour": "Red"}
    for field in (
        "category_id", "brand_id", "supplier", "unit_of_measure", "description", "notes",
        "hs_code", "vat_rate", "min_stock_threshold", "item_type", "is_serialized",
    ):
        assert first[field] == source[field], field
    assert first["attributes"] == {"coating": "Granite"}
    assert first["part_number"] is None and first["status"] == "active"
    assert Decimal(first["selling_price"]) == 950 and Decimal(first["unit_cost"]) == 0
    second = created["PAN-20CM-BLACK"]
    assert Decimal(second["selling_price"]) == 900 and Decimal(second["unit_cost"]) == 480
    assert admin.get(first["thumb_url"]).status_code == 200  # shares the photo
    assert {m: _count(db_session, m) for m in before} == before
    assert _ok(admin.get(f"/api/items/{source['id']}"))["variant_group_id"] is None

    audits = db_session.scalars(select(AuditLog).where(AuditLog.action == "item.create")).all()
    assert sum(a.details.get("source_sku") == "PAN" for a in audits) == 6

    # Extending from a member: known options are greyed out, new ones appended, axes fixed.
    axes = [{"key": "colour", "values": ["red", "নীল"]}, {"key": "size", "values": ["20 CM"]}]
    more = _preview(admin, first, axes=axes)
    assert [(r["sku"], r["exists"]) for r in more["rows"]] == [
        ("PAN-20CM-RED", True), ("PAN-20CM-C3", False),
    ]
    _preview(admin, first, 422, axes=[{"key": "size", "values": ["32 cm"]}])
    extended = _ok(_generate(admin, first, _rows(more), axes=axes), 201)
    assert extended["group"]["id"] == result["group"]["id"]
    assert extended["group"]["attributes"][1]["values"] == ["Red", "Black", "নীল"]
    assert _count(db_session, ItemVariantGroup) == 1
    listed = _ok(admin.get(f"/api/items?variant_group_id={result['group']['id']}"))
    assert listed["total"] == 7


def test_source_can_be_one_of_the_variants(admin: TestClient) -> None:
    source = _source(admin)
    own = {"size": "24 CM", "colour": "red"}
    preview = _preview(admin, source, source_attributes=own)
    assert preview["new_count"] == 5
    assert [r["existing_item_id"] for r in preview["rows"] if r["exists"]] == [source["id"]]
    clash = [{"attributes": {"colour": "Red", "size": "24 cm"}, "sku": "X", "name": "X"}]
    refused = _generate(admin, source, clash, source_attributes=own)
    assert refused.status_code == 409 and "'PAN'" in refused.text
    result = _ok(_generate(admin, source, _rows(preview), source_attributes=own), 201)
    assert len(result["group"]["members"]) == 6
    member = _ok(admin.get(f"/api/items/{source['id']}"))
    assert member["variant_attributes"] == {"size": "24 cm", "colour": "Red"}


def test_generate_is_all_or_nothing(admin: TestClient, db_session: Session) -> None:
    source = _source(admin)
    _item(admin, "pan-24cm-black")
    rows = _rows(_preview(admin, source))
    proposed = [r["sku"] for r in rows]
    assert "PAN-24CM-BLACK-2" in proposed and "PAN-24CM-BLACK" not in proposed
    rows[3]["sku"] = "PAN-24CM-BLACK"
    refused = _generate(admin, source, rows)
    assert refused.status_code == 409 and "pan-24cm-black" in refused.text

    def one(sku: str, **attributes: str) -> dict[str, Any]:
        return {"attributes": attributes, "sku": sku, "name": sku}

    twice = [one("T-1", size="20 cm", colour="Red"), one("T-2", colour="RED", size="20 CM")]
    assert _generate(admin, source, twice).status_code == 409
    same_sku = [one("T-1", size="20 cm", colour="Red"), one("t-1", size="24 cm", colour="Red")]
    assert _generate(admin, source, same_sku).status_code == 409
    for bad in (
        [one("T-1", size="99 cm", colour="Red")],
        [one("T-1", size="20 cm")],
        [one(f"T-{i}", size="20 cm", colour="Red") for i in range(101)],
        [],
    ):
        assert _generate(admin, source, bad).status_code == 422
    assert _count(db_session, InventoryItem) == 2 and _count(db_session, ItemVariantGroup) == 0

    values = [str(n) for n in range(20)]
    big = [{"key": "size", "values": values}, {"key": "colour", "values": values[:6]}]
    _preview(admin, source, 422, axes=big)  # 120 new items
    _preview(admin, source, 422, axes=[{"key": "size", "values": ["1 L", "1  l"]}])
    _preview(admin, source, 422, axes=[AXES[0], AXES[0]])
    device = _item(admin, "DEV", item_type="finished_device")
    _preview(admin, device, 422)
    _ok(admin.patch(f"/api/items/{source['id']}", json={"status": "archived"}))
    _preview(admin, source, 422)


def test_variant_input_that_cannot_be_stored_is_422(
    admin: TestClient, db_session: Session
) -> None:
    source = _source(admin)
    rows = _rows(_preview(admin, source))[:1]
    for bad in (
        {"name": " "}, {"name": "x\x00"}, {"name_bn": "x\x01"},
        {"selling_price": "10000000000"}, {"unit_cost": "1e30"},
        {"attributes": {"size": "\x00", "colour": "Red"}},
        {"attributes": {"size": " ", "colour": "Red"}},
    ):
        assert _generate(admin, source, [{**rows[0], **bad}]).status_code == 422, bad
    assert _generate(admin, source, rows, group_name="G\x00").status_code == 422
    assert _count(db_session, ItemVariantGroup) == 0
    created = _ok(_generate(admin, source, [{**rows[0], "selling_price": "1.00005"}]), 201)
    assert Decimal(created["created"][0]["selling_price"]) == Decimal("1.0001")


def test_generate_idempotency(
    admin: TestClient, db_session: Session, test_engine: Engine
) -> None:
    source = _source(admin)
    rows = _rows(_preview(admin, source))
    first = _ok(_generate(admin, source, rows, key="k-1"), 201)
    again = _ok(_generate(admin, source, rows, key="k-1"), 201)
    assert again == first and _count(db_session, InventoryItem) == 7
    assert _generate(admin, source, rows[:2], key="k-1").status_code == 409
    assert _generate(admin, source, rows).status_code == 409  # retry without a key

    other = _item(admin, "POT")
    payload = VariantGenerateRequest.model_validate(
        {"axes": AXES, "variants": _rows(_preview(admin, other))}
    )
    actor = db_session.scalar(select(AuditLog.actor_id).where(AuditLog.actor_id.is_not(None)))
    assert actor is not None
    db_session.commit()
    make_session = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

    def run() -> None:
        with make_session() as db:
            variant_service.generate_variants(
                db, uuid.UUID(other["id"]), payload, actor_id=actor
            )

    results = _run_together([run, run])
    assert sum(isinstance(r, ConflictError) for r in results) == 1
    assert _count(db_session, InventoryItem) == 14


def test_variant_costs_are_protected(admin: TestClient, db_session: Session) -> None:
    source = _source(admin)
    set_role_permissions(db_session, "branch_manager", remove={"costs:read"})
    make_user(db_session, username="mgr", role="branch_manager")
    mgr = _client("mgr")
    rows = _rows(_preview(mgr, source))
    assert _generate(mgr, source, [{**rows[0], "unit_cost": "5"}]).status_code == 403
    result = _ok(_generate(mgr, source, rows, key="cost"), 201)
    assert all(i["unit_cost"] is None for i in result["created"])
    group_url = f"/api/variant-groups/{result['group']['id']}"
    assert all(m["unit_cost"] is None for m in _ok(mgr.get(group_url))["members"])
    replay = _ok(_generate(mgr, source, rows, key="cost"), 201)
    assert all(i["unit_cost"] is None for i in replay["created"])
    assert all(m["unit_cost"] is not None for m in _ok(admin.get(group_url))["members"])

    make_user(db_session, username="view", role="viewer")
    viewer = _client("view")
    assert viewer.get(group_url).status_code == 200
    member = result["created"][0]
    member_url = f"{group_url}/members/{member['id']}"
    attributes = {"attributes": member["variant_attributes"]}
    for resp in (
        viewer.post(f"/api/items/{source['id']}/variants/preview", json={"axes": AXES}),
        _generate(viewer, source, rows),
        viewer.patch(group_url, json={"name": "X"}),
        viewer.put(member_url, json=attributes),
        viewer.delete(member_url),
        viewer.delete(group_url),
    ):
        assert resp.status_code == 403


def test_variant_group_members(admin: TestClient, db_session: Session) -> None:
    source = _source(admin)
    group = _ok(_generate(admin, source, _rows(_preview(admin, source))[:2]), 201)["group"]
    url = f"/api/variant-groups/{group['id']}"
    renamed = _ok(admin.patch(url, json={"name": " Frying  pans ", "name_bn": None}))
    assert renamed["name"] == "Frying pans" and renamed["name_bn"] is None

    loose = _item(admin, "OLD-PAN")

    def put(item: Any, **attributes: str) -> Any:
        return admin.put(f"{url}/members/{item['id']}", json={"attributes": attributes})

    assert put(loose, size="20 cm", colour="RED").status_code == 409
    assert put(loose, size="20 cm").status_code == 422
    joined = _ok(put(loose, size="20 CM", colour="Green"))
    assert len(joined["members"]) == 3
    assert joined["attributes"][0]["values"] == ["20 cm"]
    assert _ok(put(loose, size="30 cm", colour="green"))["attributes"][0]["values"] == [
        "20 cm", "30 cm",
    ]
    other = _ok(_generate(admin, _item(admin, "POT"), [
        {"attributes": {"size": "20 cm", "colour": "Red"}, "sku": "POT-1", "name": "Pot"}
    ]), 201)
    assert put(other["created"][0], size="40 cm", colour="Red").status_code == 409

    assert admin.delete(url).status_code == 409
    for member in joined["members"]:
        _ok(admin.delete(f"{url}/members/{member['id']}"), 204)
    assert admin.delete(f"{url}/members/{loose['id']}").status_code == 404
    _ok(admin.delete(url), 204)
    assert admin.get(url).status_code == 404
    assert _ok(admin.get(f"/api/items/{loose['id']}"))["variant_attributes"] is None
    actions = set(db_session.scalars(
        select(AuditLog.action).where(AuditLog.action.like("variant_group.%"))
    ))
    assert actions == {
        "variant_group.create", "variant_group.update", "variant_group.member_set",
        "variant_group.member_remove", "variant_group.delete",
    }


# --------------------------------------------------------------------- list, export, import


def test_paging_search_and_export(admin: TestClient) -> None:
    for number in range(9):
        _item(admin, f"SAME-{number}", name="Same name", brand="Kiam")
    seen = [
        i["sku"]
        for page in (1, 2, 3)
        for i in _ok(admin.get(f"/api/items?page={page}&page_size=3"))["items"]
    ]
    assert len(set(seen)) == 9
    source = _source(admin)
    _ok(_generate(admin, source, _rows(_preview(admin, source))[:1]), 201)
    assert _ok(admin.get("/api/items", params={"search": BANGLA_PAN}))["total"] == 1
    assert _ok(admin.get("/api/items", params={"search": "kiam"}))["total"] == 11
    brand_id = _ok(admin.get("/api/brands"))[0]["id"]
    assert _ok(admin.get(f"/api/items?brand_id={brand_id}"))["total"] == 11

    export = admin.get("/api/items/export?item_type=goods")
    assert "goods.csv" in export.headers["content-disposition"]
    reader = csv.DictReader(io.StringIO(export.text))
    rows = {r["sku"]: r for r in reader}
    assert list(reader.fieldnames or [])[-8:] == [
        "name_bn", "parent_category", "hs_code", "vat_rate", "status",
        "size", "colour", "material",
    ]
    assert rows["PAN"]["name_bn"] == BANGLA_PAN and rows["PAN"]["vat_rate"] == "7.5"
    variant = rows["PAN-20CM-RED"]
    assert (variant["size"], variant["colour"], variant["material"]) == ("20 cm", "Red", "")
    assert variant["status"] == "active" and variant["brand"] == "Kiam"


def test_search_takes_wildcards_literally_and_finds_bangla_categories(admin: TestClient) -> None:
    cookware = {"name": "Cookware", "name_bn": BANGLA_POT}
    parent = _ok(admin.post("/api/categories", json=cookware), 201)
    child = _ok(
        admin.post(
            "/api/categories",
            json={"name": "Pans", "name_bn": BANGLA_PAN, "parent_id": parent["id"]},
        ),
        201,
    )
    _item(admin, "A_1", name="Juice 100%", category_id=child["id"])
    _item(admin, "AB1", name="Juice 100", category_id=parent["id"], brand="50% Off/Co")

    def found(text: str) -> list[str]:
        page = _ok(admin.get("/api/items", params={"search": text}))
        return sorted(i["sku"] for i in page["items"])

    assert found("a_1") == ["A_1"]
    assert found("100%") == ["A_1"]
    assert found("%") == ["AB1", "A_1"] and found("_") == ["A_1"]
    assert found("off/c") == ["AB1"] and found("\\") == []
    assert found(BANGLA_PAN) == ["A_1"]
    assert found(BANGLA_POT) == ["AB1", "A_1"]


def test_import_locks_and_unusable_values(
    admin: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken: list[str] = []
    for name in ("lock_skus", "lock_categories", "lock_brands"):
        original = getattr(opening_import_service, name)

        def lock(db: Session, name: str = name, original: Any = original) -> None:
            taken.append(name)
            original(db)

        monkeypatch.setattr(opening_import_service, name, lock)

    def load(line: str) -> Any:
        text = f"sku,name,category,unit_cost,selling_price\n{line}"
        return admin.post("/api/setup/import/products", json={"csv_content": text})

    for bad in (
        f"L-1,{'x' * 161},,,", "L-1,Pan\x07,,,", "L-1,Pan\x00,,,", f"L-1,Pan,{'c' * 97},,",
        "L-1,Pan,,1e40,", "L-1,Pan,,,NaN", "L-1,Pan,,,9999999999.99995", "L-1,Pan,,1.23455,",
    ):
        assert load(bad).status_code == 422, bad
    assert _count(db_session, InventoryItem) == 0
    taken.clear()
    _ok(load("L-1,Pan  big,Pots,1.2346,2"), 201)
    assert taken == ["lock_skus", "lock_categories", "lock_brands"]
    item = _ok(admin.get("/api/items"))["items"][0]
    assert item["name"] == "Pan big" and Decimal(item["unit_cost"]) == Decimal("1.2346")


def test_product_import_uses_goods_and_brands(admin: TestClient, db_session: Session) -> None:
    top = _ok(admin.post("/api/categories", json={"name": "Pans"}), 201)
    parent = _ok(admin.post("/api/categories", json={"name": "Kitchen"}), 201)
    _ok(admin.post("/api/categories", json={"name": "Pans", "parent_id": parent["id"]}), 201)
    kiam = _brand(admin, "Kiam")

    def load(tc: TestClient, *lines: str) -> Any:
        text = "\n".join(["sku,name,item_type,category,brand", *lines])
        return tc.post("/api/setup/import/products", json={"csv_content": text})

    _ok(load(admin, "I-1,Pan,,pans, KIAM ", "I-2,Pot,product,Pots,RFL", "I-3,Lid,goods,Pots,rfl",
             f"I-4,Bowl,goods,{BANGLA_POT},"), 201)
    items = {i["sku"]: i for i in _ok(admin.get("/api/items"))["items"]}
    assert {i["item_type"] for i in items.values()} == {"goods"}
    assert {i["status"] for i in items.values()} == {"active"}
    assert items["I-1"]["brand_id"] == kiam["id"] and items["I-1"]["category_id"] == top["id"]
    assert items["I-2"]["brand_id"] == items["I-3"]["brand_id"]
    assert items["I-4"]["brand"] is None and _count(db_session, Brand) == 2

    # Rules of the item form apply, and one bad row imports nothing.
    set_role_permissions(
        db_session, "branch_manager", add={"opening:import"}, remove={"categories:write"}
    )
    make_user(db_session, username="mgr", role="branch_manager")
    mgr = _client("mgr")
    refused = load(mgr, "J-1,Pan,,,Kiam", "J-2,Pan,,,Nobody Knows")
    assert refused.status_code == 403 and "Row 3" in refused.text
    _ok(admin.patch(f"/api/brands/{kiam['id']}", json={"is_active": False}))
    inactive = load(admin, "J-3,Pan,,,Kiam")
    assert inactive.status_code == 422 and "Row 2" in inactive.text
    assert _ok(admin.get("/api/items"))["total"] == 4
