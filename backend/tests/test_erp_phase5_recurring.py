"""ERP Phase 5b: recurring templates create DRAFTS (never posted) idempotently."""

import uuid
from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domain.enums import RecipientType, UserRole
from app.models.accounting import FiscalYear, JournalEntry
from app.models.recurring import RecurringTemplate
from app.services.accounting_service import bootstrap_accounting_defaults
from app.services.recurring_service import _add_months, _create_draft, occurrence_date
from tests.conftest import make_user
from tests.test_erp_phase2_purchasing_ap_expenses import _make_role_client


def test_occurrence_dates_are_anchored_and_month_end_safe() -> None:
    start = date(2026, 1, 31)
    assert [occurrence_date(start, "monthly", 1, k) for k in range(4)] == [
        date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)
    ]
    assert occurrence_date(start, "quarterly", 1, 1) == date(2026, 4, 30)
    assert occurrence_date(date(2024, 2, 29), "yearly", 1, 1) == date(2025, 2, 28)
    assert occurrence_date(start, "weekly", 2, 1) == start + timedelta(days=14)
    assert _add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)


def _accounts(c: TestClient) -> dict[str, str]:
    return {a["code"]: a["id"] for a in c.get("/api/accounting/accounts").json()}


def test_recurring_templates_generate_drafts_for_approval(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    admin = make_user(db_session, username="rc_admin", role=UserRole.ADMIN)
    make_user(db_session, username="rc_mgr", role=UserRole.INVENTORY_MANAGER)
    make_user(db_session, username="rc_view", role=UserRole.VIEWER)
    admin_c = _make_role_client("rc_admin")
    mgr_c = _make_role_client("rc_mgr")
    view_c = _make_role_client("rc_view")
    acc = _accounts(admin_c)
    fy = db_session.scalar(select(FiscalYear).order_by(FiscalYear.start_date))
    assert fy is not None
    start = fy.start_date

    je_payload = {
        "memo": "Monthly office rent accrual",
        "lines": [
            {"account_id": acc["6000"], "debit": "1200.00", "credit": "0"},
            {"account_id": acc["1010"], "debit": "0", "credit": "1200.00"},
        ],
    }
    body = {
        "name": "Office rent",
        "template_type": "journal_entry",
        "frequency": "monthly",
        "start_date": start.isoformat(),
        "payload": je_payload,
    }

    # --- permissions
    assert mgr_c.get("/api/recurring/templates").status_code == 200
    assert view_c.get("/api/recurring/templates").status_code == 403
    assert mgr_c.post("/api/recurring/templates", json=body).status_code == 403

    tmpl = admin_c.post("/api/recurring/templates", json=body)
    assert tmpl.status_code == 201, tmpl.text
    t = tmpl.json()
    assert t["next_run_date"] == start.isoformat()
    assert "entry_date" not in t["payload"] and "post_immediately" not in t["payload"]
    dup = admin_c.post("/api/recurring/templates", json=body)
    assert dup.status_code == 409

    # Simulate a crash after a draft was created but before its run row was recorded:
    # the scheduler must reuse that draft, not create a second one.
    t_row = db_session.get(RecurringTemplate, uuid.UUID(t["id"]))
    assert t_row is not None
    _create_draft(db_session, t_row, start, actor_id=admin.id, actor_role=None)
    db_session.commit()

    as_of = _add_months(start, 2)
    res = admin_c.post("/api/recurring/run-due", json={"as_of": as_of.isoformat()})
    assert res.status_code == 200, res.text
    generated = res.json()["generated"]
    assert [g["scheduled_date"] for g in generated] == [
        start.isoformat(), _add_months(start, 1).isoformat(), as_of.isoformat()
    ]
    assert all(g["document_status"] == "draft" for g in generated)
    je_count = db_session.scalar(
        select(func.count(JournalEntry.id)).where(
            JournalEntry.memo == "Monthly office rent accrual"
        )
    )
    assert je_count == 3  # crash-simulated draft was reused

    # Re-running is a no-op (idempotent)
    again = admin_c.post("/api/recurring/run-due", json={"as_of": as_of.isoformat()})
    assert again.json()["generated"] == []
    detail = admin_c.get(f"/api/recurring/templates/{t['id']}").json()
    assert detail["occurrences_generated"] == 3
    assert detail["next_run_date"] == _add_months(start, 3).isoformat()

    # Drafts are approved by posting them through the normal journal workflow
    first_je = generated[0]["document_id"]
    posted = admin_c.post(f"/api/accounting/journal-entries/{first_je}/post")
    assert posted.status_code == 200, posted.text
    runs = {r["document_id"]: r for r in admin_c.get("/api/recurring/runs").json()}
    assert runs[first_je]["document_status"] == "posted"

    # Pause -> nothing generated; resume -> catches up
    assert admin_c.patch(
        f"/api/recurring/templates/{t['id']}", json={"status": "paused"}
    ).json()["status"] == "paused"
    far = _add_months(start, 3)
    assert admin_c.post(
        "/api/recurring/run-due", json={"as_of": far.isoformat()}
    ).json()["generated"] == []
    admin_c.patch(f"/api/recurring/templates/{t['id']}", json={"status": "active"})
    resumed = admin_c.post("/api/recurring/run-due", json={"as_of": far.isoformat()}).json()
    assert [g["scheduled_date"] for g in resumed["generated"]] == [far.isoformat()]

    # Templates with drafts cannot be deleted
    assert admin_c.delete(f"/api/recurring/templates/{t['id']}").status_code == 409

    # --- vendor bill template: due date offset + max occurrences -> ended
    vendor = admin_c.post(
        "/api/recipients",
        json={"recipient_type": RecipientType.VENDOR.value, "name": "Landlord Ltd"},
    ).json()
    bill_body = {
        "name": "Cleaning service bill",
        "template_type": "vendor_bill",
        "frequency": "monthly",
        "start_date": start.isoformat(),
        "max_occurrences": 2,
        "due_in_days": 15,
        "payload": {
            "vendor_id": vendor["id"],
            "lines": [
                {
                    "account_id": acc["6000"],
                    "description": "Office cleaning",
                    "quantity": "1",
                    "unit_price": "300.00",
                }
            ],
        },
    }
    bt = admin_c.post("/api/recurring/templates", json=bill_body)
    assert bt.status_code == 201, bt.text
    bill_run = admin_c.post(
        "/api/recurring/run-due",
        json={"as_of": _add_months(start, 6).isoformat(), "template_id": bt.json()["id"]},
    ).json()
    assert len(bill_run["generated"]) == 2
    b_detail = admin_c.get(f"/api/recurring/templates/{bt.json()['id']}").json()
    assert b_detail["status"] == "ended" and b_detail["next_run_date"] is None
    bill = admin_c.get(f"/api/payables/bills/{bill_run['generated'][0]['document_id']}").json()
    assert bill["status"] == "draft"
    assert bill["due_date"] == (start + timedelta(days=15)).isoformat()
    assert Decimal(bill["total"]) == Decimal("300")

    # PO-linked lines are not allowed in recurring bills
    bad = admin_c.post(
        "/api/recurring/templates",
        json={
            **bill_body,
            "name": "Bad PO bill",
            "payload": {
                "vendor_id": vendor["id"],
                "lines": [{"po_item_id": str(uuid.uuid4()), "quantity": "1", "unit_price": "1"}],
            },
        },
    )
    assert bad.status_code == 422

    # Unused template can be deleted
    spare = admin_c.post(
        "/api/recurring/templates",
        json={**body, "name": "Spare", "start_date": _add_months(start, 11).isoformat()},
    )
    assert spare.status_code == 201
    assert admin_c.delete(f"/api/recurring/templates/{spare.json()['id']}").status_code == 204

    # --- failing generation is reported and retried later, schedule not advanced
    inv_t = admin_c.post(
        "/api/recurring/templates",
        json={
            "name": "Support retainer",
            "template_type": "sales_invoice",
            "frequency": "monthly",
            "start_date": start.isoformat(),
            "payload": {
                "customer_id": str(uuid.uuid4()),
                "lines": [
                    {
                        "item_id": str(uuid.uuid4()),
                        "description": "Retainer",
                        "quantity": "1",
                        "unit_price": "100",
                    }
                ],
            },
        },
    )
    assert inv_t.status_code == 201, inv_t.text
    err_run = admin_c.post(
        "/api/recurring/run-due",
        json={"as_of": start.isoformat(), "template_id": inv_t.json()["id"]},
    ).json()
    assert err_run["generated"] == [] and len(err_run["errors"]) == 1
    inv_detail = admin_c.get(f"/api/recurring/templates/{inv_t.json()['id']}").json()
    assert inv_detail["last_error"] and inv_detail["next_run_date"] == start.isoformat()


def test_scheduled_run_requires_active_template_owner(
    client: TestClient, db_session: Session
) -> None:
    """CLI/scheduler runs act as the template owner only while that owner is active."""
    from app.models.auth import User
    from app.services.recurring_service import run_due_templates

    _ = client
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    make_user(db_session, username="rc_owner", role=UserRole.ADMIN)
    owner_c = _make_role_client("rc_owner")
    acc = _accounts(owner_c)
    fy = db_session.scalar(select(FiscalYear).order_by(FiscalYear.start_date))
    assert fy is not None
    body = {
        "name": "Owner-gated rent",
        "template_type": "journal_entry",
        "frequency": "monthly",
        "start_date": fy.start_date.isoformat(),
        "max_occurrences": 2,
        "payload": {
            "memo": "Owner-gated rent",
            "lines": [
                {"account_id": acc["6000"], "debit": "10.00", "credit": "0"},
                {"account_id": acc["1010"], "debit": "0", "credit": "10.00"},
            ],
        },
    }
    t = owner_c.post("/api/recurring/templates", json=body)
    assert t.status_code == 201, t.text

    ok = run_due_templates(db_session, as_of=fy.start_date, actor_id=None, actor_role=None)
    assert len(ok.generated) == 1 and not ok.errors

    owner = db_session.scalar(select(User).where(User.username == "rc_owner"))
    assert owner is not None
    owner.is_active = False
    db_session.commit()
    blocked = run_due_templates(
        db_session, as_of=_add_months(fy.start_date, 1), actor_id=None, actor_role=None
    )
    assert not blocked.generated
    assert blocked.errors and "inactive" in blocked.errors[0].error
    tmpl = db_session.get(RecurringTemplate, uuid.UUID(t.json()["id"]))
    assert tmpl is not None
    db_session.refresh(tmpl)
    assert tmpl.occurrences_generated == 1 and tmpl.last_error
