"""Exact journals of base-unit purchase, sales and return documents.

Written against the code before pack units (phase 33) and kept as the reference: a document
entered in the base unit must go on posting exactly these lines. The only expectation that
changed is marked "Phase 33".
"""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import UserRole
from app.main import app
from app.models.accounting import Account, JournalLine
from app.models.catalogue import Location
from app.models.inventory import InventoryBalance
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    get_settings_for_account_resolution,
    reconcile_general_ledger,
)
from app.services.inventory_service import reconcile_balances
from app.services.payables_service import reconcile_payables
from app.services.sales_service import reconcile_receivables
from app.services.transfer_service import reconcile_transfers
from tests.conftest import login_client, make_user

INV, IN_TRANSIT, GRNI, AP, AR = "inventory", "inventory_in_transit", "grni", "ap", "ar"
SALES, SALES_RET, COGS = "sales", "sales_returns", "cogs"
PPV, CLEARING = "ppv", "unbilled_clearing"
JournalRows = list[tuple[str, str, str]]


class Shop:
    """Small API driver: one admin, one vendor, one customer, the MAIN location."""

    def __init__(self, db: Session) -> None:
        self.db = db
        bootstrap_accounting_defaults(db)
        db.commit()
        make_user(db, username="shop_admin", role=UserRole.ADMIN)
        self.http = TestClient(app)
        self.http.headers.update(login_client(self.http, "shop_admin"))
        self.main = str(db.scalar(select(Location.id).where(Location.code == "MAIN")))
        self.vendor = self.ok(
            "/api/recipients", {"recipient_type": "vendor", "name": "Vendor"}
        )["id"]
        self.customer = self.ok(
            "/api/recipients", {"recipient_type": "customer", "name": "Customer"}
        )["id"]
        self.keys = {
            account_id: key
            for key, account_id in get_settings_for_account_resolution(db).items()
            if account_id is not None
        }

    def send(self, method: str, url: str, body: Any = None) -> Any:
        return self.http.request(method, url, json=body)

    def ok(self, url: str, body: Any = None, *, method: str = "POST") -> Any:
        res = self.send(method, url, body)
        assert res.status_code in (200, 201), f"{url}: {res.status_code} {res.text}"
        return res.json()

    def item(self, sku: str, **extra: Any) -> str:
        body = {"sku": sku, "name": sku, "unit_cost": "0", **extra}
        return str(self.ok("/api/items", body)["id"])

    def order(self, *items: dict[str, Any], **extra: Any) -> Any:
        return self.ok(
            "/api/purchase-orders",
            {
                "vendor_id": self.vendor,
                "destination_location_id": self.main,
                "submit_immediately": True,
                "items": list(items),
                **extra,
            },
        )

    def receive(self, po: Any, *lines: dict[str, Any], **extra: Any) -> Any:
        """Receive into the order's lines (in order); returns the new receipt."""
        known = {r["id"] for r in po.get("receipts", [])}
        body = [
            {"po_item_id": po["items"][i]["id"], **line} for i, line in enumerate(lines)
        ]
        out = self.ok(f"/api/purchase-orders/{po['id']}/receive", {"lines": body, **extra})
        po["receipts"] = out["receipts"]
        return next(r for r in out["receipts"] if r["id"] not in known)

    def bill(self, *lines: dict[str, Any], **extra: Any) -> Any:
        return self.ok(
            "/api/payables/bills",
            {
                "vendor_id": self.vendor,
                "post_immediately": True,
                "allow_discrepancy_override": True,
                "discrepancy_override_reason": "Test override",
                "lines": list(lines),
                **extra,
            },
        )

    def invoice(self, *lines: dict[str, Any], **extra: Any) -> Any:
        return self.ok(
            "/api/sales/invoices",
            {
                "customer_id": self.customer,
                "location_id": self.main,
                "post_immediately": True,
                "lines": list(lines),
                **extra,
            },
        )

    def sales_return(self, invoice: Any, **line: Any) -> Any:
        return self.ok(
            "/api/sales/returns",
            {
                "customer_id": self.customer,
                "sales_invoice_id": invoice["id"],
                "reason": "Customer return",
                "lines": [{"sales_invoice_line_id": invoice["lines"][0]["id"], **line}],
            },
        )

    def purchase_return(self, item_id: str, bill: Any = None, po: Any = None, **line: Any) -> Any:
        return self.ok(
            "/api/payables/purchase-returns",
            {
                "vendor_id": self.vendor,
                "vendor_bill_id": bill["id"] if bill else None,
                "purchase_order_id": po["id"] if po else None,
                "location_id": self.main,
                "reason": "Vendor return",
                "lines": [{"item_id": item_id, **line}],
            },
        )

    def journal(self, entry_id: str | None) -> JournalRows:
        """(account, debit, credit) of every line, in posting order."""
        assert entry_id is not None
        self.db.expire_all()
        rows = self.db.scalars(
            select(JournalLine)
            .where(JournalLine.journal_entry_id == uuid.UUID(entry_id))
            .order_by(JournalLine.line_no)
        ).all()
        return [(self.keys[r.account_id], str(r.debit), str(r.credit)) for r in rows]

    def balance(self, key: str) -> Decimal:
        self.db.expire_all()
        account_id = next(i for i, k in self.keys.items() if k == key)
        account = self.db.get(Account, account_id)
        assert account is not None
        return account.current_balance

    def stock(self, item_id: str) -> tuple[str, str]:
        self.db.expire_all()
        bal = self.db.scalar(
            select(InventoryBalance).where(InventoryBalance.item_id == uuid.UUID(item_id))
        )
        assert bal is not None
        return str(bal.quantity_on_hand), str(bal.unit_cost)

    def reconcile(self, *, inventory_variance: str = "0") -> None:
        """Every control account ties to its subledger."""
        self.db.expire_all()
        gl = reconcile_general_ledger(self.db)
        assert gl.is_balanced and gl.accounts_reconciled, gl
        assert gl.inventory_gl_variance == Decimal(inventory_variance), gl
        ap = reconcile_payables(self.db)
        assert ap.is_ap_reconciled and ap.is_grni_reconciled and ap.is_advances_reconciled, ap
        assert ap.is_clearing_reconciled, ap
        ar = reconcile_receivables(self.db)
        assert ar.is_ar_reconciled and ar.is_sni_reconciled, ar
        stock = reconcile_balances(self.db)
        assert stock.is_reconciled, stock
        transfers = reconcile_transfers(self.db)
        assert transfers.is_reconciled, transfers


