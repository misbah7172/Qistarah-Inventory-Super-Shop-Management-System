"""Phase 1 part 2a: branch on documents and journals; stock side scoped by branch."""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationDomainError
from app.domain.enums import JournalSourceType, UserRole
from app.main import app
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.branch import Branch
from app.models.fixed_assets import FixedAsset
from app.models.inventory import StockMovement
from app.models.settings import AuditLog
from app.models.stock_adjustment import StockAdjustment
from app.models.transfer import StockTransfer
from app.schemas.accounting import JournalEntryReverseRequest, JournalLineInput
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    reverse_journal_entry,
)
from app.services.settings_service import get_system_settings
from tests.conftest import login_client, make_user

# Tables that carry a NOT NULL branch_id after migration e3b8c1d4f270.
BRANCH_NOT_NULL_TABLES = (
    "sales_invoices",
    "quotations",
    "customer_payments",
    "sales_returns",
    "purchase_orders",
    "purchase_order_receipts",
    "vendor_bills",
    "vendor_payments",
    "vendor_advances",
    "expenses",
    "purchase_returns",
    "stock_adjustments",
    "bank_transactions",
    "bank_reconciliations",
    "recurring_templates",
    "journal_entries",
    "journal_lines",
    "stock_movements",
)


def _client(username: str) -> TestClient:
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    return tc


def _head_office(db: Session) -> Branch:
    branch = db.scalar(select(Branch).where(Branch.is_head_office.is_(True)))
    assert branch is not None
    return branch


