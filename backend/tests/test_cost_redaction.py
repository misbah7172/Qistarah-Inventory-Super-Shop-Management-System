"""Phase 1 part 3b: cost redaction (``costs:read``).

Cost prices, stock values, COGS and margins are null for roles without ``costs:read``
(cashier, warehouse keeper, viewer) and present for roles holding it (super admin, owner,
branch manager, accountant, custom roles granted it). Users without it cannot set cost fields.
"""

import csv
import importlib.util
import io
from decimal import Decimal
from pathlib import Path
from typing import Any

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.domain.permissions import (
    ALL_PERMISSIONS,
    COST_BEARING_PERMISSIONS,
    SYSTEM_ROLE_PERMISSIONS,
    cost_bearing_without_costs,
)
from app.models.settings import AuditLog
from app.services.cost_redaction import (
    INVENTORY_COST_FIELDS,
    assert_can_write_costs,
    can_see_costs,
    redact_costs,
)
from app.services.role_service import get_role_by_code
from tests.conftest import make_user, set_role_permissions
from tests.test_erp_phase3_sales_ar_quotations import (
    _make_role_client,
    _seed_opening_stock,
)

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "a6d3e8f1b290_phase28_cost_redaction.py"
)

HIDDEN = ("cashier", "warehouse_keeper", "viewer")
VISIBLE = ("super_admin", "branch_manager", "accountant")


def _clients(db: Session, roles: tuple[str, ...]) -> dict[str, TestClient]:
    out: dict[str, TestClient] = {}
    for role in roles:
        make_user(db, username=f"cr_{role}", role=role)
        out[role] = _make_role_client(f"cr_{role}")
    return out


def _seed(db: Session) -> tuple[dict[str, TestClient], dict[str, Any], str]:
    clients = _clients(db, HIDDEN + VISIBLE)
    item, loc_id = _seed_opening_stock(
        clients["super_admin"], db, sku="CR-PAN", name="Frying Pan", qty="10",
        unit_cost="40", selling_price="100",
    )
    return clients, item, loc_id


def _csv_rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


# ----------------------------------------------------------------------------- seed / migration


def test_system_roles_holding_costs_read() -> None:
    holders = {code for code, perms in SYSTEM_ROLE_PERMISSIONS.items() if "costs:read" in perms}
    assert holders == {"super_admin", "owner_admin", "branch_manager", "accountant"}


