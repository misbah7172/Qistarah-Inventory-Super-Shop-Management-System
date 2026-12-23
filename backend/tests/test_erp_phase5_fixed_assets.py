"""ERP Phase 5c: fixed asset register, depreciation runs, reversal, disposal and void."""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.models.accounting import JournalEntry
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import make_user
from tests.test_erp_phase2_purchasing_ap_expenses import (
    _assert_all_reconciled,
    _make_role_client,
)


def _accounts_by_code(c: TestClient) -> dict[str, dict]:
    resp = c.get("/api/accounting/accounts")
    assert resp.status_code == 200, resp.text
    return {a["code"]: a for a in resp.json()}


def _d(v: str | None) -> Decimal:
    return Decimal(v or "0")


def test_fixed_assets_depreciation_disposal_and_void(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    make_user(db_session, username="fa_admin", role=UserRole.ADMIN)
    make_user(db_session, username="fa_mgr", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="fa_view", role=UserRole.VIEWER)
    admin_c = _make_role_client("fa_admin")
    mgr_c = _make_role_client("fa_mgr")
    view_c = _make_role_client("fa_view")
    acc = _accounts_by_code(admin_c)
    y = date.today().year

    # --- permissions
    assert mgr_c.get("/api/fixed-assets").status_code == 200
    assert view_c.get("/api/fixed-assets").status_code == 403
    assert mgr_c.post(
        "/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-01-31"}
    ).status_code == 403

    def create(**body):  # type: ignore[no-untyped-def]
        return admin_c.post("/api/fixed-assets", json=body)

    # --- validation: AP is a control account; salvage must be below cost
    assert create(name="Bad", acquisition_date=f"{y}-01-10", cost="100",
                  useful_life_months=12,
                  acquisition_offset_account_id=acc["2000"]["id"]).status_code == 422
    assert create(name="Bad", acquisition_date=f"{y}-01-10", cost="100", salvage_value="100",
                  useful_life_months=12,
                  acquisition_offset_account_id=acc["1010"]["id"]).status_code == 422
    assert create(name="Bad", acquisition_date=f"{y}-01-10", cost="100", useful_life_months=12,
                  asset_account_id=acc["6000"]["id"],
                  acquisition_offset_account_id=acc["1010"]["id"]).status_code == 422

    # A: bought from the bank, 3,600 over 36 months = 100 / month (idempotent create)
    body_a = {
        "name": "Delivery van", "acquisition_date": f"{y}-01-10", "cost": "3600",
        "useful_life_months": 36, "acquisition_offset_account_id": acc["1010"]["id"],
    }
    ra = admin_c.post("/api/fixed-assets", json=body_a, headers={"Idempotency-Key": "fa-a-1"})
    assert ra.status_code == 201, ra.text
    ra2 = admin_c.post("/api/fixed-assets", json=body_a, headers={"Idempotency-Key": "fa-a-1"})
    assert ra2.status_code == 201 and ra2.json()["id"] == ra.json()["id"]
    a = ra.json()
    assert a["asset_number"].startswith("QST-FA")
    assert _d(a["monthly_depreciation"]) == Decimal("100")
    assert a["acquisition_journal_entry_id"] is not None
    assert len(admin_c.get("/api/fixed-assets").json()) == 1

    # B: already in the GL (no journal), 1,000 - 100 salvage over 3 months = 300 / month
    rb = create(name="Laptop", acquisition_date=f"{y}-01-05", cost="1000", salvage_value="100",
                useful_life_months=3, acquisition_mode="already_recorded")
    assert rb.status_code == 201, rb.text
    b = rb.json()
    assert b["acquisition_journal_entry_id"] is None

    # C: imported, 1,200 over 12 months with 600 already depreciated through January
    rc = create(name="Racking", acquisition_date=f"{y}-01-01", cost="1200",
                useful_life_months=12, opening_accumulated_depreciation="600",
                opening_depreciated_through=f"{y}-01-31",
                acquisition_offset_account_id=acc["3000"]["id"])
    assert rc.status_code == 201, rc.text
    c = rc.json()
    assert _d(c["book_value"]) == Decimal("600")

    sched = admin_c.get(f"/api/fixed-assets/{c['id']}/schedule").json()
    assert sum(_d(s["amount"]) for s in sched) == Decimal("1200")
    assert _d(sched[-1]["book_value"]) == Decimal("0")
    assert sched[-1]["period_end"] == f"{y}-12-31"

    # --- preview & run through March: three monthly runs (Jan: A+B, Feb/Mar: A+B+C)
    pv = admin_c.get("/api/fixed-assets/depreciation/preview",
                     params={"period_end": f"{y}-03-15"}).json()
    assert pv["period_end"] == f"{y}-03-31"
    assert len(pv["lines"]) == 8
    run = admin_c.post("/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-03-31"})
    assert run.status_code == 201, run.text
    runs = run.json()
    assert [r["period_end"] for r in runs] == [f"{y}-01-31", f"{y}-02-28" if y % 4 else
                                               f"{y}-02-29", f"{y}-03-31"]
    assert [r["asset_count"] for r in runs] == [2, 3, 3]
    assert sum(_d(r["total_amount"]) for r in runs) == _d(pv["total_amount"])
    again = admin_c.post("/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-03-31"})
    assert again.status_code == 422

    b_now = admin_c.get(f"/api/fixed-assets/{b['id']}").json()
    assert b_now["status"] == "fully_depreciated"
    assert _d(b_now["accumulated_depreciation"]) == Decimal("900")
    assert _d(admin_c.get(f"/api/fixed-assets/{a['id']}").json()["accumulated_depreciation"]) \
        == Decimal("300")

    # --- reversal: only the latest month per asset
    feb_run, mar_run = runs[1], runs[2]
    assert admin_c.post(f"/api/fixed-assets/depreciation/runs/{feb_run['id']}/reverse",
                        json={"reason": "wrong"}).status_code == 409
    rev = admin_c.post(f"/api/fixed-assets/depreciation/runs/{mar_run['id']}/reverse",
                       json={"reason": "re-run"})
    assert rev.status_code == 200, rev.text
    assert rev.json()["status"] == "reversed"
    b_now = admin_c.get(f"/api/fixed-assets/{b['id']}").json()
    assert b_now["status"] == "active"
    assert _d(b_now["accumulated_depreciation"]) == Decimal("600")
    assert b_now["depreciated_through"] == feb_run["period_end"]
    orig = db_session.scalar(
        select(JournalEntry).where(JournalEntry.id == mar_run["journal_entry_id"])
    )
    assert orig is not None
    db_session.refresh(orig)
    assert orig.status == "reversed"
    rerun = admin_c.post("/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-03-31"})
    assert rerun.status_code == 201, rerun.text
    assert len(rerun.json()) == 1

    # --- disposal: must be depreciated through the month before disposal
    assert admin_c.post(f"/api/fixed-assets/{a['id']}/dispose", json={
        "disposal_date": f"{y}-05-15", "proceeds": "3000",
        "proceeds_account_id": acc["1010"]["id"],
    }).status_code == 409
    assert admin_c.post(f"/api/fixed-assets/{a['id']}/dispose", json={
        "disposal_date": f"{y}-04-15", "proceeds": "3000",
    }).status_code == 422  # proceeds account required
    disp = admin_c.post(f"/api/fixed-assets/{a['id']}/dispose", json={
        "disposal_date": f"{y}-04-15", "proceeds": "3000",
        "proceeds_account_id": acc["1010"]["id"], "notes": "sold",
    })
    assert disp.status_code == 200, disp.text
    d = disp.json()
    assert d["status"] == "disposed"
    assert _d(d["disposal_gain_loss"]) == Decimal("-300")  # 3000 + 300 - 3600
    # disposed asset's depreciation is final; latest run including A cannot be reversed
    assert admin_c.post(
        f"/api/fixed-assets/depreciation/runs/{rerun.json()[0]['id']}/reverse",
        json={"reason": "nope"},
    ).status_code == 409
    preview_after = admin_c.get("/api/fixed-assets/depreciation/preview",
                                params={"period_end": f"{y}-04-30"}).json()
    assert {ln["asset_id"] for ln in preview_after["lines"]} == {c["id"]}

    undo = admin_c.post(f"/api/fixed-assets/{a['id']}/undo-disposal", json={"reason": "typo"})
    assert undo.status_code == 200, undo.text
    assert undo.json()["status"] == "active"
    assert undo.json()["disposal_journal_entry_id"] is None

    # --- void: blocked with depreciation, allowed otherwise (acquisition journal reversed)
    assert admin_c.post(f"/api/fixed-assets/{b['id']}/void",
                        json={"reason": "mistake"}).status_code == 409
    rd = create(name="Printer", acquisition_date=f"{y}-03-01", cost="250",
                useful_life_months=24, acquisition_offset_account_id=acc["1010"]["id"])
    assert rd.status_code == 201, rd.text
    voided = admin_c.post(f"/api/fixed-assets/{rd.json()['id']}/void",
                          json={"reason": "duplicate"})
    assert voided.status_code == 200, voided.text
    assert voided.json()["status"] == "voided"
    assert admin_c.post(f"/api/fixed-assets/{rd.json()['id']}/void",
                        json={"reason": "again"}).status_code == 409

    # --- descriptive edit only
    upd = admin_c.patch(f"/api/fixed-assets/{c['id']}", json={"tag_number": "TAG-9"})
    assert upd.status_code == 200 and upd.json()["tag_number"] == "TAG-9"
    assert mgr_c.patch(f"/api/fixed-assets/{c['id']}", json={"name": "Nope"}).status_code == 403

    _assert_all_reconciled(admin_c)
