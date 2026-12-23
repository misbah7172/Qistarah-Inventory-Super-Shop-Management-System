"""Regression tests for the ERP Phase 1-4 review findings (ledger integrity & AP SoD).

Each test fails on the pre-fix code:
1. purchase returns priced from client input / credited AP without authority
2. raw stock-movement reversal of a PO receipt
3. reversing a document's journal from the GL (double reversal)
4. direct /inventory/adjust bypassing maker-checker (covered in permission tests too)
5. goods billed before receipt being billed a second time after receipt
6. returns against a bill stranding GRNI
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.domain.enums import JournalSourceType, MovementType, RecipientType, UserRole
from app.models.accounting import JournalLine
from app.models.inventory import StockMovement
from app.schemas.accounting import JournalLineInput
from app.services.accounting_service import create_and_post_journal_entry
from app.services.branch_service import default_branch_id
from app.services.settings_service import get_system_settings
from tests.conftest import make_user
from tests.test_erp_phase2_purchasing_ap_expenses import (
    _assert_all_reconciled,
    _make_role_client,
    _seed_item_and_vendor,
)


def _net(db: Session, account_id: uuid.UUID | None) -> Decimal:
    """Net debit-minus-credit balance of a GL account from posted journal lines."""
    assert account_id is not None
    db.expire_all()
    total = db.scalar(
        select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0)).where(
            JournalLine.account_id == account_id
        )
    )
    return Decimal(total)


def _po(admin_c: TestClient, vendor_id: str, item_id: str, loc_id: str, qty: str, cost: str):  # type: ignore[no-untyped-def]
    po = admin_c.post(
        "/api/purchase-orders",
        json={
            "vendor_id": vendor_id,
            "destination_location_id": loc_id,
            "submit_immediately": True,
            "items": [{"item_id": item_id, "quantity_ordered": qty, "unit_cost": cost}],
        },
    )
    assert po.status_code == 201, po.text
    return po.json()


def _receive(admin_c: TestClient, po: dict, qty: str) -> dict:
    resp = admin_c.post(
        f"/api/purchase-orders/{po['id']}/receive",
        json={"lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": qty}]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_prebilled_goods_settle_on_receipt_and_cannot_be_billed_twice(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="fx_pre_admin", role=UserRole.ADMIN)
    admin_c = _make_role_client("fx_pre_admin")
    vendor, item, loc_id = _seed_item_and_vendor(admin_c, db_session, sku="FX-PRE-01")
    settings = get_system_settings(db_session)

    po = _po(admin_c, vendor["id"], item["id"], loc_id, "10", "5.00")
    # Bill 10 @ 6.00 BEFORE receipt (approved discrepancy) -> Dr Unbilled Clearing 60
    bill1 = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "allow_discrepancy_override": True,
            "discrepancy_override_reason": "Vendor invoices on order",
            "lines": [
                {"po_item_id": po["items"][0]["id"], "quantity": "10", "unit_price": "6.00"}
            ],
        },
    )
    assert bill1.status_code == 201, bill1.text
    assert _net(db_session, settings.default_unbilled_clearing_account_id) == Decimal("60")

    # Receipt settles the pre-billed quantity: clearing back to zero, nothing left in GRNI
    po_after = _receive(admin_c, po, "10")
    rl = po_after["receipts"][0]["lines"][0]
    assert Decimal(rl["quantity_billed"]) == Decimal("10")
    assert _net(db_session, settings.default_unbilled_clearing_account_id) == Decimal("0")
    assert _net(db_session, settings.default_grni_account_id) == Decimal("0")
    # Price difference (6.00 billed vs 5.00 received) lands in PPV
    assert _net(db_session, settings.default_ppv_account_id) == Decimal("10")

    # Billing the same receipt again is a quantity discrepancy (was silently accepted)
    bill2 = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [{"po_receipt_line_id": rl["id"], "quantity": "10", "unit_price": "5.00"}],
        },
    )
    assert bill2.status_code == 409, bill2.text

    # The pre-billed bill was consumed by the receipt; it can no longer be reversed
    rev = admin_c.post(
        f"/api/payables/bills/{bill1.json()['id']}/reverse",
        json={"reason": "Attempt after receipt"},
    )
    assert rev.status_code == 409, rev.text
    _assert_all_reconciled(admin_c)


def test_po_receipt_movement_cannot_be_reversed_raw(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="fx_mv_admin", role=UserRole.ADMIN)
    admin_c = _make_role_client("fx_mv_admin")
    vendor, item, loc_id = _seed_item_and_vendor(admin_c, db_session, sku="FX-MV-01")
    po = _po(admin_c, vendor["id"], item["id"], loc_id, "4", "5.00")
    _receive(admin_c, po, "4")

    mv = db_session.scalar(
        select(StockMovement).where(
            StockMovement.movement_type == MovementType.PURCHASE_RECEIVE.value,
            StockMovement.item_id == uuid.UUID(item["id"]),
        )
    )
    assert mv is not None
    raw = admin_c.post(f"/api/movements/{mv.id}/reverse", json={"reason": "Bypass PO"})
    assert raw.status_code == 409, raw.text
    _assert_all_reconciled(admin_c)


def test_document_journal_cannot_be_reversed_from_gl_or_twice(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    admin = make_user(db_session, username="fx_je_admin", role=UserRole.ADMIN)
    admin_c = _make_role_client("fx_je_admin")
    vendor, item, loc_id = _seed_item_and_vendor(admin_c, db_session, sku="FX-JE-01")
    po = _po(admin_c, vendor["id"], item["id"], loc_id, "2", "5.00")
    po_after = _receive(admin_c, po, "2")
    rl_id = po_after["receipts"][0]["lines"][0]["id"]
    bill = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [{"po_receipt_line_id": rl_id, "quantity": "2", "unit_price": "5.00"}],
        },
    ).json()
    je_id = bill["journal_entry_id"]

    gl_rev = admin_c.post(
        f"/api/accounting/journal-entries/{je_id}/reverse",
        json={"reason": "Reverse bill journal directly"},
    )
    assert gl_rev.status_code == 409, gl_rev.text

    doc_rev = admin_c.post(
        f"/api/payables/bills/{bill['id']}/reverse", json={"reason": "Wrong invoice"}
    )
    assert doc_rev.status_code == 200, doc_rev.text
    _assert_all_reconciled(admin_c)

    # Central guard: any further reversal of the now-REVERSED journal is refused.
    settings = get_system_settings(db_session)
    with pytest.raises(ConflictError):
        create_and_post_journal_entry(
            db_session,
            entry_date=date.today(),
            memo="Second reversal",
            lines=[
                JournalLineInput(
                    account_id=settings.default_ap_account_id,  # type: ignore[arg-type]
                    debit=Decimal("10"),
                    credit=Decimal("0"),
                ),
                JournalLineInput(
                    account_id=settings.default_grni_account_id,  # type: ignore[arg-type]
                    debit=Decimal("0"),
                    credit=Decimal("10"),
                ),
            ],
            source_type=JournalSourceType.REVERSAL,
            source_id=bill["id"],
            actor_id=admin.id,
            branch_id=default_branch_id(db_session),
            reversed_entry_id=uuid.UUID(je_id),
            commit=False,
        )
    db_session.rollback()


def test_purchase_return_pricing_and_vendor_checks_enforce_ap_authority(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="fx_ret_admin", role=UserRole.ADMIN)
    make_user(db_session, username="fx_ret_mgr", role=UserRole.INVENTORY_MANAGER)
    admin_c = _make_role_client("fx_ret_admin")
    mgr_c = _make_role_client("fx_ret_mgr")
    vendor, item, loc_id = _seed_item_and_vendor(admin_c, db_session, sku="FX-RET-01")

    po = _po(admin_c, vendor["id"], item["id"], loc_id, "3", "50.00")
    po_after = _receive(admin_c, po, "3")
    rl_id = po_after["receipts"][0]["lines"][0]["id"]
    bill = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [{"po_receipt_line_id": rl_id, "quantity": "3", "unit_price": "50.00"}],
        },
    ).json()

    base = {
        "vendor_id": vendor["id"],
        "vendor_bill_id": bill["id"],
        "location_id": loc_id,
        "reason": "Defective unit",
    }
    # Inventory manager cannot inflate the AP credit
    inflated = mgr_c.post(
        "/api/payables/purchase-returns",
        json={
            **base,
            "lines": [{"item_id": item["id"], "quantity": "1", "return_unit_cost": "99999"}],
        },
    )
    assert inflated.status_code == 403, inflated.text

    # ...but can return at the billed price (credit = 1 x 50.00)
    ok = mgr_c.post(
        "/api/payables/purchase-returns",
        json={**base, "lines": [{"item_id": item["id"], "quantity": "1"}]},
    )
    assert ok.status_code == 201, ok.text
    assert Decimal(ok.json()["total_amount"]) == Decimal("50")

    # AP posters may override the credit price (e.g. negotiated vendor credit)
    override = admin_c.post(
        "/api/payables/purchase-returns",
        json={
            **base,
            "lines": [{"item_id": item["id"], "quantity": "1", "return_unit_cost": "40.00"}],
        },
    )
    assert override.status_code == 201, override.text
    assert Decimal(override.json()["total_amount"]) == Decimal("40")

    # A receipt line from another vendor cannot be used
    other_vendor = admin_c.post(
        "/api/recipients",
        json={"recipient_type": RecipientType.VENDOR.value, "name": "Other Vendor FX"},
    ).json()
    cross = admin_c.post(
        "/api/payables/purchase-returns",
        json={
            "vendor_id": other_vendor["id"],
            "location_id": loc_id,
            "reason": "Wrong vendor receipt",
            "lines": [{"item_id": item["id"], "po_receipt_line_id": rl_id, "quantity": "1"}],
        },
    )
    assert cross.status_code == 422, cross.text
    _assert_all_reconciled(admin_c)


def test_return_against_bill_releases_billed_qty_so_grni_clears(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="fx_grni_admin", role=UserRole.ADMIN)
    admin_c = _make_role_client("fx_grni_admin")
    vendor, item, loc_id = _seed_item_and_vendor(admin_c, db_session, sku="FX-GRNI-01")
    settings = get_system_settings(db_session)

    po = _po(admin_c, vendor["id"], item["id"], loc_id, "10", "10.00")
    po_after = _receive(admin_c, po, "10")
    rl_id = po_after["receipts"][0]["lines"][0]["id"]

    bill1 = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [{"po_receipt_line_id": rl_id, "quantity": "5", "unit_price": "10.00"}],
        },
    ).json()

    ret = admin_c.post(
        "/api/payables/purchase-returns",
        json={
            "vendor_id": vendor["id"],
            "vendor_bill_id": bill1["id"],
            "location_id": loc_id,
            "reason": "Two billed units faulty",
            "lines": [{"item_id": item["id"], "po_receipt_line_id": rl_id, "quantity": "2"}],
        },
    )
    assert ret.status_code == 201, ret.text

    # 5 unbilled units remain on hand and GRNI holds exactly 50.00 for them
    po_mid = admin_c.get(f"/api/purchase-orders/{po['id']}").json()
    line = po_mid["receipts"][0]["lines"][0]
    assert Decimal(line["quantity_billed"]) == Decimal("3")
    assert _net(db_session, settings.default_grni_account_id) == Decimal("-50")

    # Billing the remaining 5 matches fully (no discrepancy) and clears GRNI to zero
    bill2 = admin_c.post(
        "/api/payables/bills",
        json={
            "vendor_id": vendor["id"],
            "purchase_order_id": po["id"],
            "post_immediately": True,
            "lines": [{"po_receipt_line_id": rl_id, "quantity": "5", "unit_price": "10.00"}],
        },
    )
    assert bill2.status_code == 201, bill2.text
    assert _net(db_session, settings.default_grni_account_id) == Decimal("0")
    _assert_all_reconciled(admin_c)

    # Reversing the return restores the billed quantity exactly
    rev = admin_c.post(
        f"/api/payables/purchase-returns/{ret.json()['id']}/reverse",
        json={"reason": "Vendor rejected the return"},
    )
    assert rev.status_code == 200, rev.text
    po_end = admin_c.get(f"/api/purchase-orders/{po['id']}").json()
    assert Decimal(po_end["receipts"][0]["lines"][0]["quantity_billed"]) == Decimal("10")
    _assert_all_reconciled(admin_c)