def test_migration_grants_branch_manager_costs_read_and_downgrade_is_safe(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    spec = importlib.util.spec_from_file_location("phase28_cost_redaction", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def run(step: str) -> None:
        conn = db_session.connection()
        with Operations.context(MigrationContext.configure(conn)):
            getattr(module, step)()
        db_session.commit()
        db_session.expire_all()

    def bm_perms() -> frozenset[str]:
        return get_role_by_code(db_session, "branch_manager").permission_codes

    def audits(action: str) -> list[AuditLog]:
        return list(db_session.scalars(select(AuditLog).where(AuditLog.action == action)))

    # Seeded roles already hold it: upgrade is a no-op, downgrade leaves it alone.
    assert "costs:read" in bm_perms()
    run("upgrade")
    assert audits("role.system_grant") == []
    run("downgrade")
    assert "costs:read" in bm_perms() and audits("role.system_revoke") == []

    # A pre-28 database: the migration adds the grant with a system audit row.
    set_role_permissions(db_session, "branch_manager", remove={"costs:read"})
    run("upgrade")
    assert "costs:read" in bm_perms()
    grants = audits("role.system_grant")
    assert len(grants) == 1 and grants[0].actor_id is None
    assert grants[0].details["permissions_added"] == ["costs:read"]
    run("upgrade")  # idempotent
    assert len(audits("role.system_grant")) == 1

    # Downgrade removes only what this migration added and audits the revoke.
    run("downgrade")
    assert "costs:read" not in bm_perms()
    assert len(audits("role.system_revoke")) == 1
    # An admin grants it again later: a second downgrade keeps the admin's grant.
    set_role_permissions(db_session, "branch_manager", add={"costs:read"})
    run("downgrade")
    assert "costs:read" in bm_perms()


# ----------------------------------------------------------------------------- unit helpers


class _Holder:
    def __init__(self, perms: set[str]) -> None:
        self.effective_permissions = frozenset(perms)


def test_redact_helpers_null_nested_fields_and_detect_writes() -> None:
    from app.core.exceptions import ForbiddenError
    from app.schemas.catalogue import ItemUpdateRequest

    payload = {"a": [{"unit_cost": "4", "name": "x", "inner": {"cogs_total": "1"}}]}
    assert redact_costs(payload, _Holder({"costs:read"}))["a"][0]["unit_cost"] == "4"
    redacted = redact_costs(payload, _Holder(set()))
    assert redacted["a"][0] == {"unit_cost": None, "name": "x", "inner": {"cogs_total": None}}
    assert can_see_costs(None) is False
    assert {"unit_cost", "total_cogs", "gross_profit", "margin_percent"} <= INVENTORY_COST_FIELDS

    no_cost = _Holder({"items:write"})
    assert_can_write_costs(ItemUpdateRequest(name="Pan"), no_cost)  # cost not sent: allowed
    assert_can_write_costs(ItemUpdateRequest(unit_cost=None), no_cost)  # explicit null: allowed
    try:
        assert_can_write_costs(ItemUpdateRequest(unit_cost=Decimal("5")), no_cost)
    except ForbiddenError as exc:
        assert "costs:read" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected 403")


# ----------------------------------------------------------------------------- items / stock


def test_items_and_stock_outputs_are_redacted(client: TestClient, db_session: Session) -> None:
    _ = client
    clients, item, _loc = _seed(db_session)
    admin = clients["super_admin"]
    bc = admin.post(
        "/api/barcodes",
        json={"barcode_value": "CR-PAN-BC", "entity_type": "item", "item_id": item["id"]},
    )
    assert bc.status_code == 201, bc.text

    for role, c in clients.items():
        hidden = role in HIDDEN
        listing = c.get("/api/items")
        assert listing.status_code == 200, (role, listing.text)
        row = next(i for i in listing.json()["items"] if i["id"] == item["id"])
        detail = c.get(f"/api/items/{item['id']}").json()
        balances = c.get("/api/inventory/balances", params={"item_id": item["id"]}).json()
        movements = c.get("/api/movements", params={"item_id": item["id"]}).json()["items"]
        resolved = c.get("/api/barcodes/resolve/CR-PAN-BC")
        export = c.get("/api/items/export")
        assert export.status_code == 200, (role, export.text)
        csv_row = next(r for r in _csv_rows(export.text) if r["sku"] == "CR-PAN")
        assert balances and movements, role
        if hidden:
            assert row["unit_cost"] is None and row["total_stock_value"] is None, role
            assert detail["unit_cost"] is None, role
            assert all(b["unit_cost"] is None and b["stock_value"] is None for b in balances)
            assert all(m["unit_cost"] is None and m["total_cost"] is None for m in movements)
            assert csv_row["unit_cost"] == "" and csv_row["loose_stock_value"] == "", role
            # quantities and selling prices stay visible
            assert Decimal(row["total_on_hand"]) == Decimal("10")
            assert Decimal(row["selling_price"]) == Decimal("100")
        else:
            assert Decimal(row["unit_cost"]) == Decimal("40"), role
            assert Decimal(row["total_stock_value"]) == Decimal("400"), role
            assert Decimal(detail["unit_cost"]) == Decimal("40")
            assert Decimal(balances[0]["stock_value"]) == Decimal("400")
            assert Decimal(csv_row["unit_cost"]) == Decimal("40")
        if resolved.status_code == 200:  # barcodes:scan (cashier, keeper, branch manager)
            assert resolved.json()["status"] == "matched"
            scanned = resolved.json()["item"]
            assert (scanned["unit_cost"] is None) == hidden, role


# ----------------------------------------------------------------------------- sales / reports


def test_sales_and_report_outputs_are_redacted(client: TestClient, db_session: Session) -> None:
    _ = client
    clients, item, loc_id = _seed(db_session)
    admin = clients["super_admin"]
    qs = admin.post(
        "/api/sales/quick-sale",
        json={
            "location_id": loc_id,
            "payment_method": "cash",
            "lines": [{"item_id": item["id"], "quantity": "2", "unit_price": "100"}],
        },
    )
    assert qs.status_code == 201, qs.text
    assert Decimal(qs.json()["invoice"]["total_cogs"]) == Decimal("80")
    invoice_id = qs.json()["invoice"]["id"]

    checked: set[str] = set()
    for role, c in clients.items():
        hidden = role in HIDDEN
        inv = c.get(f"/api/sales/invoices/{invoice_id}")
        if inv.status_code == 200:  # sales:read
            checked.add(f"invoice:{role}")
            body = inv.json()
            invoices = c.get("/api/sales/invoices").json()
            if hidden:
                assert body["total_cogs"] is None, role
                assert body["lines"][0]["cogs_unit_cost"] is None
                assert body["lines"][0]["cogs_total"] is None
                assert all(i["total_cogs"] is None for i in invoices)
                assert Decimal(body["total"]) == Decimal("200")  # sale amounts stay
            else:
                assert Decimal(body["total_cogs"]) == Decimal("80"), role
                assert Decimal(body["lines"][0]["cogs_unit_cost"]) == Decimal("40")
            by_item = c.get("/api/reports/sales-by-item")
            assert by_item.status_code == 200, by_item.text
            line = next(r for r in by_item.json() if r["item_id"] == item["id"])
            by_item_csv = _csv_rows(
                c.get("/api/reports/sales-by-item", params={"export": "csv"}).text
            )
            if hidden:
                assert line["cogs"] is None and line["gross_profit"] is None
                assert line["margin_percent"] is None
                assert by_item_csv[0]["cogs"] == "" and by_item_csv[0]["gross_profit"] == ""
                assert Decimal(line["net_sales"]) == Decimal("200")
            else:
                assert Decimal(line["cogs"]) == Decimal("80")
                assert Decimal(line["gross_profit"]) == Decimal("120")
        valuation = c.get("/api/reports/valuation")
        if valuation.status_code == 200:  # reports:read
            checked.add(f"valuation:{role}")
            v = next(r for r in valuation.json() if r["sku"] == "CR-PAN")
            v_csv = next(
                r
                for r in _csv_rows(c.get("/api/reports/valuation", params={"export": "csv"}).text)
                if r["sku"] == "CR-PAN"
            )
            wh = c.get("/api/reports/warehouse-valuation").json()
            if hidden:
                assert v["unit_cost"] is None and v["loose_stock_value"] is None
                assert v_csv["unit_cost"] == "" and v_csv["loose_stock_value"] == ""
                assert all(r["warehouse_stock_value"] is None for r in wh)
                assert Decimal(v["loose_on_hand"]) == Decimal("8")
            else:
                assert Decimal(v["unit_cost"]) == Decimal("40")
                assert Decimal(v["loose_stock_value"]) == Decimal("320")
                assert Decimal(v_csv["loose_stock_value"]) == Decimal("320")
    # every role group was exercised at least once
    assert {"invoice:cashier", "invoice:viewer", "invoice:branch_manager"} <= checked
    assert {"valuation:viewer", "valuation:branch_manager", "valuation:accountant"} <= checked


def test_purchase_order_prices_hidden_from_receivers(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    clients, item, loc_id = _seed(db_session)
    admin = clients["super_admin"]
    po = admin.post(
        "/api/purchase-orders",
        json={
            "supplier_name": "Pan Supplier",
            "destination_location_id": loc_id,
            "submit_immediately": True,
            "items": [{"item_id": item["id"], "quantity_ordered": "5", "unit_cost": "42"}],
        },
    )
    assert po.status_code == 201, po.text
    po_id = po.json()["id"]
    po_item_id = po.json()["items"][0]["id"]

    keeper = clients["warehouse_keeper"]
    seen = keeper.get(f"/api/purchase-orders/{po_id}").json()
    assert seen["items"][0]["unit_cost"] is None and seen["items"][0]["line_total"] is None
    assert seen["total_cost"] is None and seen["amount_due"] is None
    listing = keeper.get("/api/purchase-orders").json()
    assert all(p["total_cost"] is None for p in listing)
    bm = clients["branch_manager"].get(f"/api/purchase-orders/{po_id}").json()
    assert Decimal(bm["items"][0]["unit_cost"]) == Decimal("42")

    # Receiving with a cost override needs costs:read; plain receiving does not.
    over = keeper.post(
        f"/api/purchase-orders/{po_id}/receive",
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "1", "unit_cost": "1"}]},
    )
    assert over.status_code == 403, over.text
    ok = keeper.post(
        f"/api/purchase-orders/{po_id}/receive",
        json={"lines": [{"po_item_id": po_item_id, "quantity_received": "2"}]},
    )
    assert ok.status_code == 200, ok.text
    receipt_line = ok.json()["receipts"][0]["lines"][0]
    assert receipt_line["unit_cost"] is None and receipt_line["line_cost"] is None
    full = admin.get(f"/api/purchase-orders/{po_id}").json()
    assert Decimal(full["receipts"][0]["lines"][0]["unit_cost"]) == Decimal("42")