def _create_branch(tc: TestClient, code: str) -> dict:
    resp = tc.post("/api/branches", json={"code": code, "name": f"Branch {code}"})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_location(tc: TestClient, branch_id: str, code: str) -> dict:
    resp = tc.post(
        "/api/locations",
        json={"code": code, "name": f"Warehouse {code}"},
        headers={"X-Branch-Id": branch_id},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _assign(tc: TestClient, user_id: uuid.UUID, branch_id: str) -> None:
    resp = tc.put(
        f"/api/branches/users/{user_id}",
        json={"branch_ids": [branch_id], "default_branch_id": branch_id},
    )
    assert resp.status_code == 200, resp.text


def _assert_reconciled(admin: TestClient) -> None:
    hdr = {"X-Branch-Id": "all"}
    gl = admin.get("/api/accounting/reconcile", headers=hdr).json()
    assert gl["is_balanced"] is True, gl
    assert gl["accounts_reconciled"] is True, gl
    assert Decimal(gl["inventory_gl_variance"]) == Decimal("0"), gl
    inv = admin.get("/api/inventory/reconcile", headers=hdr).json()
    assert inv["is_reconciled"] is True, inv
    xfr = admin.get("/api/transfers/reconcile", headers=hdr).json()
    assert xfr["is_reconciled"] is True, xfr


def _assert_balanced_per_branch(je: JournalEntry) -> None:
    """Every branch's share of a journal balances on its own (debits == credits)."""
    per_branch: dict[uuid.UUID, Decimal] = {}
    for ln in je.lines:
        per_branch[ln.branch_id] = per_branch.get(ln.branch_id, Decimal("0")) + (
            ln.debit - ln.credit
        )
    assert all(v == Decimal("0") for v in per_branch.values()), (je.entry_number, per_branch)


def _two_accounts(db: Session) -> tuple[uuid.UUID, uuid.UUID]:
    bootstrap_accounting_defaults(db)
    settings = get_system_settings(db)
    assert settings.default_bank_account_id and settings.default_inventory_adj_account_id
    return settings.default_inventory_adj_account_id, settings.default_bank_account_id


# --------------------------------------------------------------------------- GL engine


def test_journal_header_and_lines_carry_branch_and_reversal_copies_it(
    client: TestClient, db_session: Session
) -> None:
    ho = _head_office(db_session)
    admin_user = make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b2 = _create_branch(admin, "B2")
    b2_id = uuid.UUID(b2["id"])
    expense_acc, bank_acc = _two_accounts(db_session)

    # The engine rejects a journal that balances only company-wide, not per branch.
    with pytest.raises(ValidationDomainError, match="not balanced per branch"):
        create_and_post_journal_entry(
            db_session,
            entry_date=date.today(),
            memo="Branch dimension test",
            lines=[
                JournalLineInput(
                    account_id=expense_acc, debit=Decimal("30"), credit=Decimal("0")
                ),
                JournalLineInput(
                    account_id=bank_acc, debit=Decimal("0"), credit=Decimal("30"), branch_id=ho.id
                ),
            ],
            source_type=JournalSourceType.MANUAL_JOURNAL,
            source_id="branch-test",
            actor_id=admin_user.id,
            branch_id=b2_id,
        )
    db_session.rollback()

    # A manual journal with a line on another branch gets system clearing lines (1495):
    # B2 header, HO line Cr Bank 30 -> HO Dr Clearing 30, B2 Cr Clearing 30.
    clearing_id = get_system_settings(db_session).default_interbranch_clearing_account_id
    resp = admin.post(
        "/api/accounting/journal-entries",
        json={
            "entry_date": date.today().isoformat(),
            "memo": "Cross-branch manual journal",
            "lines": [
                {"account_id": str(expense_acc), "debit": "30.00"},
                {"account_id": str(bank_acc), "credit": "30.00", "branch_id": str(ho.id)},
            ],
        },
        headers={"X-Branch-Id": b2["id"]},
    )
    assert resp.status_code == 201, resp.text
    cross = resp.json()
    assert cross["branch_id"] == b2["id"]
    got = [
        (ln["account_id"], ln["branch_id"], Decimal(ln["debit"]), Decimal(ln["credit"]))
        for ln in cross["lines"]
    ]
    assert got == [
        (str(expense_acc), b2["id"], Decimal("30"), Decimal("0")),
        (str(bank_acc), str(ho.id), Decimal("0"), Decimal("30")),
        (str(clearing_id), str(ho.id), Decimal("30"), Decimal("0")),
        (str(clearing_id), b2["id"], Decimal("0"), Decimal("30")),
    ]
    je = db_session.get(JournalEntry, uuid.UUID(cross["id"]))
    assert je is not None
    _assert_balanced_per_branch(je)

    rev = reverse_journal_entry(
        db_session,
        je.id,
        JournalEntryReverseRequest(reason="Branch reversal test"),
        actor_id=admin_user.id,
    )
    assert rev.branch_id == b2_id
    assert [ln.branch_id for ln in rev.lines] == [b2_id, ho.id, ho.id, b2_id]
    assert all(
        ln.branch_id is not None
        for ln in db_session.scalars(select(JournalLine)).all()
    )

    # API: a manual journal posts on the active branch and is invisible to other scopes.
    payload = {
        "entry_date": date.today().isoformat(),
        "memo": "Manual journal on B2",
        "lines": [
            {"account_id": str(expense_acc), "debit": "12.00"},
            {"account_id": str(bank_acc), "credit": "12.00"},
        ],
    }
    created = admin.post(
        "/api/accounting/journal-entries", json=payload, headers={"X-Branch-Id": b2["id"]}
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["branch_id"] == b2["id"]
    assert {ln["branch_id"] for ln in body["lines"]} == {b2["id"]}
    # Head-office scope: 404 on get/reverse, excluded from lists; "all" cannot write.
    assert admin.get(f"/api/accounting/journal-entries/{body['id']}").status_code == 404
    assert (
        admin.post(
            f"/api/accounting/journal-entries/{body['id']}/reverse",
            json={"reason": "wrong branch"},
        ).status_code
        == 404
    )
    ho_ids = {e["id"] for e in admin.get("/api/accounting/journal-entries").json()}
    assert body["id"] not in ho_ids
    all_ids = {
        e["id"]
        for e in admin.get(
            "/api/accounting/journal-entries", headers={"X-Branch-Id": "all"}
        ).json()
    }
    assert body["id"] in all_ids
    assert (
        admin.post(
            "/api/accounting/journal-entries", json=payload, headers={"X-Branch-Id": "all"}
        ).status_code
        == 422
    )
    rev_api = admin.post(
        f"/api/accounting/journal-entries/{body['id']}/reverse",
        json={"reason": "reverse on B2"},
        headers={"X-Branch-Id": b2["id"]},
    )
    assert rev_api.status_code == 201, rev_api.text
    assert rev_api.json()["branch_id"] == b2["id"]


def test_journal_rejects_unknown_or_inactive_branch(
    client: TestClient, db_session: Session
) -> None:
    ho = _head_office(db_session)
    admin_user = make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b3 = _create_branch(admin, "B3")
    expense_acc, bank_acc = _two_accounts(db_session)
    db_session.execute(update(Branch).where(Branch.code == "B3").values(is_active=False))
    db_session.commit()

    def post(header: uuid.UUID, line_branch: uuid.UUID | None = None) -> None:
        create_and_post_journal_entry(
            db_session,
            entry_date=date.today(),
            memo="Should fail",
            lines=[
                JournalLineInput(account_id=expense_acc, debit=Decimal("5"), credit=Decimal("0")),
                JournalLineInput(
                    account_id=bank_acc,
                    debit=Decimal("0"),
                    credit=Decimal("5"),
                    branch_id=line_branch,
                ),
            ],
            source_type=JournalSourceType.MANUAL_JOURNAL,
            source_id="bad-branch",
            actor_id=admin_user.id,
            branch_id=header,
            commit=False,
        )

    with pytest.raises(ValidationDomainError):
        post(uuid.uuid4())
    db_session.rollback()
    with pytest.raises(ValidationDomainError):
        post(uuid.UUID(b3["id"]))
    db_session.rollback()
    with pytest.raises(ValidationDomainError):
        post(ho.id, line_branch=uuid.UUID(b3["id"]))
    db_session.rollback()
    assert db_session.scalar(select(func.count(JournalEntry.id))) == 0


# --------------------------------------------------------------------------- stock side


def test_stock_side_branch_isolation_and_inter_branch_transfer(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    u1 = make_user(db_session, username="mgr_b1", role=UserRole.INVENTORY_MANAGER)
    u2 = make_user(db_session, username="mgr_b2", role=UserRole.INVENTORY_MANAGER)
    admin = _client("admin1")
    b1 = _create_branch(admin, "B1")
    b2 = _create_branch(admin, "B2")
    b1_wh = _create_location(admin, b1["id"], "B1-WH")
    b2_wh = _create_location(admin, b2["id"], "B2-WH")
    _assign(admin, u1.id, b1["id"])
    _assign(admin, u2.id, b2["id"])

    item = admin.post(
        "/api/items",
        json={"sku": "BR-PAN-01", "name": "Frying Pan", "item_type": "component",
              "unit_of_measure": "pcs"},
    ).json()
    csv_body = (
        "sku,warehouse_code,quantity,unit_cost,serial_numbers,notes\n"
        "BR-PAN-01,B1-WH,10,10.00,,Opening B1\n"
        "BR-PAN-01,B2-WH,4,20.00,,Opening B2\n"
    )
    imp = admin.post(
        "/api/setup/import/opening-stock",
        json={
            "csv_content": csv_body,
            "file_name": "o.csv",
            "as_of_date": date.today().isoformat(),
        },
        headers={"X-Branch-Id": "all"},  # rows span branches (part 2d: rows must be in scope)
    )
    assert imp.status_code == 201, imp.text

    # Movements carry their location's branch; opening journal lines are split per branch.
    b2_mov = db_session.scalar(
        select(StockMovement).where(StockMovement.location_id == uuid.UUID(b2_wh["id"]))
    )
    assert b2_mov is not None and str(b2_mov.branch_id) == b2["id"]
    opening_je = db_session.scalar(
        select(JournalEntry).where(JournalEntry.source_type == "opening_stock")
    )
    assert opening_je is not None
    per_branch: dict[str, Decimal] = {}
    for ln in opening_je.lines:
        per_branch[str(ln.branch_id)] = per_branch.get(str(ln.branch_id), Decimal("0")) + (
            ln.debit - ln.credit
        )
    assert per_branch == {b1["id"]: Decimal("0"), b2["id"]: Decimal("0")}
    _assert_reconciled(admin)

    c1 = _client("mgr_b1")
    c2 = _client("mgr_b2")

    # B1 user: B2 location stock, movements and stock actions are 404.
    assert c1.get(f"/api/inventory/balances?location_id={b2_wh['id']}").status_code == 404
    assert {b["location_code"] for b in c1.get("/api/inventory/balances").json()} == {"B1-WH"}
    assert c1.get(f"/api/movements?location_id={b2_wh['id']}").status_code == 404
    moves = c1.get("/api/movements").json()["items"]
    assert moves and {m["branch_id"] for m in moves} == {b1["id"]}
    assert (
        c1.post(
            "/api/inventory/receive",
            json={"item_id": item["id"], "location_id": b2_wh["id"], "quantity": "1"},
        ).status_code
        == 404
    )
    assert c1.get(f"/api/items?location_id={b2_wh['id']}").status_code == 404
    assert Decimal(c1.get(f"/api/items/{item['id']}").json()["total_on_hand"]) == Decimal("10")
    assert Decimal(c2.get(f"/api/items/{item['id']}").json()["total_on_hand"]) == Decimal("4")
    # Admin with access to B2 but B1 active: write to a B2 location is 422, reversal is 404.
    assert (
        admin.post(
            "/api/inventory/receive",
            json={"item_id": item["id"], "location_id": b2_wh["id"], "quantity": "1"},
            headers={"X-Branch-Id": b1["id"]},
        ).status_code
        == 422
    )
    assert (
        admin.post(
            f"/api/movements/{b2_mov.id}/reverse",
            json={"reason": "wrong branch"},
            headers={"X-Branch-Id": b1["id"]},
        ).status_code
        == 404
    )

    # Adjustments: belong to the active branch; out-of-scope ids are 404.
    adj = c2.post(
        "/api/inventory/adjustments",
        json={
            "location_id": b2_wh["id"],
            "reason_category": "shrinkage",
            "reason_notes": "Count found two missing pans",
            # 2 left @ 20 + 6 received @ 10 -> WAC 12.50 exactly (no 4-dp rounding residue).
            "lines": [{"item_id": item["id"], "counted_qty": "2"}],
        },
    )
    assert adj.status_code == 201, adj.text
    adj_id = adj.json()["id"]
    assert adj.json()["branch_id"] == b2["id"]
    assert c1.get(f"/api/inventory/adjustments/{adj_id}").status_code == 404
    assert adj_id not in {a["id"] for a in c1.get("/api/inventory/adjustments").json()}
    assert (
        c1.post(
            "/api/inventory/adjustments",
            json={
                "location_id": b2_wh["id"],
                "reason_category": "shrinkage",
                "reason_notes": "Not my branch at all",
                "lines": [{"item_id": item["id"], "counted_qty": "1"}],
            },
        ).status_code
        == 404
    )
    assert (
        admin.post(
            f"/api/inventory/adjustments/{adj_id}/approve",
            json={},
            headers={"X-Branch-Id": b1["id"]},
        ).status_code
        == 404
    )
    approved = admin.post(
        f"/api/inventory/adjustments/{adj_id}/approve",
        json={},
        headers={"X-Branch-Id": b2["id"]},
    )
    assert approved.status_code == 200, approved.text
    adj_row = db_session.get(StockAdjustment, uuid.UUID(adj_id))
    assert adj_row is not None and adj_row.journal_entry_id is not None
    adj_je = db_session.get(JournalEntry, adj_row.journal_entry_id)
    assert adj_je is not None and str(adj_je.branch_id) == b2["id"]

    # Inter-branch transfer B1 -> B2: destination comes from /api/transfers/destinations.
    dests = c1.get("/api/transfers/destinations").json()
    assert b2_wh["id"] in {d["id"] for d in dests}
    assert (
        c1.post(
            "/api/transfers",
            json={"source_location_id": b2_wh["id"], "dest_location_id": b1_wh["id"],
                  "lines": [{"item_id": item["id"], "quantity": "1"}]},
        ).status_code
        == 404
    )
    xfr = c1.post(
        "/api/transfers",
        json={
            "source_location_id": b1_wh["id"],
            "dest_location_id": b2_wh["id"],
            "dispatch_immediately": True,
            "lines": [{"item_id": item["id"], "quantity": "6"}],
        },
    )
    assert xfr.status_code == 201, xfr.text
    xfr_body = xfr.json()
    assert xfr_body["source_branch_id"] == b1["id"]
    assert xfr_body["dest_branch_id"] == b2["id"]
    assert xfr_body["dest_branch_code"] == "B2"
    disp_je = db_session.get(JournalEntry, uuid.UUID(xfr_body["dispatch_journal_entry_id"]))
    assert disp_je is not None and str(disp_je.branch_id) == b1["id"]
    assert {str(ln.branch_id) for ln in disp_je.lines} == {b1["id"]}

    # Visible to both branches, invisible to head office scope.
    assert c2.get(f"/api/transfers/{xfr_body['id']}").status_code == 200
    assert xfr_body["id"] in {t["id"] for t in c2.get("/api/transfers").json()}
    assert admin.get(f"/api/transfers/{xfr_body['id']}").status_code == 404

    receive_payload = {
        "lines": [
            {"transfer_line_id": xfr_body["lines"][0]["id"], "quantity_received": "6"}
        ]
    }
    # Source branch cannot receive or close the shortfall; destination cannot cancel.
    assert (
        c1.post(f"/api/transfers/{xfr_body['id']}/receive", json=receive_payload).status_code
        == 422
    )
    assert (
        c1.post(
            f"/api/transfers/{xfr_body['id']}/close-shortfall",
            json={"reason": "Lost in transit"},
        ).status_code
        == 422
    )
    assert c2.post(f"/api/transfers/{xfr_body['id']}/cancel", json={}).status_code == 422
    received = c2.post(f"/api/transfers/{xfr_body['id']}/receive", json=receive_payload)
    assert received.status_code == 200, received.text
    receipt_je_id = received.json()["receipts"][0]["journal_entry_id"]
    receipt_je = db_session.get(JournalEntry, uuid.UUID(receipt_je_id))
    assert receipt_je is not None and str(receipt_je.branch_id) == b2["id"]
    # In-transit clears on the source branch; each side balances through clearing.
    assert {str(ln.branch_id) for ln in receipt_je.lines} == {b1["id"], b2["id"]}
    _assert_balanced_per_branch(receipt_je)
    _assert_balanced_per_branch(disp_je)

    in_moves = db_session.scalars(
        select(StockMovement).where(
            StockMovement.reference_id == xfr_body["transfer_number"],
            StockMovement.location_id == uuid.UUID(b2_wh["id"]),
        )
    ).all()
    assert in_moves and {str(m.branch_id) for m in in_moves} == {b2["id"]}
    assert Decimal(c2.get(f"/api/items/{item['id']}").json()["total_on_hand"]) == Decimal("8")
    assert Decimal(c1.get(f"/api/items/{item['id']}").json()["total_on_hand"]) == Decimal("4")

    transfer_row = db_session.get(StockTransfer, uuid.UUID(xfr_body["id"]))
    assert transfer_row is not None and transfer_row.status == "received"
    _assert_reconciled(admin)


# --------------------------------------------------------------------------- migration


def test_branch_columns_are_not_null_with_branch_fks(db_session: Session) -> None:
    rows = db_session.execute(
        text(
            "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name IN "
            "('branch_id', 'source_branch_id', 'dest_branch_id')"
        )
    ).all()
    nullable = {(r[0], r[1]): r[2] for r in rows}
    for table in BRANCH_NOT_NULL_TABLES:
        assert nullable.get((table, "branch_id")) == "NO", table
    assert nullable[("stock_transfers", "source_branch_id")] == "NO"
    assert nullable[("stock_transfers", "dest_branch_id")] == "NO"
    assert nullable[("fixed_assets", "branch_id")] == "YES"

    # SET NOT NULL succeeding in the migration proves every pre-existing row was backfilled;
    # every branch column must also reference branches (RESTRICT).
    fks = {
        (r[0], r[1])
        for r in db_session.execute(
            text(
                "SELECT tc.table_name, kcu.column_name "
                "FROM information_schema.table_constraints tc "
                "JOIN information_schema.key_column_usage kcu "
                "ON tc.constraint_name = kcu.constraint_name "
                "JOIN information_schema.constraint_column_usage ccu "
                "ON tc.constraint_name = ccu.constraint_name "
                "WHERE tc.constraint_type = 'FOREIGN KEY' AND ccu.table_name = 'branches'"
            )
        ).all()
    }
    for table in (*BRANCH_NOT_NULL_TABLES, "fixed_assets"):
        assert (table, "branch_id") in fks, table
    assert ("stock_transfers", "source_branch_id") in fks
    assert ("stock_transfers", "dest_branch_id") in fks


# --------------------------------------------------------------------------- review fixes


def _account_id(db: Session, code: str) -> uuid.UUID:
    acc_id = db.scalar(select(Account.id).where(Account.code == code))
    assert acc_id is not None, code
    return acc_id


def _sums_by_branch_account(
    journals: list[JournalEntry],
) -> dict[tuple[uuid.UUID, uuid.UUID], Decimal]:
    sums: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = {}
    for je in journals:
        for ln in je.lines:
            key = (ln.branch_id, ln.account_id)
            sums[key] = sums.get(key, Decimal("0")) + ln.debit - ln.credit
    return sums


def test_inter_branch_clearing_worked_example_shortfall_and_cancel(
    client: TestClient, db_session: Session
) -> None:
    """10 @ 10 dispatched A -> B, 8 received, 2 shortfall (charged to A); then a B -> A
    transfer is cancelled. Every transfer journal balances per branch."""
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    ua = make_user(db_session, username="mgr_a", role=UserRole.INVENTORY_MANAGER)
    ub = make_user(db_session, username="mgr_b", role=UserRole.INVENTORY_MANAGER)
    admin = _client("admin1")
    ba = _create_branch(admin, "BA")
    bb = _create_branch(admin, "BB")
    wa = _create_location(admin, ba["id"], "A-WH")
    wb = _create_location(admin, bb["id"], "B-WH")
    _assign(admin, ua.id, ba["id"])
    _assign(admin, ub.id, bb["id"])
    item = admin.post(
        "/api/items",
        json={"sku": "BR-POT-01", "name": "Cooking Pot", "item_type": "component",
              "unit_of_measure": "pcs"},
    ).json()
    imp = admin.post(
        "/api/setup/import/opening-stock",
        json={
            "csv_content": "sku,warehouse_code,quantity,unit_cost,serial_numbers,notes\n"
            "BR-POT-01,A-WH,10,10.00,,Opening A\n",
            "file_name": "o.csv",
            "as_of_date": date.today().isoformat(),
        },
        headers={"X-Branch-Id": "all"},  # rows span branches (part 2d: rows must be in scope)
    )
    assert imp.status_code == 201, imp.text
    ca, cb = _client("mgr_a"), _client("mgr_b")

    xfr = ca.post(
        "/api/transfers",
        json={"source_location_id": wa["id"], "dest_location_id": wb["id"],
              "dispatch_immediately": True,
              "lines": [{"item_id": item["id"], "quantity": "10"}]},
    ).json()
    # Branch deactivation is blocked while it is the source of an open transfer.
    deact = admin.patch(f"/api/branches/{ba['id']}", json={"is_active": False})
    assert deact.status_code == 409 and "transit" in deact.json()["detail"], deact.text

    rcv = cb.post(
        f"/api/transfers/{xfr['id']}/receive",
        json={"lines": [{"transfer_line_id": xfr["lines"][0]["id"],
                         "quantity_received": "8"}]},
    )
    assert rcv.status_code == 200, rcv.text
    sf = cb.post(f"/api/transfers/{xfr['id']}/close-shortfall", json={"reason": "Two lost"})
    assert sf.status_code == 200, sf.text

    tr = db_session.get(StockTransfer, uuid.UUID(xfr["id"]))
    assert tr is not None and tr.shortfall_journal_entry_id is not None
    disp_je = db_session.get(JournalEntry, tr.dispatch_journal_entry_id)
    sf_je = db_session.get(JournalEntry, tr.shortfall_journal_entry_id)
    rcv_je = db_session.get(JournalEntry, uuid.UUID(rcv.json()["receipts"][0]["journal_entry_id"]))
    assert disp_je and sf_je and rcv_je
    a_id, b_id = uuid.UUID(ba["id"]), uuid.UUID(bb["id"])
    assert (disp_je.branch_id, rcv_je.branch_id, sf_je.branch_id) == (a_id, b_id, a_id)
    assert {ln.branch_id for ln in sf_je.lines} == {a_id}
    for je in (disp_je, rcv_je, sf_je):
        _assert_balanced_per_branch(je)

    inv, transit = _account_id(db_session, "1200"), _account_id(db_session, "1210")
    clearing, shrink = _account_id(db_session, "1495"), _account_id(db_session, "5100")
    sums = _sums_by_branch_account([disp_je, rcv_je, sf_je])
    expected = {
        (a_id, inv): Decimal("-100"),
        (a_id, transit): Decimal("0"),
        (a_id, clearing): Decimal("80"),
        (a_id, shrink): Decimal("20"),
        (b_id, inv): Decimal("80"),
        (b_id, clearing): Decimal("-80"),
    }
    assert {k: v for k, v in sums.items() if k in expected or v != 0} == expected

    audit = db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == "stock_transfer.close_shortfall",
            AuditLog.entity_id == xfr["id"],
        )
    )
    assert audit is not None
    assert audit.details["charged_branch_id"] == ba["id"]
    assert audit.details["dest_branch_id"] == bb["id"]

    # Cancel (dispatch reversal) of a B -> A transfer posts on B, copying line branches.
    back = cb.post(
        "/api/transfers",
        json={"source_location_id": wb["id"], "dest_location_id": wa["id"],
              "dispatch_immediately": True,
              "lines": [{"item_id": item["id"], "quantity": "3"}]},
    ).json()
    assert ca.post(f"/api/transfers/{back['id']}/cancel", json={}).status_code == 422
    cxl = cb.post(f"/api/transfers/{back['id']}/cancel", json={"reason": "Not needed"})
    assert cxl.status_code == 200, cxl.text
    back_row = db_session.get(StockTransfer, uuid.UUID(back["id"]))
    assert back_row is not None and back_row.cancel_journal_entry_id is not None
    cxl_je = db_session.get(JournalEntry, back_row.cancel_journal_entry_id)
    assert cxl_je is not None and cxl_je.branch_id == b_id
    assert {ln.branch_id for ln in cxl_je.lines} == {b_id}
    _assert_balanced_per_branch(cxl_je)

    rec = admin.get("/api/transfers/reconcile", headers={"X-Branch-Id": "all"}).json()
    assert rec["is_reconciled"] is True, rec
    assert Decimal(rec["interbranch_clearing_total"]) == Decimal("0")
    assert {k: Decimal(v) for k, v in rec["interbranch_clearing_by_branch"].items()} == {
        ba["id"]: Decimal("80"),
        bb["id"]: Decimal("-80"),
    }
    _assert_reconciled(admin)


def test_unconverted_modules_reject_other_branch_locations(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b2 = _create_branch(admin, "B2")
    b2_wh = _create_location(admin, b2["id"], "B2-WH")
    item = admin.post(
        "/api/items",
        json={"sku": "BR-LID-01", "name": "Glass Lid", "item_type": "component",
              "unit_of_measure": "pcs"},
    ).json()
    vendor = admin.post(
        "/api/recipients",
        json={"recipient_type": "vendor", "name": "Pan Supplier"},
    )
    assert vendor.status_code == 201, vendor.text
    po = admin.post(
        "/api/purchase-orders",
        json={"vendor_id": vendor.json()["id"], "destination_location_id": b2_wh["id"],
              "items": [{"item_id": item["id"], "quantity_ordered": "2", "unit_cost": "5"}]},
    )
    # Purchasing is branch-aware since part 2b: a location of another accessible branch than
    # the active one is still 422, now with the scope message.
    assert po.status_code == 422, po.text
    assert "another branch than the active one" in po.json()["detail"]

    cust = admin.post(
        "/api/recipients",
        json={"recipient_type": "customer", "name": "Retail Buyer"},
    )
    assert cust.status_code == 201, cust.text
    inv = admin.post(
        "/api/sales/invoices",
        json={"customer_id": cust.json()["id"], "location_id": b2_wh["id"],
              "lines": [{"item_id": item["id"], "quantity": "1", "unit_price": "9"}]},
    )
    # Sales is branch-aware since part 2c: same scope message as purchasing.
    assert inv.status_code == 422, inv.text
    assert "another branch than the active one" in inv.json()["detail"]


def test_reversal_branch_guard_and_clearing_not_manual(
    client: TestClient, db_session: Session
) -> None:
    ho = _head_office(db_session)
    admin_user = make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b2 = _create_branch(admin, "B2")
    expense_acc, bank_acc = _two_accounts(db_session)
    lines = [
        JournalLineInput(account_id=expense_acc, debit=Decimal("7"), credit=Decimal("0")),
        JournalLineInput(account_id=bank_acc, debit=Decimal("0"), credit=Decimal("7")),
    ]
    je = create_and_post_journal_entry(
        db_session,
        entry_date=date.today(),
        memo="B2 original",
        lines=lines,
        source_type=JournalSourceType.MANUAL_JOURNAL,
        source_id="guard",
        actor_id=admin_user.id,
        branch_id=uuid.UUID(b2["id"]),
    )
    with pytest.raises(ValidationDomainError):
        create_and_post_journal_entry(
            db_session,
            entry_date=date.today(),
            memo="Reversal on the wrong branch",
            lines=[
                JournalLineInput(account_id=bank_acc, debit=Decimal("7"), credit=Decimal("0")),
                JournalLineInput(account_id=expense_acc, debit=Decimal("0"), credit=Decimal("7")),
            ],
            source_type=JournalSourceType.REVERSAL,
            source_id=str(je.id),
            actor_id=admin_user.id,
            branch_id=ho.id,
            reversed_entry_id=je.id,
            commit=False,
        )
    db_session.rollback()

    clearing = _account_id(db_session, "1495")
    resp = admin.post(
        "/api/accounting/journal-entries",
        json={
            "entry_date": date.today().isoformat(),
            "memo": "Try clearing manually",
            "lines": [
                {"account_id": str(clearing), "debit": "5.00"},
                {"account_id": str(bank_acc), "credit": "5.00"},
            ],
        },
    )
    assert resp.status_code == 422, resp.text


def test_depreciation_lines_carry_each_assets_branch(
    client: TestClient, db_session: Session
) -> None:
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b2 = _create_branch(admin, "B2")
    _two_accounts(db_session)
    bank = _account_id(db_session, "1010")
    y = date.today().year
    ids = []
    for name in ("HO van", "B2 oven"):
        r = admin.post(
            "/api/fixed-assets",
            json={"name": name, "acquisition_date": f"{y}-01-10", "cost": "1200",
                  "useful_life_months": 12, "acquisition_offset_account_id": str(bank)},
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    # Assets are created on the head office until part 2d; move one to B2 directly.
    db_session.execute(
        update(FixedAsset)
        .where(FixedAsset.id == uuid.UUID(ids[1]))
        .values(branch_id=uuid.UUID(b2["id"]))
    )
    db_session.commit()
    run = admin.post("/api/fixed-assets/depreciation/run", json={"period_end": f"{y}-01-31"})
    assert run.status_code in {200, 201}, run.text
    je = db_session.scalar(
        select(JournalEntry).where(JournalEntry.source_type == JournalSourceType.DEPRECIATION.value)
    )
    assert je is not None
    by_branch: dict[uuid.UUID, Decimal] = {}
    for ln in je.lines:
        by_branch[ln.branch_id] = by_branch.get(ln.branch_id, Decimal("0")) + ln.debit
    ho = _head_office(db_session)
    assert by_branch == {ho.id: Decimal("100"), uuid.UUID(b2["id"]): Decimal("100")}
    _assert_balanced_per_branch(je)


def test_migration_backfill_derives_journal_branches_from_documents(
    client: TestClient, db_session: Session
) -> None:
    """Create non-head-office stock documents, downgrade the phase-26 revision (dropping every
    branch column, i.e. back to pre-26 data) and upgrade again: the backfill must re-derive
    each journal's branch from its source document."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    from tests.conftest import TEST_DATABASE_URL

    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b2 = _create_branch(admin, "B2")
    ho = _head_office(db_session)
    b2_wh = _create_location(admin, b2["id"], "B2-WH")
    item = admin.post(
        "/api/items",
        json={"sku": "BR-KNF-01", "name": "Knife", "item_type": "component",
              "unit_of_measure": "pcs"},
    ).json()
    assert admin.post(
        "/api/setup/import/opening-stock",
        json={
            "csv_content": "sku,warehouse_code,quantity,unit_cost,serial_numbers,notes\n"
            "BR-KNF-01,MAIN,10,10.00,,Opening HO\nBR-KNF-01,B2-WH,5,10.00,,Opening B2\n",
            "file_name": "o.csv",
            "as_of_date": date.today().isoformat(),
        },
        headers={"X-Branch-Id": "all"},
    ).status_code == 201
    hdr_b2 = {"X-Branch-Id": b2["id"]}
    adj = admin.post(
        "/api/inventory/adjustments",
        json={"location_id": b2_wh["id"], "reason_category": "shrinkage",
              "reason_notes": "B2 count variance", "lines": [{"item_id": item["id"],
                                                               "counted_qty": "4"}]},
        headers=hdr_b2,
    ).json()
    make_user(db_session, username="admin2", role=UserRole.ADMIN)
    assert _client("admin2").post(
        f"/api/inventory/adjustments/{adj['id']}/approve", json={}, headers=hdr_b2
    ).status_code == 200
    main_id = next(
        loc["id"] for loc in admin.get("/api/locations").json() if loc["code"] == "MAIN"
    )
    xfr = admin.post(
        "/api/transfers",
        json={"source_location_id": main_id, "dest_location_id": b2_wh["id"],
              "dispatch_immediately": True,
              "lines": [{"item_id": item["id"], "quantity": "4"}]},
    ).json()
    assert admin.post(
        f"/api/transfers/{xfr['id']}/receive",
        json={"lines": [{"transfer_line_id": xfr["lines"][0]["id"], "quantity_received": "2"}]},
        headers=hdr_b2,
    ).status_code == 200

    before = {je.id: je.branch_id for je in db_session.scalars(select(JournalEntry)).all()}
    assert set(before.values()) == {ho.id, uuid.UUID(b2["id"])}
    db_session.commit()
    db_session.close()

    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    try:
        command.downgrade(cfg, "d1a5b7c3e260")
    finally:
        command.upgrade(cfg, "head")

    after = {
        r[0]: r[1] for r in db_session.execute(text("SELECT id, branch_id FROM journal_entries"))
    }
    assert after == before
    # Lines follow the header, so every journal still balances per branch.
    unbalanced = db_session.scalar(
        text(
            "SELECT count(*) FROM (SELECT journal_entry_id, branch_id FROM journal_lines "
            "GROUP BY journal_entry_id, branch_id HAVING sum(debit) <> sum(credit)) x"
        )
    )
    assert unbalanced == 0
    movement_nulls = db_session.scalar(
        text("SELECT count(*) FROM stock_movements WHERE branch_id IS NULL")
    )
    assert movement_nulls == 0
    db_session.rollback()


def test_cross_branch_manual_journal_keeps_each_branch_trial_balance_balanced(
    client: TestClient, db_session: Session
) -> None:
    ho = _head_office(db_session)
    make_user(db_session, username="admin1", role=UserRole.ADMIN)
    admin = _client("admin1")
    b2 = _create_branch(admin, "B2")
    expense_acc, bank_acc = _two_accounts(db_session)

    def assert_trial_balances() -> None:
        for bid in (str(ho.id), b2["id"], "all"):
            tb = admin.get("/api/reports/trial-balance", headers={"X-Branch-Id": bid})
            assert tb.status_code == 200, tb.text
            body = tb.json()
            assert body["is_balanced"] is True, (bid, body)
            assert Decimal(body["total_debit"]) == Decimal(body["total_credit"])
        gl = admin.get("/api/accounting/reconcile", headers={"X-Branch-Id": "all"}).json()
        assert gl["is_balanced"] is True and gl["branch_imbalances"] == [], gl

    # HO header; a B2 expense line paid from the HO bank: B2 balances via clearing.
    resp = admin.post(
        "/api/accounting/journal-entries",
        json={
            "entry_date": date.today().isoformat(),
            "memo": "HO pays a B2 expense",
            "lines": [
                {"account_id": str(expense_acc), "debit": "45.50", "branch_id": b2["id"]},
                {"account_id": str(bank_acc), "credit": "45.50"},
            ],
        },
        headers={"X-Branch-Id": str(ho.id)},
    )
    assert resp.status_code == 201, resp.text
    entry = resp.json()
    assert len(entry["lines"]) == 4
    assert_trial_balances()

    rev = admin.post(
        f"/api/accounting/journal-entries/{entry['id']}/reverse",
        json={"reason": "Reverse cross-branch journal"},
        headers={"X-Branch-Id": str(ho.id)},
    )
    assert rev.status_code == 201, rev.text
    assert_trial_balances()
    # After the reversal the clearing account nets to zero on every branch.
    clearing_id = get_system_settings(db_session).default_interbranch_clearing_account_id
    net = db_session.execute(
        select(JournalLine.branch_id, func.sum(JournalLine.debit - JournalLine.credit))
        .where(JournalLine.account_id == clearing_id)
        .group_by(JournalLine.branch_id)
    ).all()
    assert all(Decimal(v) == Decimal("0") for _, v in net), net

    # A user cannot name the clearing account directly.
    bad = admin.post(
        "/api/accounting/journal-entries",
        json={
            "entry_date": date.today().isoformat(),
            "memo": "Direct clearing line",
            "lines": [
                {"account_id": str(clearing_id), "debit": "5"},
                {"account_id": str(bank_acc), "credit": "5"},
            ],
        },
        headers={"X-Branch-Id": str(ho.id)},
    )
    assert bad.status_code == 422, bad.text