@pytest.fixture()
def shop(client: TestClient, db_session: Session) -> Shop:
    _ = client
    return Shop(db_session)


def dr(account: str, amount: str) -> tuple[str, str, str]:
    return account, f"{Decimal(amount):.4f}", "0.0000"


def cr(account: str, amount: str) -> tuple[str, str, str]:
    return account, "0.0000", f"{Decimal(amount):.4f}"


def test_receipt_and_bill_with_price_change(shop: Shop) -> None:
    item = shop.item("CHAR-1")
    po = shop.order({"item_id": item, "quantity_ordered": "10", "unit_cost": "10"})
    receipt = shop.receive(po, {"quantity_received": "10"})
    assert shop.journal(receipt["journal_entry_id"]) == [dr(INV, "100"), cr(GRNI, "100")]
    # 4 of the 10 are sold, so 6 of 10 price differences go to stock and 4 to PPV.
    shop.invoice({"item_id": item, "quantity": "4", "unit_price": "20"})
    line = receipt["lines"][0]["id"]
    bill = shop.bill({"po_receipt_line_id": line, "quantity": "10", "unit_price": "12"})
    assert shop.journal(bill["journal_entry_id"]) == [
        dr(GRNI, "100"),
        dr(INV, "12"),
        dr(PPV, "8"),
        cr(AP, "120"),
    ]
    assert shop.stock(item) == ("6.0000", "12.0000")
    shop.reconcile()

    reversed_bill = shop.ok(f"/api/payables/bills/{bill['id']}/reverse", {"reason": "Wrong"})
    assert shop.journal(reversed_bill["reversal_journal_entry_id"]) == [
        cr(GRNI, "100"),
        cr(INV, "12"),
        cr(PPV, "8"),
        dr(AP, "120"),
    ]
    shop.reconcile()