# ----------------------------------------------------------------------------- writes


def test_cost_writes_need_costs_read(client: TestClient, db_session: Session) -> None:
    _ = client
    clients, item, loc_id = _seed(db_session)
    cashier = clients["cashier"]

    # stock:receive without costs:read: cost override 403, receipt at current cost allowed
    with_cost = cashier.post(
        "/api/inventory/receive",
        json={"item_id": item["id"], "location_id": loc_id, "quantity": "1", "unit_cost": "5"},
    )
    assert with_cost.status_code == 403, with_cost.text
    plain = cashier.post(
        "/api/inventory/receive",
        json={"item_id": item["id"], "location_id": loc_id, "quantity": "1"},
    )
    assert plain.status_code == 201, plain.text
    assert plain.json()["unit_cost"] is None

    # A cashier role granted items:write still cannot set item costs.
    set_role_permissions(db_session, UserRole.OPERATOR, add={"items:write"})
    create = cashier.post(
        "/api/items",
        json={"sku": "CR-POT", "name": "Pot", "item_type": "finished_device", "unit_cost": "9"},
    )
    assert create.status_code == 403, create.text
    create = cashier.post(
        "/api/items", json={"sku": "CR-POT", "name": "Pot", "item_type": "finished_device"}
    )
    assert create.status_code == 201, create.text
    assert create.json()["unit_cost"] is None
    patch = cashier.patch(f"/api/items/{item['id']}", json={"unit_cost": "1"})
    assert patch.status_code == 403, patch.text
    patch = cashier.patch(f"/api/items/{item['id']}", json={"name": "Frying Pan 28cm"})
    assert patch.status_code == 200, patch.text
    admin_view = clients["super_admin"].get(f"/api/items/{item['id']}").json()
    assert Decimal(admin_view["unit_cost"]) == Decimal("40")  # untouched

    # Opening stock import carries unit costs: costs:read required.
    set_role_permissions(db_session, UserRole.OPERATOR, add={"opening:import"})
    imp = cashier.post(
        "/api/setup/import/opening-stock",
        json={"csv_content": "sku,warehouse_code,quantity,unit_cost\nCR-POT,MAIN,1,5\n"},
    )
    assert imp.status_code == 403, imp.text


