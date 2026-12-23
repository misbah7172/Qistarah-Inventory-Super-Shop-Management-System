"""Phase 1 part 2d: banking, recurring templates, fixed assets, opening import and reports are
branch-aware. Out-of-scope ids are 404, journals post on the document branch, reports filter
by branch (balance sheet consolidated only) and every reconciliation stays clean."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.domain.permissions import ROLE_PERMISSIONS
from app.models.accounting import JournalEntry, JournalLine
from app.models.banking import BankTransaction
from app.models.fixed_assets import FixedAsset
from app.models.payables import VendorBill
from tests.test_phase1_branch_sales import World, _acc_id

ZERO = Decimal("0")


@pytest.fixture
def branch_finance(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the (non-group) B1 manager the finance rights of this slice, so branch checks and
    not missing permissions decide the outcome of their requests."""
    perms = ROLE_PERMISSIONS[UserRole.INVENTORY_MANAGER] | {
        "sales:post",
        "payables:post",
        "banking:write",
        "banking:reconcile",
        "recurring:write",
        "fixed_assets:write",
        "fixed_assets:depreciate",
        "opening:import",
    }
    monkeypatch.setitem(ROLE_PERMISSIONS, UserRole.INVENTORY_MANAGER, perms)


ALL = {"X-Branch-Id": "all"}


def _assert_all_reconciled(admin: TestClient) -> None:
    gl = admin.get("/api/accounting/reconcile", headers=ALL).json()
    assert gl["is_balanced"] is True, gl
    assert gl["accounts_reconciled"] is True, gl
    assert Decimal(gl["inventory_gl_variance"]) == ZERO, gl
    ar = admin.get("/api/sales/reconcile", headers=ALL).json()
    assert ar["is_ar_reconciled"] is True and ar["is_sni_reconciled"] is True, ar
    ap = admin.get("/api/payables/reconcile", headers=ALL).json()
    assert ap["is_ap_reconciled"] is True and ap["is_grni_reconciled"] is True, ap
    assert ap["is_advances_reconciled"] is True, ap
    inv = admin.get("/api/inventory/reconcile", headers=ALL).json()
    assert inv["is_reconciled"] is True, inv
    xfr = admin.get("/api/transfers/reconcile", headers=ALL).json()
    assert xfr["is_reconciled"] is True, xfr
    assert Decimal(xfr["interbranch_clearing_total"]) == ZERO, xfr


def _je_branch(db: Session, je_id: str | None) -> str:
    db.expire_all()
    je = db.get(JournalEntry, je_id)
    assert je is not None
    assert {str(ln.branch_id) for ln in je.lines} == {str(je.branch_id)}, je.entry_number
    return str(je.branch_id)