def test_fractional_bill_rounds_the_line_once(shop: Shop) -> None:
    item = shop.item("CHAR-KG", unit_of_measure="kg")
    po = shop.order({"item_id": item, "quantity_ordered": "2.5555", "unit_cost": "3.3333"})
    receipt = shop.receive(po, {"quantity_received": "2.5555"})
    assert shop.journal(receipt["journal_entry_id"]) == [dr(INV, "8.5182"), cr(GRNI, "8.5182")]
    bill = shop.bill(
        {
            "po_receipt_line_id": receipt["lines"][0]["id"],
            "quantity": "2.5555",
            "unit_price": "3.3333",
        }
    )
    assert shop.journal(bill["journal_entry_id"]) == [dr(GRNI, "8.5182"), cr(AP, "8.5182")]
    shop.reconcile()


def test_overbilled_receipt_then_later_receipt(shop: Shop) -> None:
    item = shop.item("CHAR-2")
    po = shop.order({"item_id": item, "quantity_ordered": "10", "unit_cost": "10"})
    first = shop.receive(po, {"quantity_received": "6"})
    bill = shop.bill(
        {"po_receipt_line_id": first["lines"][0]["id"], "quantity": "10", "unit_price": "11"}
    )
    assert shop.journal(bill["journal_entry_id"]) == [
        dr(GRNI, "60"),
        dr(CLEARING, "44"),
        dr(INV, "6"),
        cr(AP, "110"),
    ]
    second = shop.receive(po, {"quantity_received": "4"})
    assert shop.journal(second["journal_entry_id"]) == [
        dr(INV, "40"),
        cr(CLEARING, "44"),
        dr(PPV, "4"),
    ]
    assert shop.balance(CLEARING) == 0
    shop.reconcile()


def test_billed_before_receipt_in_two_receipts(shop: Shop) -> None:
    item = shop.item("CHAR-3")
    po = shop.order({"item_id": item, "quantity_ordered": "9", "unit_cost": "7"})
    bill = shop.bill(
        {"po_item_id": po["items"][0]["id"], "quantity": "7", "unit_price": "7.3333"}
    )
    assert shop.journal(bill["journal_entry_id"]) == [dr(CLEARING, "51.3331"), cr(AP, "51.3331")]
    first = shop.receive(po, {"quantity_received": "3"})
    assert shop.journal(first["journal_entry_id"]) == [
        dr(INV, "21"),
        cr(CLEARING, "21.9999"),
        dr(PPV, "0.9999"),
    ]
    second = shop.receive(po, {"quantity_received": "6"})
    assert shop.journal(second["journal_entry_id"]) == [
        dr(INV, "42"),
        cr(CLEARING, "29.3332"),
        dr(PPV, "1.3332"),
        cr(GRNI, "14"),
    ]
    assert shop.balance(CLEARING) == 0
    shop.reconcile()


def test_reversing_a_bill_with_excess(shop: Shop) -> None:
    item = shop.item("CHAR-4")
    po = shop.order({"item_id": item, "quantity_ordered": "10", "unit_cost": "10"})
    receipt = shop.receive(po, {"quantity_received": "6"})
    bill = shop.bill(
        {
            "po_receipt_line_id": receipt["lines"][0]["id"],
            "quantity": "10",
            "unit_price": "10.0001",
        }
    )
    assert shop.journal(bill["journal_entry_id"]) == [
        dr(GRNI, "60"),
        dr(CLEARING, "40.0004"),
        dr(INV, "0.0006"),
        cr(AP, "100.0010"),
    ]
    reversed_bill = shop.ok(f"/api/payables/bills/{bill['id']}/reverse", {"reason": "Wrong"})
    assert shop.journal(reversed_bill["reversal_journal_entry_id"]) == [
        cr(GRNI, "60"),
        cr(CLEARING, "40.0004"),
        cr(INV, "0.0006"),
        dr(AP, "100.0010"),
    ]
    assert shop.balance(CLEARING) == shop.balance(AP) == 0
    shop.reconcile()