def test_custom_role_with_costs_read_sees_costs(client: TestClient, db_session: Session) -> None:
    _ = client
    clients, item, _loc = _seed(db_session)
    created = clients["super_admin"].post(
        "/api/roles",
        json={
            "code": "stock_auditor",
            "name": "Stock Auditor",
            "permissions": ["branches:read", "items:read", "inventory:read", "costs:read"],
        },
    )
    assert created.status_code == 201, created.text
    make_user(db_session, username="cr_auditor", role="stock_auditor")
    auditor = _make_role_client("cr_auditor")
    detail = auditor.get(f"/api/items/{item['id']}")
    assert detail.status_code == 200, detail.text
    assert Decimal(detail.json()["unit_cost"]) == Decimal("40")

    # Granting costs:read to a system role applies on the next request.
    viewer = clients["viewer"]
    assert viewer.get(f"/api/items/{item['id']}").json()["unit_cost"] is None
    set_role_permissions(db_session, UserRole.VIEWER, add={"costs:read"})
    assert Decimal(viewer.get(f"/api/items/{item['id']}").json()["unit_cost"]) == Decimal("40")


# ----------------------------------------------------------------------------- phase 29:
# cost-bearing permissions (payables, purchase returns, recurring, PO advances)

PHASE29 = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "b7e4f2a9c351_phase29_cost_bearing_permissions.py"
)


