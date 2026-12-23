"""ERP Phase 5a: bank transactions, register and statement reconciliation."""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import make_user
from tests.test_erp_phase2_purchasing_ap_expenses import _make_role_client


def _accounts_by_code(c: TestClient) -> dict[str, dict]:
    resp = c.get("/api/accounting/accounts")
    assert resp.status_code == 200, resp.text
    return {a["code"]: a for a in resp.json()}


def test_bank_transactions_register_and_reconciliation(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    make_user(db_session, username="bk_admin", role=UserRole.ADMIN)
    make_user(db_session, username="bk_mgr", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="bk_view", role=UserRole.VIEWER)
    admin_c = _make_role_client("bk_admin")
    mgr_c = _make_role_client("bk_mgr")
    view_c = _make_role_client("bk_view")
    acc = _accounts_by_code(admin_c)
    bank, cash = acc["1010"]["id"], acc["1000"]["id"]
    today = date.today().isoformat()

    # --- permissions
    assert mgr_c.get("/api/banking/accounts").status_code == 200
    assert view_c.get("/api/banking/accounts").status_code == 403
    deny = mgr_c.post(
        "/api/banking/transactions",
        json={
            "transaction_type": "deposit",
            "bank_account_id": bank,
            "offset_account_id": acc["4000"]["id"],
            "amount": "5",
        },
    )
    assert deny.status_code == 403

    # --- validation
    def txn(**body):  # type: ignore[no-untyped-def]
        return admin_c.post("/api/banking/transactions", json=body)

    assert txn(transaction_type="deposit", bank_account_id=bank,
               offset_account_id=cash, amount="10").status_code == 422
    assert txn(transaction_type="deposit", bank_account_id=bank,
               offset_account_id=acc["2000"]["id"], amount="10").status_code == 422
    assert txn(transaction_type="transfer", bank_account_id=bank,
               to_bank_account_id=bank, amount="10").status_code == 422
    assert txn(transaction_type="deposit", bank_account_id=acc["6000"]["id"],
               offset_account_id=acc["4000"]["id"], amount="10").status_code == 422

    # --- postings
    dep = admin_c.post(
        "/api/banking/transactions",
        headers={"Idempotency-Key": "bk-dep-1"},
        json={
            "transaction_type": "deposit",
            "bank_account_id": bank,
            "offset_account_id": acc["4000"]["id"],
            "amount": "1000.00",
            "payee_name": "Walk-in customer",
            "transaction_date": today,
        },
    )
    assert dep.status_code == 201, dep.text
    dep_again = admin_c.post(
        "/api/banking/transactions",
        headers={"Idempotency-Key": "bk-dep-1"},
        json={
            "transaction_type": "deposit",
            "bank_account_id": bank,
            "offset_account_id": acc["4000"]["id"],
            "amount": "1000.00",
            "payee_name": "Walk-in customer",
            "transaction_date": today,
        },
    )
    assert dep_again.json()["id"] == dep.json()["id"]

    wd = txn(transaction_type="withdrawal", bank_account_id=bank,
             offset_account_id=acc["6100"]["id"], amount="100.00", memo="Monthly fee")
    assert wd.status_code == 201, wd.text
    tr = txn(transaction_type="transfer", bank_account_id=bank,
             to_bank_account_id=cash, amount="200.00")
    assert tr.status_code == 201, tr.text

    reg = admin_c.get(f"/api/banking/accounts/{bank}/register").json()
    assert Decimal(reg["closing_balance"]) == Decimal("700")
    assert [Decimal(ln["running_balance"]) for ln in reg["lines"]] == [
        Decimal("1000"), Decimal("900"), Decimal("700")
    ]
    assert all(ln["cleared_status"] == "uncleared" for ln in reg["lines"])
    cash_reg = admin_c.get(f"/api/banking/accounts/{cash}/register").json()
    assert Decimal(cash_reg["closing_balance"]) == Decimal("200")

    # --- reconciliation: statement shows deposit + fee, transfer not yet cleared
    rec = admin_c.post(
        "/api/banking/reconciliations",
        json={"bank_account_id": bank, "statement_date": today,
              "statement_ending_balance": "900.00"},
    )
    assert rec.status_code == 201, rec.text
    rec_id = rec.json()["id"]
    assert mgr_c.post(f"/api/banking/reconciliations/{rec_id}/complete").status_code == 403
    dup = admin_c.post(
        "/api/banking/reconciliations",
        json={"bank_account_id": bank, "statement_date": today,
              "statement_ending_balance": "1"},
    )
    assert dup.status_code == 409

    lines = {ln["payment"]: ln for ln in rec.json()["lines"]}
    assert len(rec.json()["lines"]) == 3
    early = admin_c.post(f"/api/banking/reconciliations/{rec_id}/complete")
    assert early.status_code == 409  # difference 900 still open

    to_clear = [
        ln["journal_line_id"]
        for ln in rec.json()["lines"]
        if Decimal(ln["deposit"]) == Decimal("1000") or Decimal(ln["payment"]) == Decimal("100")
    ]
    _ = lines
    upd = admin_c.put(
        f"/api/banking/reconciliations/{rec_id}/lines",
        json={"journal_line_ids": to_clear, "cleared": True},
    )
    assert upd.status_code == 200, upd.text
    assert Decimal(upd.json()["difference"]) == Decimal("0")
    done = admin_c.post(f"/api/banking/reconciliations/{rec_id}/complete")
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"

    summary = {a["id"]: a for a in admin_c.get("/api/banking/accounts").json()}[bank]
    assert Decimal(summary["last_reconciled_balance"]) == Decimal("900")
    assert summary["uncleared_count"] == 1

    # Cannot start a new statement on/before the reconciled date
    again = admin_c.post(
        "/api/banking/reconciliations",
        json={"bank_account_id": bank, "statement_date": today,
              "statement_ending_balance": "700"},
    )
    assert again.status_code == 422

    # Cleared transaction cannot be reversed; uncleared one can
    wd_rev = admin_c.post(
        f"/api/banking/transactions/{wd.json()['id']}/reverse", json={"reason": "Bank refunded"}
    )
    assert wd_rev.status_code == 409
    tr_rev = admin_c.post(
        f"/api/banking/transactions/{tr.json()['id']}/reverse", json={"reason": "Not done"}
    )
    assert tr_rev.status_code == 200, tr_rev.text
    assert tr_rev.json()["status"] == "reversed"
    reg2 = admin_c.get(f"/api/banking/accounts/{bank}/register").json()
    assert Decimal(reg2["closing_balance"]) == Decimal("900")
    assert {ln["cleared_status"] for ln in reg2["lines"]} == {"reconciled", "uncleared"}

    # Undo (void) the reconciliation, then the fee can be reversed
    void = admin_c.post(
        f"/api/banking/reconciliations/{rec_id}/void", json={"reason": "Wrong statement"}
    )
    assert void.status_code == 200, void.text
    assert void.json()["status"] == "voided"
    wd_rev2 = admin_c.post(
        f"/api/banking/transactions/{wd.json()['id']}/reverse", json={"reason": "Bank refunded"}
    )
    assert wd_rev2.status_code == 200, wd_rev2.text

    # Bank-transaction journals cannot be reversed from the GL screen
    gl_rev = admin_c.post(
        f"/api/accounting/journal-entries/{dep.json()['journal_entry_id']}/reverse",
        json={"reason": "Bypass"},
    )
    assert gl_rev.status_code == 409

    gl = admin_c.get("/api/accounting/reconcile").json()
    assert gl["is_balanced"] is True, gl
