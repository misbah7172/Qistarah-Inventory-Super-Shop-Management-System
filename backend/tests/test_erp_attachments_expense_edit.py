"""Document attachments (WebP optimization, monthly vendor/client folders, permissions)
and editing posted expenses (in-place details vs reverse-and-replace)."""

import io
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.domain.enums import RecipientType, UserRole
from app.main import app
from app.models.accounting import Account, JournalEntry
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import login_client, make_user

D = Decimal


def _client(username: str) -> TestClient:
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    return tc


def _acc_id(db: Session, code: str) -> str:
    acc = db.scalar(select(Account).where(Account.code == code))
    assert acc is not None, f"Account {code} not seeded"
    return str(acc.id)


def _balance(db: Session, code: str) -> Decimal:
    db.expire_all()
    acc = db.scalar(select(Account).where(Account.code == code))
    assert acc is not None
    return D(acc.current_balance)


def _png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def attachments_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(get_settings(), "attachments_dir_raw", str(tmp_path))
    return tmp_path


def _expense_payload(db: Session, *, amount: str, notes: str, payee: str = "City Power") -> dict:
    return {
        "payee_name": payee,
        "payment_account_id": _acc_id(db, "1010"),
        "expense_date": "2026-12-05",
        "reference_number": "RCPT-1",
        "notes": notes,
        "lines": [{"account_id": _acc_id(db, "6000"), "amount": amount}],
    }


def test_edit_posted_expense_in_place_or_reverse_and_replace(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="exp_admin", role=UserRole.ADMIN)
    make_user(db_session, username="exp_mgr", role=UserRole.INVENTORY_MANAGER)
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    admin, mgr = _client("exp_admin"), _client("exp_mgr")
    bank_before = _balance(db_session, "1010")

    created = admin.post(
        "/api/expenses",
        json=_expense_payload(db_session, amount="1000.00", notes="Electricity Sep\nMeter 44"),
    )
    assert created.status_code == 201, created.text
    exp = created.json()
    # No line description sent: the first line of the expense description is used.
    assert exp["lines"][0]["description"] == "Electricity Sep"
    journals_after_create = db_session.scalar(select(func.count()).select_from(JournalEntry))

    # 1) Descriptive change only -> same expense, edited in place, no new journal.
    body = _expense_payload(db_session, amount="1000.00", notes="Electricity September 2026")
    body["reference_number"] = "RCPT-1A"
    same = admin.put(f"/api/expenses/{exp['id']}", json=body)
    assert same.status_code == 200, same.text
    assert same.json()["id"] == exp["id"]
    assert same.json()["status"] == "posted"
    assert same.json()["notes"] == "Electricity September 2026"
    assert same.json()["reference_number"] == "RCPT-1A"
    assert (
        db_session.scalar(select(func.count()).select_from(JournalEntry))
        == journals_after_create
    )

    # Permissions: inventory managers cannot edit expenses.
    assert mgr.put(f"/api/expenses/{exp['id']}", json=body).status_code == 403

    # 2) Amount change -> original reversed, corrected expense posted and linked.
    body = _expense_payload(db_session, amount="1200.00", notes="Electricity Sep (corrected)")
    body["edit_reason"] = "Wrong amount typed"
    replaced = admin.put(f"/api/expenses/{exp['id']}", json=body)
    assert replaced.status_code == 200, replaced.text
    new = replaced.json()
    assert new["id"] != exp["id"]
    assert new["status"] == "posted"
    assert D(new["total_amount"]) == D("1200")
    assert new["replaces_expense_number"] == exp["expense_number"]

    old = admin.get(f"/api/expenses/{exp['id']}").json()
    assert old["status"] == "reversed"
    assert old["replaced_by_expense_number"] == new["expense_number"]
    assert new["expense_number"] in old["reversal_reason"]
    assert "Wrong amount typed" in old["reversal_reason"]

    # Net effect on the bank is only the corrected amount; the ledger still balances.
    assert _balance(db_session, "1010") == bank_before - D("1200")
    gl = admin.get("/api/accounting/reconcile").json()
    assert gl["is_balanced"] is True, gl
    assert gl["accounts_reconciled"] is True, gl

    # A reversed (replaced) expense can no longer be edited.
    assert admin.put(f"/api/expenses/{exp['id']}", json=body).status_code == 409