def test_purchase_returns_before_and_after_billing(shop: Shop) -> None:
    item = shop.item("CHAR-5")
    po = shop.order({"item_id": item, "quantity_ordered": "10", "unit_cost": "10"})
    receipt = shop.receive(po, {"quantity_received": "10"})
    unbilled = shop.purchase_return(item, po=po, quantity="2")
    assert shop.journal(unbilled["journal_entry_id"]) == [dr(GRNI, "20"), cr(INV, "20")]
    shop.invoice({"item_id": item, "quantity": "4", "unit_price": "20"})
    bill = shop.bill(
        {"po_receipt_line_id": receipt["lines"][0]["id"], "quantity": "8", "unit_price": "12"}
    )
    # Stock is 4 @ 12 now.
    credit = shop.purchase_return(item, bill, quantity="3")
    assert shop.journal(credit["journal_entry_id"]) == [dr(AP, "36"), cr(INV, "36")]
    # A typed price stays quantity x that price; the difference is price variance.
    typed = shop.purchase_return(item, bill, quantity="1", return_unit_cost="11.5")
    assert shop.journal(typed["journal_entry_id"]) == [
        dr(AP, "11.5"),
        cr(INV, "12"),
        dr(PPV, "0.5"),
    ]
    shop.reconcile()
    undone = shop.ok(
        f"/api/payables/purchase-returns/{credit['id']}/reverse", {"reason": "Undo"}
    )
    assert sorted(shop.journal(undone["reversal_journal_entry_id"])) == sorted(
        [cr(AP, "36"), dr(INV, "36")]
    )
    shop.reconcile()


def _stock_twelve(shop: Shop, sku: str) -> str:
    item = shop.item(sku)
    po = shop.order({"item_id": item, "quantity_ordered": "12", "unit_cost": "50"})
    shop.receive(po, {"quantity_received": "12"})
    return item


def test_sale_with_discount_and_return(shop: Shop) -> None:
    item = _stock_twelve(shop, "CHAR-6")
    invoice = shop.invoice(
        {"item_id": item, "quantity": "10", "unit_price": "80", "discount_percent": "10"}
    )
    assert shop.journal(invoice["journal_entry_id"]) == [
        dr(AR, "720"),
        dr(COGS, "500"),
        cr(INV, "500"),
        cr(SALES, "720"),
    ]
    back = shop.sales_return(invoice, quantity="4")
    assert shop.journal(back["journal_entry_id"]) == [
        dr(INV, "200"),
        cr(COGS, "200"),
        dr(SALES_RET, "288"),
        cr(AR, "288"),
    ]
    typed = shop.sales_return(invoice, quantity="2", return_unit_price="70")
    assert shop.journal(typed["journal_entry_id"])[2:] == [dr(SALES_RET, "140"), cr(AR, "140")]
    shop.reconcile()


def test_full_return_of_a_line_that_does_not_divide(shop: Shop) -> None:
    item = _stock_twelve(shop, "CHAR-7")
    invoice = shop.invoice(
        {"item_id": item, "quantity": "12", "unit_price": "100", "discount_amount": "200"}
    )
    back = shop.sales_return(invoice, quantity="12")
    # Phase 33: the credit is the line total. It was 12 x 83.3333 = 999.9996 before, which left
    # 0.0004 on the customer's account after a full return.
    assert shop.journal(back["journal_entry_id"])[2:] == [
        dr(SALES_RET, "1000"),
        cr(AR, "1000"),
    ]
    assert shop.balance(AR) == 0
    shop.reconcile()
