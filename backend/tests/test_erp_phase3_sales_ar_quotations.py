"""Phase 3 ERP tests: Quotations, Invoices (Standalone & Shipment-linked), Payments, Returns."""

import uuid
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import (
    ItemType,
    MovementType,
    QuotationStatus,
    RecipientType,
    ReturnCondition,
    SalesInvoiceStatus,
    SerialStatus,
    UserRole,
)
from app.main import app
from app.models.accounting import Account
from app.models.catalogue import Location
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import SerialUnit
from app.services.accounting_service import bootstrap_accounting_defaults
from tests.conftest import login_client, make_user


def _make_role_client(username: str) -> TestClient:
    tc = TestClient(app)
    tc.headers.update(login_client(tc, username))
    return tc


def _acc_id(db: Session, code: str) -> str:
    acc = db.scalar(select(Account).where(Account.code == code))
    assert acc is not None
    return str(acc.id)


def _assert_all_reconciled(admin_c: TestClient) -> None:
    gl = admin_c.get("/api/accounting/reconcile")
    assert gl.status_code == 200, gl.text
    gl_d = gl.json()
    assert gl_d["is_balanced"] is True, gl_d
    assert gl_d["accounts_reconciled"] is True, gl_d
    assert Decimal(gl_d["inventory_gl_variance"]) == Decimal("0"), gl_d

    ar = admin_c.get("/api/sales/reconcile")
    assert ar.status_code == 200, ar.text
    ar_d = ar.json()
    assert ar_d["is_ar_reconciled"] is True, ar_d
    assert ar_d["is_sni_reconciled"] is True, ar_d


def _seed_opening_stock(
    admin_c: TestClient,
    db: Session,
    *,
    sku: str,
    name: str,
    qty: str,
    unit_cost: str,
    selling_price: str,
    item_type: ItemType = ItemType.FINISHED_DEVICE,
    is_serialized: bool = False,
    serials: list[str] | None = None,
) -> tuple[dict, str]:
    bootstrap_accounting_defaults(db)
    db.commit()
    main_loc = db.scalar(select(Location).where(Location.code == "MAIN"))
    assert main_loc is not None

    it = admin_c.post(
        "/api/items",
        json={
            "sku": sku,
            "name": name,
            "item_type": item_type.value,
            "unit_of_measure": "pcs",
            "is_serialized": is_serialized,
            "unit_cost": unit_cost,
            "selling_price": selling_price,
        },
    )
    assert it.status_code == 201, it.text
    item_data = it.json()

    if item_type != ItemType.SERVICE and Decimal(qty) > 0:
        ser_col = ";".join(serials) if serials else ""
        csv_text = (
            f"sku,warehouse_code,quantity,unit_cost,serial_numbers\n"
            f"{sku},MAIN,{qty},{unit_cost},{ser_col}\n"
        )
        imp = admin_c.post(
            "/api/setup/import/opening-stock",
            json={"csv_content": csv_text},
        )
        assert imp.status_code == 201, imp.text

    return item_data, str(main_loc.id)


def _create_customer(
    admin_c: TestClient, *, name: str, credit_limit: str | None = None
) -> dict:
    payload: dict = {
        "recipient_type": RecipientType.CUSTOMER.value,
        "name": name,
        "company_name": f"{name} Ltd",
        "payment_terms_days": 15,
        "initial_address": {
            "label": "HQ",
            "address_line": "100 Commerce Way",
            "city": "Dhaka",
            "country": "Bangladesh",
            "is_default": True,
        },
    }
    if credit_limit is not None:
        payload["credit_limit"] = credit_limit
    res = admin_c.post("/api/recipients", json=payload)
    assert res.status_code == 201, res.text
    return res.json()