PHASE34 = PHASE29.with_name("f3a9c5d7e214_phase34_prices.py")
PHASE46 = PHASE29.with_name("e5a1c9f3d728_phase46_offers.py")


def _load_phase29(path: Path = PHASE29) -> Any:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cost_bearing_permissions_need_costs_read_on_every_system_role() -> None:
    # Phase 34 added the price list codes (minimum prices), phase 46 the offers (same reason).
    literal = frozenset().union(
        *(_load_phase29(path).COST_BEARING for path in (PHASE29, PHASE34, PHASE46))
    )
    assert literal == COST_BEARING_PERMISSIONS
    assert COST_BEARING_PERMISSIONS <= ALL_PERMISSIONS
    for code, perms in SYSTEM_ROLE_PERMISSIONS.items():
        assert cost_bearing_without_costs(perms) == [], code
    assert "payables:read" not in SYSTEM_ROLE_PERMISSIONS["viewer"]


def test_viewer_cannot_read_payables_purchase_returns_or_recurring(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    clients = _clients(db_session, ("viewer", "accountant"))
    viewer = clients["viewer"]
    for url in (
        "/api/payables/bills",
        "/api/payables/payments",
        "/api/payables/purchase-returns",
        "/api/payables/vendors",
        "/api/recurring/templates",
        "/api/reports/ap-aging",
        "/api/reports/purchases-by-vendor",
    ):
        assert viewer.get(url).status_code == 403, url
    assert clients["accountant"].get("/api/payables/bills").status_code == 200
    assert clients["accountant"].get("/api/payables/purchase-returns").status_code == 200


def test_role_with_cost_bearing_permission_requires_costs_read(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="cb_admin", role="super_admin")
    admin = _make_role_client("cb_admin")

    bad = admin.post(
        "/api/roles",
        json={"code": "ap_clerk", "name": "AP Clerk", "permissions": ["payables:read"]},
    )
    assert bad.status_code == 422, bad.text
    assert "costs:read" in bad.json()["detail"] and "payables:read" in bad.json()["detail"]
    for perm in ("recurring:read", "purchase_returns:write", "purchase_orders:advance"):
        resp = admin.post(
            "/api/roles", json={"code": "cb_x", "name": "X", "permissions": [perm]}
        )
        assert resp.status_code == 422, (perm, resp.text)

    ok = admin.post(
        "/api/roles",
        json={
            "code": "ap_clerk",
            "name": "AP Clerk",
            "permissions": ["payables:read", "payables:write", "costs:read"],
        },
    )
    assert ok.status_code == 201, ok.text
    role_id = ok.json()["id"]

    # Dropping costs:read while keeping payables is rejected; dropping both is fine.
    drop = admin.patch(f"/api/roles/{role_id}", json={"permissions": ["payables:read"]})
    assert drop.status_code == 422, drop.text
    assert admin.patch(
        f"/api/roles/{role_id}", json={"permissions": ["items:read"]}
    ).status_code == 200

    # Adding a cost-bearing permission to a system role without costs:read is rejected.
    viewer_id = str(get_role_by_code(db_session, "viewer").id)
    viewer_perms = sorted(SYSTEM_ROLE_PERMISSIONS["viewer"] | {"payables:read"})
    resp = admin.patch(f"/api/roles/{viewer_id}", json={"permissions": viewer_perms})
    assert resp.status_code == 422, resp.text
    resp = admin.patch(
        f"/api/roles/{viewer_id}", json={"permissions": [*viewer_perms, "costs:read"]}
    )
    assert resp.status_code == 200, resp.text

    # A pre-rule role (written directly) is rejected on its next save, but can be deactivated.
    legacy = admin.post(
        "/api/roles", json={"code": "legacy_ap", "name": "Legacy", "permissions": ["items:read"]}
    ).json()
    set_role_permissions(db_session, "legacy_ap", add={"payables:read"})
    rename = admin.patch(f"/api/roles/{legacy['id']}", json={"name": "Legacy AP"})
    assert rename.status_code == 422, rename.text
    off = admin.patch(f"/api/roles/{legacy['id']}", json={"is_active": False})
    assert off.status_code == 200, off.text


def test_phase29_migration_revokes_from_roles_without_costs_read(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    module = _load_phase29()

    def run(step: str) -> None:
        conn = db_session.connection()
        with Operations.context(MigrationContext.configure(conn)):
            getattr(module, step)()
        db_session.commit()
        db_session.expire_all()

    def perms(code: str) -> frozenset[str]:
        return get_role_by_code(db_session, code).permission_codes

    def audits(action: str) -> list[AuditLog]:
        return [
            a
            for a in db_session.scalars(select(AuditLog).where(AuditLog.action == action))
            if a.details.get("migration") == "phase29_cost_bearing_permissions"
        ]

    # Pure function on the phase-27 seed: only viewer's payables:read goes.
    assert module.revocations(
        {"viewer": {"payables:read", "items:read"}, "accountant": {"payables:read", "costs:read"},
         "super_admin": {"payables:read"}}
    ) == [("viewer", "payables:read")]

    # Current seed already complies: no-op.
    run("upgrade")
    assert audits("role.system_revoke") == []

    # A pre-29 database: viewer holds payables:read, cashier got recurring:read from an admin,
    # and a custom role violates the rule (left alone).
    set_role_permissions(db_session, "viewer", add={"payables:read"})
    set_role_permissions(db_session, "cashier", add={"recurring:read"})
    make_user(db_session, username="cb_admin2", role="super_admin")
    _make_role_client("cb_admin2").post(
        "/api/roles", json={"code": "custom_ap", "name": "Custom", "permissions": ["items:read"]}
    )
    set_role_permissions(db_session, "custom_ap", add={"payables:read"})
    run("upgrade")
    assert "payables:read" not in perms("viewer")
    assert "recurring:read" not in perms("cashier")
    assert "payables:read" in perms("custom_ap")
    assert "payables:read" in perms("accountant")
    revokes = audits("role.system_revoke")
    assert len(revokes) == 2 and all(a.actor_id is None for a in revokes)
    assert sorted(a.details["permissions_removed"][0] for a in revokes) == [
        "payables:read",
        "recurring:read",
    ]
    run("upgrade")  # idempotent
    assert len(audits("role.system_revoke")) == 2

    # Downgrade restores only what this migration removed (once), and skips grants already back.
    set_role_permissions(db_session, "cashier", add={"recurring:read"})
    run("downgrade")
    assert "payables:read" in perms("viewer")
    assert len(audits("role.system_grant")) == 1
    run("downgrade")
    assert len(audits("role.system_grant")) == 1


def test_cost_blind_po_reader_sees_null_settlement_and_advances(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    clients, item, loc_id = _seed(db_session)
    admin = clients["super_admin"]
    vendor = admin.post("/api/recipients", json={"recipient_type": "vendor", "name": "Pan Co"})
    assert vendor.status_code == 201, vendor.text
    po = admin.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor.json()["id"],
            "destination_location_id": loc_id,
            "submit_immediately": True,
            "items": [{"item_id": item["id"], "quantity_ordered": "5", "unit_cost": "42"}],
        },
    )
    assert po.status_code == 201, po.text
    po_id = po.json()["id"]
    adv = admin.post(f"/api/purchase-orders/{po_id}/advances", json={"amount": "210"})
    assert adv.status_code == 201, adv.text

    settlement = (
        "advance_paid",
        "advance_refunded",
        "advance_applied",
        "advance_available",
        "bills_settled",
        "amount_due",
    )
    amounts = ("amount", "amount_applied", "amount_refunded", "amount_available")
    keeper = clients["warehouse_keeper"]
    detail = keeper.get(f"/api/purchase-orders/{po_id}").json()
    assert all(detail[f] is None for f in settlement), detail
    assert all(detail["advances"][0][f] is None for f in amounts)
    listing = keeper.get("/api/purchase-orders").json()
    assert all(row[f] is None for row in listing for f in settlement)
    advances = keeper.get("/api/vendor-advances", params={"purchase_order_id": po_id}).json()
    assert advances and all(a[f] is None for a in advances for f in amounts)
    one = keeper.get(f"/api/vendor-advances/{adv.json()['id']}").json()
    assert one["amount"] is None and one["advance_number"] == adv.json()["advance_number"]

    bm = clients["branch_manager"].get(f"/api/purchase-orders/{po_id}").json()
    assert Decimal(bm["advance_paid"]) == Decimal("210")
    assert Decimal(bm["advances"][0]["amount"]) == Decimal("210")
