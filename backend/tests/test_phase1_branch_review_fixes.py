"""Phase 1 part 2 review fixes: per-branch journal balance guards (A3/A4), hidden modules head
office only (S1), serial and barcode scoping (S2/S6), company aggregates (S3), journal line
visibility (S4) and the credit-limit message (S5)."""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import SerialStatus, UserRole
from app.domain.permissions import ROLE_PERMISSIONS
from app.models.catalogue import Location
from app.models.manufacturing import SerialUnit
from tests.conftest import make_user
from tests.test_phase1_branch_sales import World, _acc_id, _client

ALL = {"X-Branch-Id": "all"}


@pytest.fixture
def branch_rights(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-group managers get the rights of this slice, so branch checks decide outcomes."""
    perms = ROLE_PERMISSIONS[UserRole.INVENTORY_MANAGER] | {"sales:post"}
    monkeypatch.setitem(ROLE_PERMISSIONS, UserRole.INVENTORY_MANAGER, perms)


def _b2_user(w: World, db: Session) -> TestClient:
    """A manager who can access branch B2 only (no head office)."""
    user = make_user(db, username="b2_mgr", role=UserRole.INVENTORY_MANAGER)
    resp = w.admin.put(
        f"/api/branches/users/{user.id}",
        json={"branch_ids": [w.b2], "default_branch_id": w.b2},
    )
    assert resp.status_code == 200, resp.text
    return _client("b2_mgr")


def _serial(db: Session, w: World, number: str, location: str | None) -> SerialUnit:
    su = SerialUnit(
        serial_number=number,
        item_id=uuid.UUID(w.item_id),
        current_location_id=uuid.UUID(location) if location else None,
        status=SerialStatus.IN_STOCK.value if location else SerialStatus.SHIPPED.value,
    )
    db.add(su)
    db.commit()
    return su


# --------------------------------------------------------------------------- A3 / A4


def test_opening_gl_import_rejects_control_accounts(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    for code in ("1100", "2000", "1200", "1495"):  # AR, AP, inventory, inter-branch clearing
        resp = w.admin.post(
            "/api/setup/import/opening-balances",
            headers=w.hdr(w.b1),
            json={
                "as_of_date": date.today().isoformat(),
                "auto_balance_opening_equity": True,
                "rows": [{"account_code": code, "debit": "10.00", "credit": "0"}],
            },
        )
        assert resp.status_code == 422, (code, resp.text)
        assert "control account" in resp.json()["detail"]
    ok = w.admin.post(
        "/api/setup/import/opening-balances",
        headers=w.hdr(w.b1),
        json={
            "as_of_date": date.today().isoformat(),
            "auto_balance_opening_equity": True,
            "rows": [{"account_code": "1010", "debit": "10.00", "credit": "0"}],
        },
    )
    assert ok.status_code == 201, ok.text


def test_branch_deactivation_blocked_by_fixed_assets_and_clearing_balance(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    expense = _acc_id(db_session, "6000")
    b3 = w.admin.post("/api/branches", json={"code": "B3", "name": "Branch B3"}).json()["id"]
    b4 = w.admin.post("/api/branches", json={"code": "B4", "name": "Branch B4"}).json()["id"]

    # B3: a head-office journal charges an expense to B3 -> B3 carries a 1495 balance.
    je = w.admin.post(
        "/api/accounting/journal-entries",
        headers=w.hdr(w.b1),
        json={
            "entry_date": date.today().isoformat(),
            "memo": "HO pays B3 expense",
            "lines": [
                {"account_id": expense, "debit": "40.00", "branch_id": b3},
                {"account_id": w.bank, "credit": "40.00"},
            ],
        },
    )
    assert je.status_code == 201, je.text
    blocked = w.admin.patch(f"/api/branches/{b3}", json={"is_active": False})
    assert blocked.status_code == 409 and "Clearing" in blocked.json()["detail"], blocked.text
    rev = w.admin.post(
        f"/api/accounting/journal-entries/{je.json()['id']}/reverse",
        headers=w.hdr(w.b1),
        json={"reason": "settle"},
    )
    assert rev.status_code == 201, rev.text
    assert w.admin.patch(f"/api/branches/{b3}", json={"is_active": False}).status_code == 200

    # B4: an active fixed asset blocks deactivation; voiding it releases the branch.
    asset = w.admin.post(
        "/api/fixed-assets",
        headers=w.hdr(b4),
        json={"name": "B4 counter", "acquisition_date": date.today().isoformat(),
              "cost": "120", "useful_life_months": 12, "acquisition_offset_account_id": w.bank},
    )
    assert asset.status_code == 201, asset.text
    blocked = w.admin.patch(f"/api/branches/{b4}", json={"is_active": False})
    assert blocked.status_code == 409 and "fixed assets" in blocked.json()["detail"]
    void = w.admin.post(
        f"/api/fixed-assets/{asset.json()['id']}/void",
        headers=w.hdr(b4),
        json={"reason": "entered on wrong branch"},
    )
    assert void.status_code == 200, void.text
    assert w.admin.patch(f"/api/branches/{b4}", json={"is_active": False}).status_code == 200


# --------------------------------------------------------------------------- S1


def test_hidden_modules_are_head_office_only(client: TestClient, db_session: Session) -> None:
    _ = client
    w = World(db_session)
    b2_user = _b2_user(w, db_session)
    rec = w.admin.post(
        "/api/recipients",
        json={"name": "Ship Client", "initial_address": {
            "address_line": "1 Road", "city": "Dhaka", "country": "Bangladesh"}},
    )
    assert rec.status_code == 201, rec.text
    svc = w.admin.post(
        "/api/items",
        json={"sku": "SVC-INSTALL", "name": "Installation", "item_type": "service",
              "unit_of_measure": "pcs", "unit_cost": "0", "selling_price": "50.00"},
    )
    assert svc.status_code == 201, svc.text
    body = {"recipient_id": rec.json()["id"],
            "items": [{"item_id": svc.json()["id"], "quantity": "1"}]}
    sh = w.admin.post("/api/shipments", json=body, headers=w.hdr(w.b1))
    assert sh.status_code == 201, sh.text
    sh_id = sh.json()["id"]

    # B2-only user: the head office is not accessible -> 404 / empty list.
    assert b2_user.post("/api/shipments", json=body).status_code == 404
    assert b2_user.get("/api/shipments").json() == []
    assert b2_user.get(f"/api/shipments/{sh_id}").status_code == 404
    assert b2_user.get(f"/api/shipments/{sh_id}/label").status_code == 404
    assert b2_user.get("/api/shipments/scan/UNKNOWN-CODE").status_code == 404
    assert b2_user.post("/api/shipments/scan", json={"code": "UNKNOWN-CODE"}).status_code == 404
    assert b2_user.post(f"/api/shipments/{sh_id}/cancel", json={"reason": "x"}).status_code == 404
    assert b2_user.post("/api/manufacturing/execute", json={}).status_code == 404
    assert b2_user.get("/api/manufacturing/batches").json() == []
    assert b2_user.post("/api/assemblies/execute", json={}).status_code == 404
    assert b2_user.post("/api/disassembly", json={}).status_code == 404
    assert b2_user.get("/api/disassembly").json() == []

    # Group user: B2 or "All branches" active -> writes 422, reads under "all" allowed.
    assert w.admin.post("/api/shipments", json=body, headers=w.hdr(w.b2)).status_code == 422
    assert w.admin.post("/api/shipments", json=body, headers=ALL).status_code == 422
    assert w.admin.get("/api/shipments", headers=w.hdr(w.b2)).json() == []
    assert w.admin.get(f"/api/shipments/{sh_id}", headers=w.hdr(w.b2)).status_code == 404
    assert {s["id"] for s in w.admin.get("/api/shipments", headers=ALL).json()} == {sh_id}
    assert w.admin.get(f"/api/shipments/{sh_id}/label", headers=w.hdr(w.b1)).status_code == 200


# --------------------------------------------------------------------------- S2 / S6


def test_serials_and_serial_barcodes_follow_location_branch(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    b2_user = _b2_user(w, db_session)
    ho_serial = _serial(db_session, w, "SN-HO-1", w.b1_loc)
    b2_serial = _serial(db_session, w, "SN-B2-1", w.b2_loc)
    _serial(db_session, w, "SN-GONE-1", None)  # shipped: no location -> head office

    assert {s["serial_number"] for s in w.mgr.get("/api/serials").json()} == {
        "SN-HO-1", "SN-GONE-1"
    }
    assert {s["serial_number"] for s in b2_user.get("/api/serials").json()} == {"SN-B2-1"}
    assert b2_user.get("/api/serials/lookup", params={"serial_number": "SN-HO-1"}).status_code \
        == 404
    assert b2_user.get("/api/serials/SN-GONE-1").status_code == 404
    assert w.mgr.get("/api/serials/SN-B2-1").status_code == 404
    assert b2_user.get("/api/serials/SN-B2-1").status_code == 200

    # Defect / scrap of another branch's serial: 404 before any stock work.
    defect = {"status": "damaged", "reason": "cracked housing"}
    assert b2_user.post("/api/serials/SN-HO-1/defect", json=defect).status_code == 404
    assert w.mgr.post(
        "/api/serials/defect", json={"serial_number": "SN-B2-1", **defect}
    ).status_code == 404
    # Group user with B2 active touching an HO serial: accessible branch -> 422.
    assert w.admin.post(
        "/api/serials/SN-HO-1/defect", json=defect, headers=w.hdr(w.b2)
    ).status_code == 422
    db_session.expire_all()
    assert db_session.get(SerialUnit, ho_serial.id).status == SerialStatus.IN_STOCK.value

    # Serial barcodes: create / delete need the serial's branch; lists and resolve hide others.
    bc_body = {"barcode_value": "BC-B2-1", "entity_type": "serial_unit",
               "serial_unit_id": str(b2_serial.id)}
    assert w.mgr.post("/api/barcodes", json=bc_body).status_code == 404
    created = b2_user.post("/api/barcodes", json=bc_body)
    assert created.status_code == 201, created.text
    assert w.mgr.post("/api/barcodes", json={
        "barcode_value": "BC-HO-1", "entity_type": "serial_unit",
        "serial_unit_id": str(ho_serial.id)}).status_code == 201
    assert {b["barcode_value"] for b in w.mgr.get(
        "/api/barcodes", params={"entity_type": "serial_unit"}).json()} == {"BC-HO-1"}
    assert {b["barcode_value"] for b in b2_user.get(
        "/api/barcodes", params={"entity_type": "serial_unit"}).json()} == {"BC-B2-1"}
    assert w.mgr.get("/api/barcodes/resolve/BC-B2-1").json()["status"] == "unknown"
    assert w.mgr.get("/api/barcodes/resolve/SN-B2-1").json()["status"] == "unknown"
    assert b2_user.get("/api/barcodes/resolve/BC-B2-1").json()["status"] == "matched"
    assert w.mgr.delete(f"/api/barcodes/{created.json()['id']}").status_code == 404
    assert b2_user.delete(f"/api/barcodes/{created.json()['id']}").status_code == 204
    loc = db_session.get(Location, uuid.UUID(w.b2_loc))
    assert loc is not None and str(loc.branch_id) == w.b2


# --------------------------------------------------------------------------- S3 / S4


def test_company_aggregates_and_journal_line_visibility(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    w = World(db_session)
    b2_user = _b2_user(w, db_session)
    inventory = _acc_id(db_session, "1200")

    def balance(tc: TestClient, hdr: dict | None = None) -> Decimal:
        rows = tc.get("/api/accounting/accounts", headers=hdr or {}).json()
        return Decimal(next(a for a in rows if a["id"] == inventory)["current_balance"])

    # World stocks 20 @ 10 in each branch.
    assert balance(w.mgr) == Decimal("200.00")
    assert balance(b2_user) == Decimal("200.00")
    assert balance(w.admin, ALL) == Decimal("400.00")

    for path in ("/accounting/reconcile", "/payables/reconcile", "/sales/reconcile",
                 "/transfers/reconcile"):
        assert w.mgr.get(f"/api/{path.lstrip('/')}").status_code == 403, path
        assert w.admin.get(f"/api/{path.lstrip('/')}", headers=w.hdr(w.b1)).status_code == 200

    # Depreciation run journal: header on the head office, one asset per branch.
    y = date.today().year
    for hdr, name in ((w.hdr(w.b1), "HO desk"), (w.hdr(w.b2), "B2 shelf")):
        resp = w.admin.post(
            "/api/fixed-assets", headers=hdr,
            json={"name": name, "acquisition_date": f"{y}-01-10", "cost": "1200",
                  "useful_life_months": 12, "acquisition_offset_account_id": w.bank},
        )
        assert resp.status_code == 201, resp.text
    run = w.admin.post("/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-01-31"})
    assert run.status_code == 201, run.text
    je_id = run.json()[0]["journal_entry_id"]

    b2_view = b2_user.get(f"/api/accounting/journal-entries/{je_id}")
    assert b2_view.status_code == 200, b2_view.text
    b2_je = b2_view.json()
    assert {ln["branch_id"] for ln in b2_je["lines"]} == {w.b2}
    assert b2_je["hidden_lines_count"] == 2
    assert Decimal(b2_je["hidden_total"]) == Decimal("100.00")
    assert je_id in {e["id"] for e in b2_user.get(
        "/api/accounting/journal-entries", params={"source_type": "depreciation"}).json()}
    # ...but it cannot be acted on from B2 (header branch is the head office).
    assert w.admin.post(
        f"/api/accounting/journal-entries/{je_id}/reverse", headers=w.hdr(w.b2),
        json={"reason": "wrong branch"},
    ).status_code == 404

    ho_je = w.mgr.get(f"/api/accounting/journal-entries/{je_id}").json()
    assert {ln["branch_id"] for ln in ho_je["lines"]} == {w.b1}
    assert ho_je["hidden_lines_count"] == 2
    full = w.admin.get(f"/api/accounting/journal-entries/{je_id}", headers=ALL).json()
    assert len(full["lines"]) == 4 and full["hidden_lines_count"] == 0


# --------------------------------------------------------------------------- S5


def test_credit_limit_message_hides_exposure_from_branch_users(
    client: TestClient, db_session: Session, branch_rights: None
) -> None:
    _ = client
    w = World(db_session, credit_limit="150.00")
    w.invoice(w.b2, w.b2_loc, qty="4")  # 100 open AR on B2 (invisible to the B1 manager)
    draft = w.invoice(w.b1, w.b1_loc, post=False, qty="3")  # 75 more -> 175 > 150
    resp = w.mgr.post(f"/api/sales/invoices/{draft['id']}/post", json={})
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert "150.00" in detail and "175" not in detail and "AR balance" not in detail
    group = w.admin.post(
        f"/api/sales/invoices/{draft['id']}/post", headers=w.hdr(w.b1), json={}
    )
    assert group.status_code == 409 and "175" in group.json()["detail"]