def test_quotation_conversion_discounts_credit_limit_and_payments(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="s_admin", role=UserRole.ADMIN)
    make_user(db_session, username="s_mgr", role=UserRole.INVENTORY_MANAGER)
    admin_c = _make_role_client("s_admin")
    mgr_c = _make_role_client("s_mgr")

    cust = _create_customer(admin_c, name="Alpha Retail", credit_limit="180.00")
    device, loc_id = _seed_opening_stock(
        admin_c,
        db_session,
        sku="FD-SALES-01",
        name="POS Terminal Pro",
        qty="10",
        unit_cost="20.00",
        selling_price="50.00",
    )
    svc_resp = admin_c.post(
        "/api/items",
        json={
            "sku": "SVC-SAAS-12M",
            "name": "Annual Cloud Subscription",
            "item_type": ItemType.SERVICE.value,
            "unit_of_measure": "year",
            "is_recurring": True,
            "billing_period_months": 12,
            "unit_cost": "0",
            "selling_price": "120.00",
        },
    )
    assert svc_resp.status_code == 201, svc_resp.text
    svc = svc_resp.json()

    # Quotation: 2 devices @ $50 with 10% discount ($90 net) + 1yr service @ $120 = $210 total
    q_resp = mgr_c.post(
        "/api/sales/quotations",
        json={
            "customer_id": cust["id"],
            "location_id": loc_id,
            "terms": "Net 15",
            "lines": [
                {"item_id": device["id"], "quantity": "2", "discount_percent": "10"},
                {"item_id": svc["id"], "quantity": "1"},
            ],
        },
    )
    assert q_resp.status_code == 201, q_resp.text
    quote = q_resp.json()
    assert quote["status"] == QuotationStatus.DRAFT.value
    assert Decimal(quote["subtotal"]) == Decimal("220.0000")
    assert Decimal(quote["discount_total"]) == Decimal("10.0000")
    assert Decimal(quote["total"]) == Decimal("210.0000")

    # Zero stock or GL effect from Quotation
    bal_before = db_session.scalar(
        select(InventoryBalance.quantity_on_hand).where(
            InventoryBalance.item_id == uuid.UUID(device["id"])
        )
    )
    assert bal_before == Decimal("10")
    _assert_all_reconciled(admin_c)

    # Convert to Draft Invoice (manager allowed to convert as draft)
    conv_draft = mgr_c.post(
        f"/api/sales/quotations/{quote['id']}/convert-to-invoice",
        headers={"Idempotency-Key": "qt-conv-draft-1"},
        json={"post_immediately": False},
    )
    assert conv_draft.status_code == 201, conv_draft.text
    inv_id = conv_draft.json()["id"]

    # Duplicate conversion blocked (409) & editing converted quotation blocked (409)
    dup_conv = mgr_c.post(
        f"/api/sales/quotations/{quote['id']}/convert-to-invoice",
        json={"post_immediately": False},
    )
    assert dup_conv.status_code == 409
    assert (
        mgr_c.patch(
            f"/api/sales/quotations/{quote['id']}", json={"notes": "edit after"}
        ).status_code
        == 409
    )

    # Credit Limit Control (4.a): Invoice total ($210) > customer credit_limit ($180)
    assert mgr_c.post(f"/api/sales/invoices/{inv_id}/post", json={}).status_code == 403
    assert admin_c.post(f"/api/sales/invoices/{inv_id}/post", json={}).status_code == 409

    post_ok = admin_c.post(
        f"/api/sales/invoices/{inv_id}/post",
        json={
            "allow_credit_limit_override": True,
            "credit_limit_override_reason": "Approved launch order for Alpha Retail",
        },
    )
    assert post_ok.status_code == 200, post_ok.text
    inv = post_ok.json()
    assert inv["status"] == SalesInvoiceStatus.POSTED.value
    assert inv["credit_limit_overridden"] is True
    assert Decimal(inv["total_cogs"]) == Decimal("40.0000")

    # Verify stock deducted by 2 (10 -> 8) & customer subscription created
    db_session.expire_all()
    bal_after = db_session.scalar(
        select(InventoryBalance.quantity_on_hand).where(
            InventoryBalance.item_id == uuid.UUID(device["id"])
        )
    )
    assert bal_after == Decimal("8")

    # Partial payment ($100) then final payment ($110)
    bank_id = _acc_id(db_session, "1010")
    p1 = admin_c.post(
        "/api/sales/payments",
        headers={"Idempotency-Key": "cp-1"},
        json={
            "customer_id": cust["id"],
            "deposit_account_id": bank_id,
            "payment_method": "bank_transfer",
            "allocations": [{"invoice_id": inv_id, "amount_applied": "100.00"}],
        },
    )
    assert p1.status_code == 201, p1.text
    inv_mid = admin_c.get(f"/api/sales/invoices/{inv_id}").json()
    assert inv_mid["status"] == SalesInvoiceStatus.PARTIALLY_PAID.value
    assert Decimal(inv_mid["balance_due"]) == Decimal("110.0000")

    # Reversing invoice blocked while payment exists
    assert (
        admin_c.post(
            f"/api/sales/invoices/{inv_id}/reverse",
            json={"reason": "Should fail while paid"},
        ).status_code
        == 409
    )

    p2 = admin_c.post(
        "/api/sales/payments",
        json={
            "customer_id": cust["id"],
            "deposit_account_id": bank_id,
            "payment_method": "cash",
            "allocations": [{"invoice_id": inv_id, "amount_applied": "110.00"}],
        },
    )
    assert p2.status_code == 201, p2.text
    cust_ar = admin_c.get("/api/sales/customers").json()
    assert Decimal(cust_ar[0]["open_ar_balance"]) == Decimal("0")
    _assert_all_reconciled(admin_c)

    # Reverse P2 -> invoice returns to partially_paid ($110 due)
    rev_p2 = admin_c.post(
        f"/api/sales/payments/{p2.json()['id']}/reverse",
        json={"reason": "Bounced cash receipt entry"},
    )
    assert rev_p2.status_code == 200, rev_p2.text
    inv_reopened = admin_c.get(f"/api/sales/invoices/{inv_id}").json()
    assert inv_reopened["status"] == SalesInvoiceStatus.PARTIALLY_PAID.value
    assert Decimal(inv_reopened["balance_due"]) == Decimal("110.0000")
    _assert_all_reconciled(admin_c)