def test_attachments_webp_folders_permissions_and_follow_edits(
    client: TestClient, db_session: Session, attachments_dir: Path
) -> None:
    _ = client
    make_user(db_session, username="att_admin", role=UserRole.ADMIN)
    make_user(db_session, username="att_viewer", role=UserRole.VIEWER)
    make_user(db_session, username="att_op", role=UserRole.OPERATOR)
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    admin, viewer, op = _client("att_admin"), _client("att_viewer"), _client("att_op")

    exp = admin.post(
        "/api/expenses",
        json=_expense_payload(db_session, amount="500.00", notes="Toner", payee="Rahman Office"),
    ).json()
    url = f"/api/attachments/documents/expense/{exp['id']}"

    # Image -> WebP, long edge capped at 2400 px, stored in 2026-12/vendors/<payee>/.
    original = _png(3600, 1200)
    up = admin.post(url, files={"file": ("receipt.png", original, "image/png")})
    assert up.status_code == 201, up.text
    img = up.json()
    assert img["content_type"] == "image/webp"
    assert (img["width"], img["height"]) == (2400, 800)
    assert img["original_size_bytes"] == len(original)
    assert img["period"] == "2026-12"
    assert img["party_type"] == "vendor"
    assert img["party_name"] == "Rahman Office"
    stored = list((attachments_dir / "2026-12" / "vendors" / "Rahman-Office").glob("*.webp"))
    assert len(stored) == 1
    with Image.open(stored[0]) as check:
        assert check.format == "WEBP"

    # PDFs are kept as-is; anything else is rejected.
    pdf = admin.post(url, files={"file": ("bill.pdf", b"%PDF-1.4\n%test\n", "application/pdf")})
    assert pdf.status_code == 201, pdf.text
    assert pdf.json()["content_type"] == "application/pdf"
    bad = admin.post(url, files={"file": ("x.html", b"<script>alert(1)</script>", "text/html")})
    assert bad.status_code == 422

    # Serving: correct type, inline, nosniff.
    got = admin.get(img["file_url"])
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/webp"
    assert got.headers["x-content-type-options"] == "nosniff"

    # Folder browser: month -> vendors -> payee, with both files.
    folders = admin.get("/api/attachments/folders").json()
    month = next(f for f in folders if f["period"] == "2026-12")
    assert {"party_name": "Rahman Office", "file_count": 2} in month["vendors"]
    assert month["clients"] == []
    listing = admin.get(
        "/api/attachments/browse",
        params={"period": "2026-12", "party_type": "vendor", "party_name": "Rahman Office"},
    ).json()
    assert len(listing) == 2

    # Viewer can read expense files but not delete; operator (no expenses:read) sees nothing.
    assert viewer.get(url).status_code == 200
    assert viewer.delete(img["file_url"]).status_code == 403
    assert op.get(url).status_code == 403
    assert op.get(img["file_url"]).status_code == 403
    assert op.get("/api/attachments/folders").json() == []

    # Soft delete hides it but keeps the file on disk.
    assert admin.delete(pdf.json()["file_url"]).status_code == 204
    assert len(admin.get(url).json()) == 1
    assert len(list(attachments_dir.rglob("*.pdf"))) == 1

    # Editing the expense financially moves its attachments to the corrected expense.
    body = _expense_payload(db_session, amount="550.00", notes="Toner", payee="Rahman Office")
    new = admin.put(f"/api/expenses/{exp['id']}", json=body).json()
    assert admin.get(url).json() == []
    moved = admin.get(f"/api/attachments/documents/expense/{new['id']}").json()
    assert [a["document_number"] for a in moved] == [new["expense_number"]]


def test_vendor_bill_attachment_goes_to_vendor_folder(
    client: TestClient, db_session: Session, attachments_dir: Path
) -> None:
    _ = client
    make_user(db_session, username="bill_admin", role=UserRole.ADMIN)
    bootstrap_accounting_defaults(db_session)
    db_session.commit()
    admin = _client("bill_admin")
    vendor = admin.post(
        "/api/recipients",
        json={"recipient_type": RecipientType.VENDOR.value, "name": "Delta Cable Co."},
    ).json()
    bill = admin.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "bill_date": "2026-11-20",
            "vendor_invoice_number": "DC-889",
            "lines": [
                {"account_id": _acc_id(db_session, "6000"), "description": "Cables",
                 "quantity": "1", "unit_price": "300.00"}
            ],
        },
    )
    assert bill.status_code == 201, bill.text
    up = admin.post(
        f"/api/attachments/documents/vendor_bill/{bill.json()['id']}",
        files={"file": ("invoice.jpg", _png(800, 600), "image/jpeg")},
    )
    assert up.status_code == 201, up.text
    assert up.json()["document_number"] == bill.json()["bill_number"]
    assert list((attachments_dir / "2026-11" / "vendors" / "Delta-Cable-Co").glob("*.webp"))
    # Unknown document -> 404.
    missing = admin.post(
        "/api/attachments/documents/vendor_bill/00000000-0000-0000-0000-000000000000",
        files={"file": ("invoice.jpg", _png(10, 10), "image/jpeg")},
    )
    assert missing.status_code == 404