def _deposit(client: TestClient, w: World, branch: str | None, amount: str, offset: str,
             kind: str = "deposit") -> dict:
    resp = client.post(
        "/api/banking/transactions",
        headers=w.hdr(branch) if branch else {},
        json={
            "transaction_type": kind,
            "bank_account_id": w.bank,
            "offset_account_id": offset,
            "amount": amount,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_bank_transactions_scoped_and_reconciliation_company_wide(
    client: TestClient, db_session: Session, branch_finance: None
) -> None:
    w = World(db_session)
    sales_acc = _acc_id(db_session, "4000")
    cash = _acc_id(db_session, "1000")

    b2_dep = _deposit(w.admin, w, w.b2, "300.00", sales_acc)
    assert b2_dep["branch_id"] == w.b2 and b2_dep["branch_code"] == "B2"
    assert _je_branch(db_session, b2_dep["journal_entry_id"]) == w.b2
    b1_dep = _deposit(w.mgr, w, None, "100.00", sales_acc)  # default branch = B1
    assert b1_dep["branch_id"] == w.b1
    # A transfer between two (shared) bank accounts stays on one branch.
    tr = w.mgr.post(
        "/api/banking/transactions",
        json={"transaction_type": "transfer", "bank_account_id": w.bank,
              "to_bank_account_id": cash, "amount": "20.00"},
    )
    assert tr.status_code == 201, tr.text
    assert _je_branch(db_session, tr.json()["journal_entry_id"]) == w.b1
    assert w.admin.post(
        "/api/banking/transactions", headers=ALL,
        json={"transaction_type": "deposit", "bank_account_id": w.bank,
              "offset_account_id": sales_acc, "amount": "1"},
    ).status_code == 422

    # B1-only user: B2 transactions are invisible (404), lists and balances cover B1 only.
    assert w.mgr.get(f"/api/banking/transactions/{b2_dep['id']}").status_code == 404
    assert w.mgr.post(
        f"/api/banking/transactions/{b2_dep['id']}/reverse", json={"reason": "wrong branch"}
    ).status_code == 404
    assert {t["id"] for t in w.mgr.get("/api/banking/transactions").json()} == {
        b1_dep["id"], tr.json()["id"]
    }
    reg = w.mgr.get(f"/api/banking/accounts/{w.bank}/register").json()
    assert Decimal(reg["closing_balance"]) == Decimal("80.00")
    reg_all = w.admin.get(f"/api/banking/accounts/{w.bank}/register", headers=ALL).json()
    assert Decimal(reg_all["closing_balance"]) == Decimal("380.00")
    # Single-branch view: the scope's net activity on the shared account, labelled as such;
    # company-wide reconciliation fields are hidden.
    accounts = {a["id"]: a for a in w.mgr.get("/api/banking/accounts").json()}
    assert Decimal(accounts[w.bank]["gl_balance"]) == Decimal("80.00")
    assert accounts[w.bank]["balance_scope"] == "branch_activity"
    assert accounts[w.bank]["in_progress_reconciliation_id"] is None

    # Reconciliation is company-wide (v1): branches:all required, one session per account,
    # candidate lines from every branch carry their branch code.
    today = date.today().isoformat()
    start_body = {"bank_account_id": w.bank, "statement_date": today,
                  "statement_ending_balance": "380.00"}
    assert w.mgr.post("/api/banking/reconciliations", json=start_body).status_code == 403
    assert w.mgr.get("/api/banking/reconciliations").status_code == 403
    rec = w.admin.post("/api/banking/reconciliations", headers=w.hdr(w.b2), json=start_body)
    assert rec.status_code == 201, rec.text
    rec_d = rec.json()
    assert rec_d["branch_id"] == w.b1  # head office stamp (metadata)
    assert sorted(ln["branch_code"] for ln in rec_d["lines"]) == ["B2", "HO", "HO"]
    line_branches = {
        str(jl.id): str(jl.branch_id)
        for jl in db_session.scalars(select(JournalLine)).all()
    }
    assert {line_branches[ln["journal_line_id"]] for ln in rec_d["lines"]} == {w.b1, w.b2}
    # One in progress per account, whatever branch is active.
    assert w.admin.post(
        "/api/banking/reconciliations", headers=w.hdr(w.b1), json=start_body
    ).status_code == 409

    rec_id = rec_d["id"]
    line_ids = sorted(ln["journal_line_id"] for ln in rec_d["lines"])
    assert w.mgr.get(f"/api/banking/reconciliations/{rec_id}").status_code == 403
    assert w.mgr.put(
        f"/api/banking/reconciliations/{rec_id}/lines",
        json={"journal_line_ids": line_ids, "cleared": True},
    ).status_code == 403
    assert w.mgr.post(f"/api/banking/reconciliations/{rec_id}/complete").status_code == 403
    assert w.mgr.post(
        f"/api/banking/reconciliations/{rec_id}/void", json={"reason": "not mine"}
    ).status_code == 403
    done = w.admin.put(
        f"/api/banking/reconciliations/{rec_id}/lines", headers=w.hdr(w.b2),
        json={"journal_line_ids": line_ids, "cleared": True},
    )
    assert done.status_code == 200, done.text
    assert Decimal(done.json()["difference"]) == ZERO
    assert w.admin.post(
        f"/api/banking/reconciliations/{rec_id}/complete", headers=ALL
    ).status_code == 200
    company = {a["id"]: a for a in w.admin.get("/api/banking/accounts", headers=ALL).json()}
    assert company[w.bank]["balance_scope"] == "company"
    assert Decimal(company[w.bank]["gl_balance"]) == Decimal("380.00")
    assert Decimal(company[w.bank]["last_reconciled_balance"]) == Decimal("380.00")
    _assert_all_reconciled(w.admin)


def test_recurring_templates_and_fixed_assets_are_branch_scoped(
    client: TestClient, db_session: Session, branch_finance: None
) -> None:
    w = World(db_session)
    y = date.today().year
    rent = _acc_id(db_session, "6000")
    body = {
        "name": "B2 shop rent",
        "template_type": "vendor_bill",
        "frequency": "monthly",
        "start_date": date.today().isoformat(),
        "max_occurrences": 1,
        "due_in_days": 10,
        "payload": {
            "vendor_id": w.vendor_id,
            "lines": [{"account_id": rent, "description": "Rent", "quantity": "1",
                       "unit_price": "500.00"}],
        },
    }
    assert w.admin.post("/api/recurring/templates", json=body, headers=ALL).status_code == 422
    tmpl = w.admin.post("/api/recurring/templates", json=body, headers=w.hdr(w.b2))
    assert tmpl.status_code == 201, tmpl.text
    tid = tmpl.json()["id"]
    assert tmpl.json()["branch_id"] == w.b2
    assert w.mgr.get(f"/api/recurring/templates/{tid}").status_code == 404
    assert w.mgr.patch(f"/api/recurring/templates/{tid}", json={"notes": "x"}).status_code == 404
    assert w.mgr.delete(f"/api/recurring/templates/{tid}").status_code == 404
    assert w.mgr.get("/api/recurring/templates").json() == []
    # The B1 user's run-due ignores B2 templates; B2's run creates the draft bill on B2.
    assert w.mgr.post("/api/recurring/run-due", json={}).json()["generated"] == []
    assert w.mgr.post("/api/recurring/run-due", json={"template_id": tid}).status_code == 404
    run = w.admin.post("/api/recurring/run-due", json={}, headers=w.hdr(w.b2))
    assert run.status_code == 200, run.text
    generated = run.json()["generated"]
    assert len(generated) == 1 and generated[0]["branch_id"] == w.b2
    bill = db_session.get(VendorBill, generated[0]["document_id"])
    assert bill is not None and str(bill.branch_id) == w.b2 and bill.status == "draft"
    assert w.mgr.get("/api/recurring/runs").json() == []

    # Fixed assets: asset branch = active branch, acquisition journal on it.
    bank = w.bank

    def asset(client: TestClient, hdr: dict, name: str, cost: str) -> dict:
        resp = client.post(
            "/api/fixed-assets", headers=hdr,
            json={"name": name, "acquisition_date": f"{y}-01-10", "cost": cost,
                  "useful_life_months": 12, "acquisition_offset_account_id": bank},
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    a2 = asset(w.admin, w.hdr(w.b2), "B2 delivery bike", "1200")
    a1 = asset(w.mgr, {}, "B1 shelving", "600")
    assert a2["branch_id"] == w.b2 and a1["branch_id"] == w.b1
    assert _je_branch(db_session, a2["acquisition_journal_entry_id"]) == w.b2
    assert _je_branch(db_session, a1["acquisition_journal_entry_id"]) == w.b1
    assert w.mgr.post(
        "/api/fixed-assets", json={"name": "Bad", "acquisition_date": f"{y}-01-10",
                                   "cost": "10", "useful_life_months": 12,
                                   "acquisition_offset_account_id": bank,
                                   "location_id": w.b2_loc},
    ).status_code == 404
    assert w.mgr.get(f"/api/fixed-assets/{a2['id']}").status_code == 404
    assert w.mgr.get(f"/api/fixed-assets/{a2['id']}/schedule").status_code == 404
    assert w.mgr.post(
        f"/api/fixed-assets/{a2['id']}/void", json={"reason": "not mine"}
    ).status_code == 404
    assert w.mgr.post(
        f"/api/fixed-assets/{a2['id']}/dispose", json={"disposal_date": f"{y}-01-20"}
    ).status_code == 404
    # A legacy asset without a branch counts as head office (B1 here).
    legacy = db_session.get(FixedAsset, a1["id"])
    assert legacy is not None
    legacy.branch_id = None
    db_session.commit()
    assert {a["id"] for a in w.mgr.get("/api/fixed-assets").json()} == {a1["id"]}
    assert w.mgr.get(f"/api/fixed-assets/{a1['id']}").json()["branch_id"] == w.b1

    # Depreciation run: company-wide, needs branches:all; header on head office, each line on
    # its asset's branch; a B1 user sees only the B1 share of the run.
    deny = w.mgr.post("/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-01-31"})
    assert deny.status_code == 403, deny.text
    runs = w.admin.post("/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-01-31"})
    assert runs.status_code == 201, runs.text
    run_d = runs.json()[0]
    assert Decimal(run_d["total_amount"]) == Decimal("150.00")
    db_session.expire_all()
    je = db_session.get(JournalEntry, run_d["journal_entry_id"])
    assert je is not None and str(je.branch_id) == w.b1
    per_branch: dict[str, Decimal] = {}
    for ln in je.lines:
        per_branch[str(ln.branch_id)] = per_branch.get(str(ln.branch_id), ZERO) + ln.debit
    assert per_branch == {w.b1: Decimal("50.00"), w.b2: Decimal("100.00")}
    mgr_runs = w.mgr.get("/api/fixed-assets/depreciation/runs").json()
    assert len(mgr_runs) == 1
    assert Decimal(mgr_runs[0]["total_amount"]) == Decimal("50.00")
    assert mgr_runs[0]["asset_count"] == 1
    assert w.mgr.post(
        f"/api/fixed-assets/depreciation/runs/{run_d['id']}/reverse", json={"reason": "redo"}
    ).status_code == 403
    _assert_all_reconciled(w.admin)


def test_financial_and_operational_reports_per_branch(
    client: TestClient, db_session: Session, branch_finance: None
) -> None:
    w = World(db_session)
    rent = _acc_id(db_session, "6000")
    w.invoice(w.b1, w.b1_loc, qty="2")  # 50 revenue, 20 COGS on B1
    w.invoice(w.b2, w.b2_loc, qty="4")  # 100 revenue, 40 COGS on B2
    bill = w.admin.post(
        "/api/payables/bills", headers=w.hdr(w.b2),
        json={"vendor_id": w.vendor_id, "post_immediately": True,
              "lines": [{"account_id": rent, "description": "Shop rent", "quantity": "1",
                         "unit_price": "30.00"}]},
    )
    assert bill.status_code == 201, bill.text
    # Inter-branch transfer B1 -> B2 of 3 pots @ 10 (receipt posts through clearing 1495).
    xfr = w.admin.post(
        "/api/transfers", headers=w.hdr(w.b1),
        json={"source_location_id": w.b1_loc, "dest_location_id": w.b2_loc,
              "dispatch_immediately": True,
              "lines": [{"item_id": w.item_id, "quantity": "3"}]},
    )
    assert xfr.status_code == 201, xfr.text
    xfr_d = xfr.json()
    rcv = w.admin.post(
        f"/api/transfers/{xfr_d['id']}/receive", headers=w.hdr(w.b2),
        json={"lines": [{"transfer_line_id": xfr_d["lines"][0]["id"], "quantity_received": "3"}]},
    )
    assert rcv.status_code == 200, rcv.text

    def get(path: str, hdr: dict) -> dict:
        resp = w.admin.get(path, headers=hdr)
        assert resp.status_code == 200, (path, resp.text)
        return resp.json()

    h1, h2 = w.hdr(w.b1), w.hdr(w.b2)
    pl1, pl2 = get("/api/reports/profit-and-loss", h1), get("/api/reports/profit-and-loss", h2)
    pl_all = get("/api/reports/profit-and-loss", ALL)
    assert Decimal(pl1["total_income"]) == Decimal("50.00")
    assert Decimal(pl1["total_cogs"]) == Decimal("20.00")
    assert Decimal(pl1["total_expenses"]) == ZERO  # B2 rent excluded
    assert Decimal(pl2["total_income"]) == Decimal("100.00")
    assert Decimal(pl2["total_expenses"]) == Decimal("30.00")
    assert Decimal(pl_all["net_income"]) == Decimal(pl1["net_income"]) + Decimal(
        pl2["net_income"]
    )
    assert pl1["branch_scope"]["mode"] == "branch"
    assert pl1["branch_scope"]["branch_ids"] == [w.b1]
    assert pl_all["branch_scope"]["mode"] == "all"

    clearing = _acc_id(db_session, "1495")
    for hdr, expected in ((h1, Decimal("30.00")), (h2, Decimal("-30.00"))):
        tb = get("/api/reports/trial-balance", hdr)
        assert tb["is_balanced"] is True, tb
        line = next(ln for ln in tb["lines"] if ln["account_id"] == clearing)
        assert Decimal(line["debit"]) - Decimal(line["credit"]) == expected
    tb_all = get("/api/reports/trial-balance", ALL)
    assert tb_all["is_balanced"] is True
    assert clearing not in {ln["account_id"] for ln in tb_all["lines"]}

    ledger = get(f"/api/reports/account-ledger?account_id={_acc_id(db_session, '4000')}", h1)
    assert Decimal(ledger["closing_balance"]) == Decimal("50.00")

    ar1, ar2 = get("/api/reports/ar-aging", h1), get("/api/reports/ar-aging", h2)
    ar_all = get("/api/reports/ar-aging", ALL)
    assert Decimal(ar1["totals"]["total"]) == Decimal("50.00") and ar1["ties_to_gl"] is True
    assert Decimal(ar2["totals"]["total"]) == Decimal("100.00") and ar2["ties_to_gl"] is True
    assert Decimal(ar_all["totals"]["total"]) == Decimal("150.00") and ar_all["ties_to_gl"]
    ap1, ap2 = get("/api/reports/ap-aging", h1), get("/api/reports/ap-aging", h2)
    assert Decimal(ap1["totals"]["total"]) == ZERO and ap1["ties_to_gl"] is True
    assert Decimal(ap2["totals"]["total"]) == Decimal("30.00") and ap2["ties_to_gl"] is True

    by_cust = w.admin.get("/api/reports/sales-by-customer", headers=h2)
    assert by_cust.headers["X-Branch-Scope"] == "B2"
    assert [Decimal(r["net_sales"]) for r in by_cust.json()] == [Decimal("100.00")]
    by_item = get("/api/reports/sales-by-item", h1)
    assert [Decimal(r["net_quantity"]) for r in by_item] == [Decimal("2")]
    assert get("/api/reports/purchases-by-vendor", h1) == []
    pv2 = get("/api/reports/purchases-by-vendor", h2)
    assert [Decimal(r["bills_total"]) for r in pv2] == [Decimal("30.00")]

    # Balance sheet: consolidated only (multi-branch company).
    assert w.admin.get("/api/reports/balance-sheet", headers=h1).status_code == 422
    assert w.mgr.get("/api/reports/balance-sheet").status_code == 422
    assert w.mgr.get("/api/reports/balance-sheet", headers=ALL).status_code == 403
    bs = get("/api/reports/balance-sheet", ALL)
    assert bs["is_balanced"] is True and bs["branch_scope"]["mode"] == "all"

    # Operational stock reports follow the location branch: 20 - 2 - 3 on B1, 20 - 4 + 3 on B2.
    loose1 = w.admin.get("/api/reports/loose-stock", headers=h1)
    assert loose1.headers["X-Branch-Scope"] != "all"
    assert [Decimal(r["on_hand"]) for r in loose1.json()] == [Decimal("15")]
    assert [Decimal(r["on_hand"]) for r in get("/api/reports/loose-stock", h2)] == [
        Decimal("19")
    ]
    wh2 = get("/api/reports/warehouse-valuation", h2)
    assert {r["warehouse_code"] for r in wh2} == {"B2WH"}
    assert w.mgr.get("/api/reports/warehouse-valuation").json()[0]["warehouse_code"] != "B2WH"
    assert len(get("/api/reports/purchase-orders", h2)) == 1
    assert w.admin.get("/api/reports/valuation", headers=ALL).headers["X-Branch-Scope"] == "all"
    _assert_all_reconciled(w.admin)


def test_opening_import_requires_locations_in_scope(
    client: TestClient, db_session: Session, branch_finance: None
) -> None:
    w = World(db_session)
    csv_b2 = (
        "sku,warehouse_code,quantity,unit_cost,serial_numbers,notes\n"
        "POT-01,B2WH,5,10.00,,Opening B2\n"
    )
    body = {"csv_content": csv_b2, "file_name": "o.csv", "as_of_date": date.today().isoformat()}
    # B1-only user: a B2 location does not exist for them (404).
    assert w.mgr.post("/api/setup/import/opening-stock", json=body).status_code == 404
    # Group user with B1 active: the location belongs to another accessible branch (422).
    assert w.admin.post(
        "/api/setup/import/opening-stock", json=body, headers=w.hdr(w.b1)
    ).status_code == 422
    ok = w.admin.post("/api/setup/import/opening-stock", json=body, headers=w.hdr(w.b2))
    assert ok.status_code == 201, ok.text
    assert _je_branch(db_session, ok.json()["journal_entry_id"]) == w.b2
    # A row without a warehouse code uses the active branch's default location.
    no_code = w.mgr.post(
        "/api/setup/import/opening-stock",
        json={**body, "csv_content": "sku,quantity,unit_cost\nPOT-01,1,10.00\n"},
    )
    assert no_code.status_code == 201, no_code.text
    assert _je_branch(db_session, no_code.json()["journal_entry_id"]) == w.b1

    gl_body = {
        "as_of_date": date.today().isoformat(),
        "auto_balance_opening_equity": True,
        "rows": [{"account_code": "1000", "debit": "40.00", "credit": "0"}],
    }
    assert w.admin.post(
        "/api/setup/import/opening-balances", json=gl_body, headers=ALL
    ).status_code == 422
    gl = w.admin.post("/api/setup/import/opening-balances", json=gl_body, headers=w.hdr(w.b2))
    assert gl.status_code == 201, gl.text
    assert _je_branch(db_session, gl.json()["journal_entry_id"]) == w.b2
    batches = {b["batch_code"] for b in w.mgr.get("/api/setup/imports").json()}
    assert ok.json()["batch_code"] not in batches
    assert no_code.json()["batch_code"] in batches
    txns = db_session.scalars(select(BankTransaction)).all()
    assert txns == []
    _assert_all_reconciled(w.admin)