def test_shipment_linked_invoice_no_double_deduction_and_reversal(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="shp_admin", role=UserRole.ADMIN)
    admin_c = _make_role_client("shp_admin")

    cust = _create_customer(admin_c, name="Beta Logistics")
    device, loc_id = _seed_opening_stock(
        admin_c,
        db_session,
        sku="FD-SHP-INV",
        name="Kiosk Unit V2",
        qty="5",
        unit_cost="100.00",
        selling_price="250.00",
        is_serialized=True,
        serials=["SN-SHP-01", "SN-SHP-02", "SN-SHP-03", "SN-SHP-04", "SN-SHP-05"],
    )

    # Create & Confirm Shipment 1 for 2 units -> deducts stock (5 -> 3), posts Dr SNI / Cr Inv
    sh1 = admin_c.post(
        "/api/shipments",
        json={
            "recipient_id": cust["id"],
            "address_id": cust["addresses"][0]["id"],
            "source_location_id": loc_id,
            "items": [
                {
                    "item_id": device["id"],
                    "quantity": "2",
                    "serial_numbers": ["SN-SHP-01", "SN-SHP-02"],
                }
            ],
        },
    ).json()
    conf1 = admin_c.post(
        f"/api/shipments/{sh1['id']}/confirm",
        headers={"Idempotency-Key": "conf-sh1"},
    )
    assert conf1.status_code == 200, conf1.text
    _assert_all_reconciled(admin_c)

    # Also test Create -> Confirm -> Cancel Shipment 2 restores stock & SNI
    sh2 = admin_c.post(
        "/api/shipments",
        json={
            "recipient_id": cust["id"],
            "address_id": cust["addresses"][0]["id"],
            "source_location_id": loc_id,
            "items": [
                {
                    "item_id": device["id"],
                    "quantity": "1",
                    "serial_numbers": ["SN-SHP-03"],
                }
            ],
        },
    ).json()
    assert (
        admin_c.post(
            f"/api/shipments/{sh2['id']}/confirm",
            headers={"Idempotency-Key": "conf-sh2"},
        ).status_code
        == 200
    )
    assert (
        admin_c.post(
            f"/api/shipments/{sh2['id']}/cancel",
            json={"reason": "Customer postponed second unit"},
        ).status_code
        == 200
    )
    _assert_all_reconciled(admin_c)

    # Convert confirmed Shipment 1 to Sales Invoice -> MUST NOT deduct stock twice! Stock stays 3!
    inv_resp = admin_c.post(
        "/api/sales/invoices/from-shipment",
        headers={"Idempotency-Key": "inv-from-sh1"},
        json={"shipment_id": sh1["id"], "post_immediately": True},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    inv = inv_resp.json()
    assert inv["shipment_id"] == sh1["id"]
    assert Decimal(inv["total"]) == Decimal("500.0000")
    assert Decimal(inv["total_cogs"]) == Decimal("200.0000")

    # Duplicate invoice from same shipment blocked (409)
    assert (
        admin_c.post(
            "/api/sales/invoices/from-shipment",
            json={"shipment_id": sh1["id"], "post_immediately": True},
        ).status_code
        == 409
    )

    db_session.expire_all()
    bal_qty = db_session.scalar(
        select(InventoryBalance.quantity_on_hand).where(
            InventoryBalance.item_id == uuid.UUID(device["id"])
        )
    )
    assert bal_qty == Decimal("3")
    _assert_all_reconciled(admin_c)

    # Cancelling shipment blocked while invoice is active
    assert (
        admin_c.post(
            f"/api/shipments/{sh1['id']}/cancel",
            json={"reason": "Should fail while invoiced"},
        ).status_code
        == 409
    )

    # Reverse shipment-linked invoice -> AR cleared, SNI (1400) restored to $200, stock stays 3!
    rev = admin_c.post(
        f"/api/sales/invoices/{inv['id']}/reverse",
        json={"reason": "Wrong billing date"},
    )
    assert rev.status_code == 200, rev.text
    assert rev.json()["status"] == SalesInvoiceStatus.REVERSED.value
    _assert_all_reconciled(admin_c)

    # Can re-invoice Shipment 1 after reversal!
    reinv = admin_c.post(
        "/api/sales/invoices/from-shipment",
        json={"shipment_id": sh1["id"], "post_immediately": True},
    )
    assert reinv.status_code == 201, reinv.text
    _assert_all_reconciled(admin_c)


def test_sales_returns_good_vs_defective_historical_cogs_and_reversal(
    client: TestClient, db_session: Session
) -> None:
    _ = client
    make_user(db_session, username="sr_admin", role=UserRole.ADMIN)
    make_user(db_session, username="sr_mgr", role=UserRole.INVENTORY_MANAGER)
    admin_c = _make_role_client("sr_admin")
    mgr_c = _make_role_client("sr_mgr")

    cust = _create_customer(admin_c, name="Gamma Hospitality")
    device, loc_id = _seed_opening_stock(
        admin_c,
        db_session,
        sku="FD-RET-01",
        name="Self-Order Countertop",
        qty="4",
        unit_cost="25.00",
        selling_price="60.00",
        is_serialized=True,
        serials=["SN-SR-01", "SN-SR-02", "SN-SR-03", "SN-SR-04"],
    )

    # Standalone Sales Invoice for all 4 serialized units ($240 revenue, $100 COGS)
    inv = admin_c.post(
        "/api/sales/invoices",
        headers={"Idempotency-Key": "sr-inv-1"},
        json={
            "customer_id": cust["id"],
            "location_id": loc_id,
            "post_immediately": True,
            "lines": [
                {
                    "item_id": device["id"],
                    "quantity": "4",
                    "serial_numbers": ["SN-SR-01", "SN-SR-02", "SN-SR-03", "SN-SR-04"],
                }
            ],
        },
    ).json()
    inv_line_id = inv["lines"][0]["id"]

    # Negative stock check on another invoice (0 left in stock)
    assert (
        admin_c.post(
            "/api/sales/invoices",
            json={
                "customer_id": cust["id"],
                "location_id": loc_id,
                "post_immediately": True,
                "lines": [
                    {"item_id": device["id"], "quantity": "1", "serial_numbers": ["SN-SR-01"]}
                ],
            },
        ).status_code
        in (409, 422)
    )

    # Raw movement reversal blocked for SALES_OUT
    mv = db_session.scalar(
        select(StockMovement).where(StockMovement.movement_type == MovementType.SALES_OUT.value)
    )
    assert mv is not None
    assert (
        admin_c.post(
            f"/api/movements/{mv.id}/reverse", json={"reason": "Attempt bypass"}
        ).status_code
        == 422
    )

    # Receive partial payment $190 first, leaving $50 balance due
    admin_c.post(
        "/api/sales/payments",
        json={
            "customer_id": cust["id"],
            "deposit_account_id": _acc_id(db_session, "1010"),
            "allocations": [{"invoice_id": inv["id"], "amount_applied": "190.00"}],
        },
    )

    # Return 1 GOOD unit ($60 credit, restocked at $25 historical COGS -> IN_STOCK)
    # AND over-credit case: $50 applied to invoice, $10 unapplied customer AR credit
    sr_good = mgr_c.post(
        "/api/sales/returns",
        headers={"Idempotency-Key": "sr-good-1"},
        json={
            "customer_id": cust["id"],
            "sales_invoice_id": inv["id"],
            "location_id": loc_id,
            "reason": "1 unit unopened return",
            "lines": [
                {
                    "sales_invoice_line_id": inv_line_id,
                    "quantity": "1",
                    "condition": ReturnCondition.GOOD_CONDITION.value,
                    "serial_numbers": ["SN-SR-01"],
                }
            ],
        },
    )
    assert sr_good.status_code == 201, sr_good.text
    sr_good_data = sr_good.json()
    assert Decimal(sr_good_data["total_amount"]) == Decimal("60.0000")
    assert Decimal(sr_good_data["total_cogs_restored"]) == Decimal("25.0000")
    assert Decimal(sr_good_data["credit_applied_to_invoice"]) == Decimal("50.0000")

    # Invoice is settled (paid) & Customer has -$10 unapplied credit; AR reconciles 100%
    inv_after_good = admin_c.get(f"/api/sales/invoices/{inv['id']}").json()
    assert inv_after_good["status"] == SalesInvoiceStatus.PAID.value
    su1 = db_session.scalar(select(SerialUnit).where(SerialUnit.serial_number == "SN-SR-01"))
    assert su1 is not None and su1.status == SerialStatus.IN_STOCK.value
    _assert_all_reconciled(admin_c)

    # Return 1 DEFECTIVE unit ($60 credit, serial DAMAGED, NOT restocked, $25 shrinkage 5100)
    sr_def = mgr_c.post(
        "/api/sales/returns",
        json={
            "customer_id": cust["id"],
            "sales_invoice_id": inv["id"],
            "location_id": loc_id,
            "reason": "Touchscreen cracked in transit",
            "lines": [
                {
                    "sales_invoice_line_id": inv_line_id,
                    "quantity": "1",
                    "condition": ReturnCondition.DEFECTIVE.value,
                    "serial_numbers": ["SN-SR-02"],
                }
            ],
        },
    )
    assert sr_def.status_code == 201, sr_def.text
    assert Decimal(sr_def.json()["total_shrinkage_loss"]) == Decimal("25.0000")

    db_session.expire_all()
    bal_now = db_session.scalar(
        select(InventoryBalance.quantity_on_hand).where(
            InventoryBalance.item_id == uuid.UUID(device["id"])
        )
    )
    # Only SN-SR-01 (good) returned to sellable inventory! SN-SR-02 stayed out as DAMAGED.
    assert bal_now == Decimal("1")
    su2 = db_session.scalar(select(SerialUnit).where(SerialUnit.serial_number == "SN-SR-02"))
    assert su2 is not None and su2.status == SerialStatus.DAMAGED.value
    _assert_all_reconciled(admin_c)

    # Reverse Good Sales Return -> SN-SR-01 returns to SHIPPED, stock back to 0
    rev_sr = mgr_c.post(
        f"/api/sales/returns/{sr_good_data['id']}/reverse",
        json={"reason": "Customer kept original unit after all"},
    )
    assert rev_sr.status_code == 200, rev_sr.text
    assert rev_sr.json()["status"] == "reversed"

    db_session.expire_all()
    bal_final = db_session.scalar(
        select(InventoryBalance.quantity_on_hand).where(
            InventoryBalance.item_id == uuid.UUID(device["id"])
        )
    )
    assert bal_final == Decimal("0")
    su1_after = db_session.scalar(select(SerialUnit).where(SerialUnit.serial_number == "SN-SR-01"))
    assert su1_after is not None and su1_after.status == SerialStatus.SHIPPED.value

    # Customer cannot be hard-deleted while referenced
    assert admin_c.delete(f"/api/recipients/{cust['id']}").status_code == 409
    _assert_all_reconciled(admin_c)
