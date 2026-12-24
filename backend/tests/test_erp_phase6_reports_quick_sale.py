"""ERP Phase 6: Quick Sale (POS checkout) and financial / aging / analysis reports."""

from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.models.sales import SalesInvoice
from tests.conftest import make_user
from tests.test_erp_phase3_sales_ar_quotations import (
    _acc_id,
    _assert_all_reconciled,
    _create_customer,
    _make_role_client,
    _seed_opening_stock,
)


def _d(v: str | None) -> Decimal:
    return Decimal(v or "0")


def test_quick_sale_and_financial_reports(client: TestClient, db_session: Session) -> None:
    _ = client
    make_user(db_session, username="r6_admin", role=UserRole.ADMIN)
    make_user(db_session, username="r6_mgr", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="r6_view", role=UserRole.VIEWER)
    admin_c = _make_role_client("r6_admin")
    mgr_c = _make_role_client("r6_mgr")
    view_c = _make_role_client("r6_view")
    today = date.today()

    item, loc_id = _seed_opening_stock(
        admin_c, db_session, sku="R6-DEV", name="Report Device", qty="10",
        unit_cost="40", selling_price="100",
    )
    cust = _create_customer(admin_c, name="Aging Buyer")
    cash_id = _acc_id(db_session, "1000")

    def inv_count() -> int:
        return int(db_session.scalar(select(func.count(SalesInvoice.id))) or 0)

    # ---------------------------------------------------------------- quick sale
    sale = {
        "location_id": loc_id,
        "payment_method": "cash",
        "amount_tendered": "250",
        "lines": [{"item_id": item["id"], "quantity": "2", "unit_price": "100"}],
    }
    assert mgr_c.post("/api/sales/quick-sale", json=sale).status_code == 403
    short = admin_c.post("/api/sales/quick-sale", json={**sale, "amount_tendered": "150"})
    assert short.status_code == 422, short.text
    assert inv_count() == 0  # atomic: no orphan invoice left behind

    qs = admin_c.post("/api/sales/quick-sale", json=sale, headers={"Idempotency-Key": "qs-1"})
    assert qs.status_code == 201, qs.text
    q = qs.json()
    assert q["invoice"]["status"] == "paid"
    assert q["invoice"]["customer_name"] == "Walk-in Customer"
    assert _d(q["change_due"]) == Decimal("50")
    assert q["payment"]["deposit_account_id"] == cash_id
    again = admin_c.post("/api/sales/quick-sale", json=sale, headers={"Idempotency-Key": "qs-1"})
    assert again.status_code == 201 and again.json()["invoice"]["id"] == q["invoice"]["id"]
    assert inv_count() == 1
    # second walk-in sale reuses the same walk-in customer
    qs2 = admin_c.post("/api/sales/quick-sale", json={**sale, "amount_tendered": None})
    assert qs2.status_code == 201, qs2.text
    assert qs2.json()["invoice"]["customer_id"] == q["invoice"]["customer_id"]

    # ------------------------------------------------- open AR, AP and an expense
    inv = admin_c.post(
        "/api/sales/invoices",
        json={
            "customer_id": cust["id"], "location_id": loc_id, "post_immediately": True,
            "invoice_date": today.isoformat(), "due_date": today.isoformat(),
            "lines": [{"item_id": item["id"], "quantity": "3", "unit_price": "100"}],
        },
    )
    assert inv.status_code == 201, inv.text
    vendor = admin_c.post(
        "/api/recipients",
        json={"recipient_type": "vendor", "name": "Hosting Vendor", "payment_terms_days": 30},
    )
    assert vendor.status_code == 201, vendor.text
    bill = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor.json()["id"], "post_immediately": True,
            "lines": [{"account_id": _acc_id(db_session, "6000"), "description": "Hosting",
                       "quantity": "1", "unit_price": "70"}],
        },
    )
    assert bill.status_code == 201, bill.text
    wd = admin_c.post(
        "/api/banking/transactions",
        json={"transaction_type": "withdrawal", "bank_account_id": _acc_id(db_session, "1010"),
              "offset_account_id": _acc_id(db_session, "6100"), "amount": "50"},
    )
    assert wd.status_code == 201, wd.text

    # -------------------------------------------------------------------- P&L
    assert view_c.get("/api/reports/profit-and-loss").status_code == 403
    pl = mgr_c.get("/api/reports/profit-and-loss",
                   params={"start_date": date(today.year, 1, 1).isoformat(),
                           "end_date": today.isoformat()})
    assert pl.status_code == 200, pl.text
    p = pl.json()
    assert _d(p["total_income"]) == Decimal("700")  # 2 + 2 + 3 units at 100
    assert _d(p["total_cogs"]) == Decimal("280")  # 7 units at 40
    assert _d(p["gross_profit"]) == Decimal("420")
    assert _d(p["total_expenses"]) == Decimal("120")  # 70 hosting + 50 bank charges
    assert _d(p["net_income"]) == Decimal("300")
    bad = admin_c.get("/api/reports/profit-and-loss",
                      params={"start_date": "2030-01-02", "end_date": "2030-01-01"})
    assert bad.status_code == 422

    # ------------------------------------------------- balance sheet & trial balance
    bs = admin_c.get("/api/reports/balance-sheet").json()
    assert bs["is_balanced"] is True, bs
    equity = {ln["name"]: _d(ln["amount"]) for s in bs["sections"] if s["key"] == "equity"
              for ln in s["lines"]}
    assert equity["Net Income (current year)"] == Decimal("300")
    assert _d(bs["total_assets"]) == _d(bs["total_liabilities_and_equity"])
    tb = admin_c.get("/api/reports/trial-balance").json()
    assert tb["is_balanced"] is True
    assert _d(tb["total_debit"]) > 0

    # -------------------------------------------------------------- account ledger
    led = admin_c.get("/api/reports/account-ledger", params={"account_id": cash_id}).json()
    assert _d(led["closing_balance"]) == Decimal("400")
    assert len(led["lines"]) == 2

    # ------------------------------------------------------------------- aging
    ar = admin_c.get("/api/reports/ar-aging",
                     params={"as_of": (today + timedelta(days=40)).isoformat()}).json()
    assert ar["ties_to_gl"] is True, ar
    buyer = next(r for r in ar["rows"] if r["party_name"] == "Aging Buyer")
    assert _d(buyer["days_31_60"]) == Decimal("300")
    assert _d(ar["totals"]["total"]) == Decimal("300")  # walk-in sales are fully paid
    ap = admin_c.get("/api/reports/ap-aging").json()
    assert ap["ties_to_gl"] is True, ap
    assert _d(ap["totals"]["current"]) == Decimal("70")
    # AP data is cost-bearing (phase 29): viewer no longer holds payables:read.
    assert view_c.get("/api/reports/ap-aging").status_code == 403

    # --------------------------------------------------------- sales & purchases
    by_cust = {r["customer_name"]: r for r in admin_c.get("/api/reports/sales-by-customer").json()}
    assert _d(by_cust["Aging Buyer"]["net_sales"]) == Decimal("300")
    assert _d(by_cust["Aging Buyer"]["gross_profit"]) == Decimal("180")
    assert _d(by_cust["Walk-in Customer"]["net_sales"]) == Decimal("400")
    by_item = admin_c.get("/api/reports/sales-by-item").json()
    assert len(by_item) == 1
    assert _d(by_item[0]["quantity_sold"]) == Decimal("7")
    assert _d(by_item[0]["margin_percent"]) == Decimal("60.00")
    pv = admin_c.get("/api/reports/purchases-by-vendor").json()
    assert _d(pv[0]["bills_total"]) == Decimal("70") and _d(pv[0]["open_balance"]) == Decimal("70")

    csv = admin_c.get("/api/reports/profit-and-loss", params={"export": "csv"})
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert "Net Income" in csv.text

    _assert_all_reconciled(admin_c)
