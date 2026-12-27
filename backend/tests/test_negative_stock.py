"""Selling below zero: who may, at which cost, and the cost difference when goods arrive.

Every flow ends with the inventory account equal to the stock value, per branch, to the last
0.0001 (``Neg.check``).
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app.core.exceptions import ConflictError
from app.domain.enums import MovementReferenceType, MovementType
from app.models.accounting import JournalEntry
from app.models.auth import User
from app.models.catalogue import InventoryItem
from app.models.inventory import InventoryBalance, StockMovement
from app.models.settings import AuditLog
from app.models.stock_rules import StockCostSettlement
from app.services.inventory_service import apply_stock_movement, reconcile_balances
from tests.conftest import set_role_permissions
from tests.test_document_posting_characterization import (
    AP,
    AR,
    COGS,
    GRNI,
    INV,
    PPV,
    SALES,
    Shop,
    cr,
    dr,
    shop,
)
from tests.test_reorder_settings import Branches

__all__ = ["shop"]  # fixture
D = Decimal
DIFF, SHRINKAGE = "negative_stock", "inventory_adj"
POLICY = "/api/settings/negative-stock"
ADJUST = "/api/inventory/adjustments"

STOCK_VALUE_BY_BRANCH = text("""
    SELECT l.branch_id, sum(round(b.quantity_on_hand * b.unit_cost, 4)) AS value
    FROM inventory_balances b JOIN locations l ON l.id = b.location_id
    GROUP BY l.branch_id HAVING sum(round(b.quantity_on_hand * b.unit_cost, 4)) <> 0
""")
LEDGER_BY_BRANCH = text("""
    SELECT jl.branch_id, sum(jl.debit - jl.credit) AS value
    FROM journal_lines jl JOIN accounts a ON a.id = jl.account_id
    WHERE a.account_subtype = 'inventory'
    GROUP BY jl.branch_id HAVING sum(jl.debit - jl.credit) <> 0
""")
ENTRIES_NOT_BALANCED_PER_BRANCH = text("""
    SELECT journal_entry_id, branch_id FROM journal_lines
    GROUP BY journal_entry_id, branch_id HAVING sum(debit) <> sum(credit)
""")


class Neg(Branches):
    def allow(self, allow: bool = True) -> None:
        self.ok(POLICY, {"allow": allow, "reason": "Test policy"}, method="PUT")

    def buy(self, item: str, quantity: str, cost: str, **extra: Any) -> Any:
        po = self.order({"item_id": item, "quantity_ordered": quantity, "unit_cost": cost})
        return self.receive(po, {"quantity_received": quantity}, **extra)

    def stocked(self, sku: str = "PAN", quantity: str = "2", cost: str = "100") -> str:
        item = self.item(sku)
        self.buy(item, quantity, cost)
        return item

    def sell(self, item: str, quantity: str, price: str = "150", **extra: Any) -> Any:
        line = {"item_id": item, "quantity": quantity, "unit_price": price}
        return self.invoice(line, **extra)

    def refused(self, method: str, url: str, body: Any = None, status: int = 409) -> str:
        """The call is refused and leaves nothing behind."""
        before = self.snapshot()
        res = self.send(method, url, body)
        assert res.status_code == status, f"{url}: {res.status_code} {res.text}"
        assert self.snapshot() == before
        return str(res.json()["detail"])

    def snapshot(self) -> Any:
        self.db.rollback()
        self.db.expire_all()
        counts = [
            self.db.scalar(select(func.count()).select_from(model))
            for model in (StockMovement, JournalEntry, StockCostSettlement)
        ]
        balances = self.db.execute(
            select(
                InventoryBalance.item_id,
                InventoryBalance.location_id,
                InventoryBalance.quantity_on_hand,
                InventoryBalance.quantity_in_transit,
                InventoryBalance.unit_cost,
            ).where(
                (InventoryBalance.quantity_on_hand != 0)
                | (InventoryBalance.quantity_in_transit != 0)
            ).order_by(InventoryBalance.item_id, InventoryBalance.location_id)
        ).all()
        return counts, balances

    def at_location(self, item: str, location: str | None = None) -> tuple[Decimal, Decimal]:
        self.db.expire_all()
        row = self.db.execute(
            select(InventoryBalance.quantity_on_hand, InventoryBalance.unit_cost).where(
                InventoryBalance.item_id == uuid.UUID(item),
                InventoryBalance.location_id == uuid.UUID(location or self.main),
            )
        ).one()
        return row[0], row[1]

    def last_entry(self) -> Any:
        """Lines of the newest journal, sorted (posting order is not the subject here)."""
        entry = self.db.scalar(select(JournalEntry).order_by(JournalEntry.created_at.desc()))
        assert entry is not None
        return sorted(self.journal(str(entry.id)))

    def check(self, *, drift: str = "0") -> None:
        self.reconcile(inventory_variance=drift)
        assert not self.db.execute(ENTRIES_NOT_BALANCED_PER_BRANCH).all()
        if drift == "0":
            stock, ledger = self.values_by_branch()
            assert stock == ledger

    def values_by_branch(self) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
        self.db.expire_all()
        stock, ledger = (
            {str(r.branch_id): r.value for r in self.db.execute(stmt)}
            for stmt in (STOCK_VALUE_BY_BRANCH, LEDGER_BY_BRANCH)
        )
        return stock, ledger

    def adjust(self, item: str, *, reason: str = "cycle_count", **line: Any) -> Any:
        asked = self.ok(ADJUST, {
            "reason_category": reason, "reason_notes": "Test count",
            "lines": [{"item_id": item, **line}],
        })
        return self.ok(f"{ADJUST}/{asked['id']}/approve", {})


@pytest.fixture()
def neg(shop: Shop) -> Neg:
    out = Neg(shop)
    out.allow()
    return out


@pytest.fixture()
def oversold(neg: Neg) -> tuple[Neg, str, Any]:
    """Example 1 of the plan: 2 pcs at 100, 5 sold at 150."""
    item = neg.stocked()
    invoice = neg.sell(item, "5")
    assert neg.last_entry() == sorted(
        [dr(AR, "750"), cr(SALES, "750"), dr(COGS, "500"), cr(INV, "500")]
    )
    assert neg.at_location(item) == (-3, 100)
    assert neg.balance(INV) == -300
    neg.check()
    return neg, item, invoice


# ------------------------------------------------------------- the examples of the plan


def test_receipt_at_a_higher_cost(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, _invoice = oversold
    receipt = neg.buy(item, "10", "120")
    assert neg.last_entry() == sorted(
        [dr(INV, "1200"), cr(GRNI, "1200"), dr(DIFF, "60"), cr(INV, "60")]
    )
    assert neg.at_location(item) == (7, 120) and neg.balance(INV) == 840
    # True cost of the 5 sold: 2 x 100 + 3 x 120.
    assert neg.balance(COGS) + neg.balance(DIFF) == 560
    settled = neg.db.scalars(select(StockCostSettlement)).one()
    assert (settled.quantity_settled, settled.held_unit_cost, settled.incoming_unit_cost,
            settled.amount) == (3, 100, 120, 60)
    movement = neg.db.get(StockMovement, settled.stock_movement_id)
    assert movement is not None and movement.journal_entry_id is not None
    neg.check()

    # The bill at 125 revalues the 7 in stock; the rest is a price variance (existing rule).
    neg.bill({"po_receipt_line_id": receipt["lines"][0]["id"], "quantity": "10",
              "unit_price": "125"})
    assert neg.last_entry() == sorted(
        [dr(GRNI, "1200"), dr(INV, "35"), dr(PPV, "15"), cr(AP, "1250")]
    )
    assert neg.at_location(item) == (7, 125) and neg.balance(INV) == 875
    neg.check()


def test_receipt_that_does_not_reach_zero(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, _invoice = oversold
    neg.buy(item, "2", "120")
    assert neg.last_entry() == sorted(
        [dr(INV, "240"), cr(GRNI, "240"), dr(DIFF, "40"), cr(INV, "40")]
    )
    assert neg.at_location(item) == (-1, 100)
    neg.check()
    neg.buy(item, "10", "130")
    assert neg.last_entry() == sorted(
        [dr(INV, "1300"), cr(GRNI, "1300"), dr(DIFF, "30"), cr(INV, "30")]
    )
    assert neg.at_location(item) == (9, 130) and neg.balance(INV) == 1170
    neg.check()


def test_receipt_at_a_lower_cost_and_exactly_to_zero(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, _invoice = oversold
    neg.buy(item, "3", "90")
    assert neg.last_entry() == sorted(
        [dr(INV, "270"), cr(GRNI, "270"), dr(INV, "30"), cr(DIFF, "30")]
    )
    assert neg.at_location(item) == (0, 90) and neg.balance(INV) == 0
    neg.buy(item, "7", "90")
    assert neg.at_location(item) == (7, 90) and neg.balance(INV) == 630
    neg.check()


def test_return_invoice_reversal_and_count(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, invoice = oversold
    neg.sales_return(invoice, quantity="1")
    assert neg.at_location(item) == (-2, 100) and neg.balance(DIFF) == 0
    neg.check()

    other = neg.stocked("POT")
    sale = neg.sell(other, "5")
    neg.ok(f"/api/sales/invoices/{sale['id']}/reverse", {"reason": "Wrong customer"})
    assert neg.at_location(other) == (2, 100) and neg.balance(DIFF) == 0
    neg.check()

    # The count finds nothing on the shelf; a part of it can be corrected first.
    neg.adjust(item, direction="increase", quantity="1")
    assert neg.at_location(item) == (-1, 100)
    neg.adjust(item, counted_qty="0")
    assert neg.last_entry() == sorted([dr(INV, "100"), cr(SHRINKAGE, "100")])
    assert neg.at_location(item) == (0, 100) and neg.balance(DIFF) == 0
    neg.check()
    assert neg.db.scalars(select(StockCostSettlement)).all() == []


def test_return_at_another_held_cost(neg: Neg) -> None:
    item = neg.stocked()
    first = neg.sell(item, "3")
    neg.buy(item, "3", "110")
    assert neg.at_location(item) == (2, 110)
    neg.sell(item, "5")
    assert neg.at_location(item) == (-3, 110)
    neg.sales_return(first, quantity="1")
    rows = neg.last_entry()
    assert [r for r in rows if r[0] in (INV, COGS, DIFF)] == sorted(
        [dr(INV, "100"), cr(COGS, "100"), dr(INV, "10"), cr(DIFF, "10")]
    )
    assert neg.at_location(item) == (-2, 110)
    neg.check()


def test_reversal_after_the_receipt_keeps_the_difference(
    oversold: tuple[Neg, str, Any]
) -> None:
    """Known limit: the 60 stays in 5050, and 1,340 / 12 has more than 4 decimals."""
    neg, item, invoice = oversold
    neg.buy(item, "10", "120")
    neg.ok(f"/api/sales/invoices/{invoice['id']}/reverse", {"reason": "Wrong customer"})
    assert neg.at_location(item) == (12, D("111.6667"))
    assert neg.balance(INV) == 1340 and neg.balance(DIFF) == 60
    stock = reconcile_balances(neg.db)
    assert stock.is_reconciled


def test_reversed_purchase_return_settles(neg: Neg) -> None:
    item = neg.item("PAN")
    receipt = neg.buy(item, "5", "100")
    po_id = neg.ok("/api/purchase-orders", method="GET")[0]["id"]
    back = neg.purchase_return(
        item, po={"id": po_id}, po_receipt_line_id=receipt["lines"][0]["id"], quantity="3"
    )
    neg.buy(item, "2", "200")
    neg.sell(item, "5")
    assert neg.at_location(item) == (-1, 150)
    neg.ok(f"/api/payables/purchase-returns/{back['id']}/reverse", {"reason": "Kept them"})
    assert neg.at_location(item) == (2, 100)
    assert neg.balance(DIFF) == -50  # 300 came in, stock went from -150 to 200
    neg.check()


def test_quick_sale_and_fractions(neg: Neg) -> None:
    item = neg.item("RICE", unit_of_measure="kg", whole_units_only=False, selling_price="90")
    neg.buy(item, "1", "33.3333")
    neg.ok("/api/sales/quick-sale", {"lines": [{"item_id": item, "quantity": "2.1257"}]})
    assert neg.at_location(item) == (D("-1.1257"), D("33.3333"))
    neg.check()
    neg.buy(item, "0.7531", "35.7777")
    neg.check()
    neg.buy(item, "4.4449", "36.1111")
    assert neg.at_location(item)[1] == D("36.1111")
    neg.check()
    audit = neg.db.scalars(
        select(AuditLog).where(AuditLog.action == "stock.sold_below_zero")
    ).one()
    assert audit.details["sku"] == "RICE" and audit.details["location"] == "MAIN"
    assert D(audit.details["quantity_after"]) == D("-1.1257")
    assert not any("cost" in key for key in audit.details)


# ----------------------------------------------------------------------- the policy


def test_company_setting_and_item_policy(shop: Shop) -> None:
    neg = Neg(shop)
    item = neg.stocked()
    sale = {"customer_id": neg.customer, "location_id": neg.main, "post_immediately": True,
            "lines": [{"item_id": item, "quantity": "3", "unit_price": "150"}]}

    res = neg.send("POST", "/api/sales/invoices", sale)
    assert res.status_code == 409 and res.json()["code"] == "insufficient_stock"

    def policy(value: str) -> None:
        neg.ok(
            f"/api/items/{item}/negative-stock", {"policy": value, "reason": "Test policy"},
            method="PUT",
        )

    def shown() -> bool:
        return bool(neg.ok(f"/api/items/{item}", method="GET")["negative_stock_allowed"])

    policy("allow")
    assert shown()
    neg.sell(item, "3")
    assert neg.at_location(item) == (-1, 100)
    policy("block")
    neg.allow()
    assert not shown()
    neg.refused("POST", "/api/sales/invoices", sale)
    policy("inherit")
    assert shown()
    neg.sell(item, "3")
    neg.allow(False)
    assert not shown()
    neg.refused("POST", "/api/sales/invoices", sale)
    neg.check()

    listed = neg.ok("/api/items?stock_status=negative", method="GET")["items"]
    assert [i["sku"] for i in listed] == ["PAN"] and listed[0]["negative_location_count"] == 1


def test_only_the_super_admin_changes_the_policy(neg: Neg) -> None:
    item = neg.stocked()
    calls = ((POLICY, {"allow": False, "reason": "Test"}),
             (f"/api/items/{item}/negative-stock", {"policy": "allow", "reason": "Test"}))
    for role in ("owner_admin", "branch_manager", "cashier"):
        http = neg.user(role, neg.ho)
        for url, body in calls:
            assert http.put(url, json=body).status_code == 403, (role, url)
    for url, body in calls:
        assert neg.send("PUT", url, {**body, "reason": "  "}).status_code == 422

    # The general forms do not change it.
    neg.send("PATCH", "/api/settings", {"allow_negative_stock": False, "company_name": "Shop"})
    neg.send("PATCH", f"/api/items/{item}", {"negative_stock_policy": "allow", "name": "Pan"})
    assert neg.ok("/api/settings", method="GET")["allow_negative_stock"] is True
    assert neg.ok(f"/api/items/{item}", method="GET")["negative_stock_policy"] == "inherit"

    neg.ok(f"/api/items/{item}/negative-stock", {"policy": "block", "reason": "Too dear"},
           method="PUT")
    neg.ok(f"/api/items/{item}/negative-stock", {"policy": "block", "reason": "Again"},
           method="PUT")
    neg.allow(False)
    neg.db.expire_all()
    rows = {
        log.action: log.details for log in neg.db.scalars(
            select(AuditLog).where(AuditLog.action.in_(
                ["settings.negative_stock", "item.negative_stock_policy"]
            )).order_by(AuditLog.created_at)
        )
    }
    assert rows["settings.negative_stock"] == {
        "from": True, "to": False, "reason": "Test policy"
    }
    assert rows["item.negative_stock_policy"] == {
        "sku": "PAN", "from": "inherit", "to": "block", "reason": "Too dear"
    }


def test_items_that_never_go_below_zero(neg: Neg) -> None:
    serial = neg.item("PHONE", is_serialized=True, unit_cost="100")
    part = neg.item("PART", item_type="component", unit_cost="100")
    neg.buy(part, "2", "100")
    for item in (serial, part):
        assert neg.send(
            "PUT", f"/api/items/{item}/negative-stock", {"policy": "allow", "reason": "Test"}
        ).status_code == 422
        neg.refused("POST", "/api/sales/invoices", {
            "customer_id": neg.customer, "location_id": neg.main, "post_immediately": True,
            "lines": [{"item_id": item, "quantity": "3", "unit_price": "150"}],
        })
    # Also not when the policy was set before the item got serial numbers.
    neg.db.execute(update(InventoryItem).values(negative_stock_policy="allow"))
    neg.db.commit()
    assert neg.ok(f"/api/items/{serial}", method="GET")["negative_stock_allowed"] is False

    reserved = neg.stocked("RESERVED", "5")
    neg.db.execute(
        update(InventoryBalance)
        .where(InventoryBalance.item_id == uuid.UUID(reserved))
        .values(quantity_reserved=1)
    )
    neg.db.commit()
    neg.refused("POST", "/api/sales/invoices", {
        "customer_id": neg.customer, "location_id": neg.main, "post_immediately": True,
        "lines": [{"item_id": reserved, "quantity": "6", "unit_price": "150"}],
    })


def test_no_cost_price_is_refused(neg: Neg) -> None:
    item = neg.item("NEW")
    body = {
        "customer_id": neg.customer, "location_id": neg.main, "post_immediately": True,
        "lines": [{"item_id": item, "quantity": "2", "unit_price": "150"}],
    }
    assert "no cost price" in neg.refused("POST", "/api/sales/invoices", body, 422)
    neg.ok(f"/api/items/{item}", {"unit_cost": "80"}, method="PATCH")
    neg.ok("/api/sales/invoices", body)
    assert neg.at_location(item) == (-2, 80)  # never stocked: the cost of the item is held
    neg.check()
    neg.buy(item, "2", "85")
    assert neg.at_location(item) == (0, 85) and neg.balance(DIFF) == 10
    neg.check()


# ------------------------------------------------- never below zero, policy switched on


def _dispatch(neg: Neg) -> tuple[str, str, Any]:
    item = neg.stocked()
    return item, "/api/transfers", {
        "source_location_id": neg.main, "dest_location_id": neg.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "3"}],
    }


def _purchase_return(neg: Neg) -> tuple[str, str, Any]:
    item = neg.item("PAN")
    receipt = neg.buy(item, "5", "100")
    neg.sell(item, "4")
    po = neg.ok("/api/purchase-orders", method="GET")[0]
    return item, "/api/payables/purchase-returns", {
        "vendor_id": neg.vendor, "purchase_order_id": po["id"], "location_id": neg.main,
        "reason": "Vendor return",
        "lines": [{"item_id": item, "quantity": "3",
                   "po_receipt_line_id": receipt["lines"][0]["id"]}],
    }


def _late_approval(direction: str) -> Callable[[Neg], tuple[str, str, Any]]:
    def build(neg: Neg) -> tuple[str, str, Any]:
        item = neg.stocked("PAN", "5")
        asked = neg.ok(ADJUST, {
            "reason_category": "damaged", "reason_notes": "Broken in the shop",
            "lines": [{"item_id": item, "direction": direction, "quantity": "4"}],
        })
        neg.sell(item, "3")
        return item, f"{ADJUST}/{asked['id']}/approve", {}
    return build


def _return_reversal(neg: Neg) -> tuple[str, str, Any]:
    item = neg.stocked()
    back = neg.sales_return(neg.sell(item, "2"), quantity="2")
    neg.sell(item, "2")
    return item, f"/api/sales/returns/{back['id']}/reverse", {"reason": "Mistake"}


def _increase_reversal(neg: Neg) -> tuple[str, str, Any]:
    item = neg.stocked()
    done = neg.adjust(item, direction="increase", quantity="3")
    neg.sell(item, "5")
    return item, f"{ADJUST}/{done['id']}/reverse", {"reason": "Mistake"}


def _movement(neg: Neg, item: str) -> str:
    movement_id = neg.db.scalar(
        select(StockMovement.id).where(StockMovement.item_id == uuid.UUID(item))
        .order_by(StockMovement.created_at).limit(1)
    )
    neg.db.rollback()
    return str(movement_id)


def _receipt_reversal(neg: Neg) -> tuple[str, str, Any]:
    item = neg.item("PAN")
    neg.stock_in(neg.ho, neg.main, item, "2")
    movement = _movement(neg, item)
    neg.sell(item, "1")
    return item, f"/api/movements/{movement}/reverse", {"reason": "Mistake"}


@pytest.mark.parametrize("build", [
    _dispatch, _purchase_return, _late_approval("decrease"),
    _late_approval("defect_scrap"), _return_reversal, _increase_reversal, _receipt_reversal,
])
def test_other_movements_never_go_below_zero(
    neg: Neg, build: Callable[[Neg], tuple[str, str, Any]]
) -> None:
    item, url, body = build(neg)
    neg.refused("POST", url, body)
    assert neg.at_location(item)[0] >= 0


def test_request_and_delete_never_go_below_zero(neg: Neg) -> None:
    item = neg.item("PAN")
    neg.stock_in(neg.ho, neg.main, item, "2")
    movement = _movement(neg, item)
    for direction in ("decrease", "defect_scrap"):
        res = neg.send("POST", ADJUST, {
            "reason_category": "damaged", "reason_notes": "Broken", "lines": [
                {"item_id": item, "direction": direction, "quantity": "3"}
            ],
        })
        assert res.status_code == 409, res.text
    neg.sell(item, "1")
    neg.refused("DELETE", f"/api/movements/{movement}")


# ------------------------------------------ paths that bring goods in while below zero


def test_paths_without_settlement_are_refused(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, _invoice = oversold
    neg.refused("POST", "/api/inventory/receive", {
        "item_id": item, "location_id": neg.main, "quantity": "5", "unit_cost": "100",
    })
    csv = "sku,location_code,quantity,unit_cost\nPAN,MAIN,10,120\n"
    detail = neg.refused("POST", "/api/setup/import/opening-stock", {"csv_content": csv})
    assert "below zero" in detail
    neg.refused("DELETE", f"/api/movements/{_movement(neg, item)}")
    neg.check()


def test_reversed_decrease_without_settlement_is_refused(neg: Neg) -> None:
    """The adjustment and the raw movement went out at 100; the held cost is 110 now."""
    item = neg.stocked("PAN", "3")
    out = neg.adjust(item, direction="decrease", quantity="1")
    neg.buy(item, "2", "115")
    neg.sell(item, "6")
    assert neg.at_location(item) == (-2, D("107.5"))
    detail = neg.refused("POST", f"{ADJUST}/{out['id']}/reverse", {"reason": "Found it"})
    assert "below zero" in detail
    neg.check()
    # At the held cost there is no difference, so the reversal goes through.
    same = neg.stocked("POT", "3")
    out = neg.adjust(same, direction="decrease", quantity="1")
    neg.sell(same, "4")
    neg.ok(f"{ADJUST}/{out['id']}/reverse", {"reason": "Found it"})
    assert neg.at_location(same) == (-1, 100)
    neg.check()


def test_released_shipment_return_is_refused(neg: Neg) -> None:
    item = neg.stocked("PAN", "3")
    customer = neg.ok("/api/recipients", {
        "recipient_type": "customer", "name": "Far away",
        "initial_address": {
            "label": "HQ", "address_line": "1 Road", "city": "Dhaka", "country": "BD",
        },
    })
    shipment = neg.ok("/api/shipments", {
        "recipient_id": customer["id"], "address_id": customer["addresses"][0]["id"],
        "items": [{"item_id": item, "quantity": "1"}],
    })
    url = f"/api/shipments/{shipment['id']}"
    neg.ok(f"{url}/confirm")
    neg.ok(f"{url}/dispatch", {})
    neg.ok(f"{url}/status", {"status": "delivered"})
    back = neg.ok(f"{url}/return", {
        "reason": "Refused", "items": [
            {"item_id": item, "quantity": "1", "condition": "good_condition"}
        ],
    })
    returned = back["returns"][0]["items"][0]["id"]
    neg.buy(item, "2", "120")
    neg.sell(item, "6")
    assert neg.at_location(item) == (-2, 110)
    detail = neg.refused(
        "POST", f"{url}/return-items/{returned}/release", {"action": "release_to_stock"}
    )
    assert "below zero" in detail


def test_engine_refuses_a_caller_without_a_list(oversold: tuple[Neg, str, Any]) -> None:
    """What any new or forgotten path gets (assembly and disassembly pass no list either)."""
    neg, item, _invoice = oversold
    db = neg.db
    user = db.scalar(select(User).limit(1))
    row = db.get(InventoryItem, uuid.UUID(item))
    assert user is not None and row is not None
    with pytest.raises(ConflictError, match="below zero"):
        apply_stock_movement(
            db, item=row, location_id=uuid.UUID(neg.main), quantity_delta=D(5),
            movement_type=MovementType.ASSEMBLY_OUTPUT, performed_by=user.id,
            reference_type=MovementReferenceType.RECEIPT, reference_id="X", unit_cost=D(120),
        )
    db.rollback()


def test_transfer_receipts_settle_in_the_receiving_branch(neg: Neg) -> None:
    item = neg.item("OIL", unit_of_measure="kg", whole_units_only=False)
    neg.buy(item, "10", "33.3333")
    # B2 sold 4 at a cost of 30.
    neg.at(neg.b2, "PUT", f"/api/items/{item}/negative-stock",
           {"policy": "inherit", "reason": "Nothing changes"})
    po = neg.at(neg.b2, "POST", "/api/purchase-orders", {
        "vendor_id": neg.vendor, "destination_location_id": neg.b2_loc,
        "submit_immediately": True,
        "items": [{"item_id": item, "quantity_ordered": "1", "unit_cost": "30"}],
    }, 201)
    neg.at(neg.b2, "POST", f"/api/purchase-orders/{po['id']}/receive", {
        "lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": "1"}],
    })
    neg.at(neg.b2, "POST", "/api/sales/invoices", {
        "customer_id": neg.customer, "location_id": neg.b2_loc, "post_immediately": True,
        "lines": [{"item_id": item, "quantity": "5", "unit_price": "50"}],
    }, 201)
    assert neg.at_location(item, neg.b2_loc) == (-4, 30)
    neg.check()

    transfer = neg.at(neg.ho, "POST", "/api/transfers", {
        "source_location_id": neg.main, "dest_location_id": neg.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "7.0007"}],
    }, 201)
    line = transfer["lines"][0]["id"]
    for quantity in ("2.3335", "2.3337", "2.3335"):  # still below, over zero, above
        neg.at(neg.b2, "POST", f"/api/transfers/{transfer['id']}/receive", {
            "lines": [{"transfer_line_id": line, "quantity_received": quantity}],
        })
        stock, ledger = neg.values_by_branch()
        # Fractions of 33.3333 above zero round as they always did; settling adds nothing.
        exact = quantity != "2.3335" or neg.at_location(item, neg.b2_loc)[0] < 0
        assert abs(stock[neg.b2] - ledger[neg.b2]) <= (0 if exact else D("0.0001"))
        assert not neg.db.execute(ENTRIES_NOT_BALANCED_PER_BRANCH).all()
    assert neg.at_location(item, neg.b2_loc) == (D("3.0007"), D("33.3333"))
    settled = neg.db.scalars(select(StockCostSettlement)).all()
    assert len(settled) == 2 and {str(s.branch_id) for s in settled} == {neg.b2}
    assert sum(s.amount for s in settled) == neg.balance(DIFF)
    assert abs(neg.balance(DIFF) - D("13.3332")) <= D("0.0002")  # 4 x 3.3333


def test_cancelled_transfer_settles_in_the_source_branch(neg: Neg) -> None:
    item = neg.stocked("PAN", "4")
    transfer = neg.ok("/api/transfers", {
        "source_location_id": neg.main, "dest_location_id": neg.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "3"}],
    })
    neg.buy(item, "1", "150")
    neg.sell(item, "4")
    assert neg.at_location(item) == (-2, 125)
    done = neg.ok(f"/api/transfers/{transfer['id']}/cancel", {"reason": "Truck broke"})
    assert done["status"] == "cancelled"
    assert neg.at_location(item) == (1, 100)
    assert neg.balance(DIFF) == -50  # 300 came back, stock went from -250 to 100
    moved = neg.db.scalar(
        select(StockMovement).where(StockMovement.movement_type == "reversal")
    )
    assert moved is not None and moved.journal_entry_id is not None
    neg.check()


def test_goods_of_no_value_still_settle(neg: Neg) -> None:
    """No dispatch or invoice journal to reverse, but a cost difference to post."""
    item = neg.item("GIFT")
    neg.buy(item, "9", "0")
    free = neg.sell(item, "2", "0")
    assert free["journal_entry_id"] is None
    transfer = neg.ok("/api/transfers", {
        "source_location_id": neg.main, "dest_location_id": neg.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "7"}],
    })
    neg.ok(f"/api/items/{item}", {"unit_cost": "50"}, method="PATCH")
    neg.sell(item, "3")
    assert neg.at_location(item) == (-3, 50)
    neg.ok(f"/api/sales/invoices/{free['id']}/reverse", {"reason": "Wrong customer"})
    assert neg.last_entry() == sorted([dr(INV, "100"), cr(DIFF, "100")])
    assert neg.at_location(item) == (-1, 50)
    neg.check()
    neg.ok(f"/api/transfers/{transfer['id']}/cancel", {"reason": "Not needed"})
    assert neg.last_entry() == sorted([dr(INV, "50"), cr(DIFF, "50")])
    assert neg.at_location(item) == (6, 0)
    neg.check()


def test_receipt_in_a_closed_period_changes_nothing(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, _invoice = oversold
    today = datetime.now(UTC).date()
    po = neg.order({"item_id": item, "quantity_ordered": "10", "unit_cost": "120"})
    years = neg.ok("/api/accounting/fiscal-years", method="GET")
    for period in (p for year in years for p in year["periods"]):
        if period["start_date"] <= today.isoformat() <= period["end_date"]:
            neg.ok(f"/api/accounting/periods/{period['id']}/close", {"reason": "Month end"})
    neg.refused("POST", f"/api/purchase-orders/{po['id']}/receive", {
        "lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": "10"}],
    })
    assert neg.at_location(item) == (-3, 100)


# ----------------------------------------------------------------- reports and costs


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    return {k for v in value for k in _keys(v)} if isinstance(value, list) else set()


def test_reports_and_hidden_costs(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, _invoice = oversold
    below = neg.ok("/api/reports/negative-stock", method="GET")
    assert [(r["sku"], D(str(r["on_hand"]))) for r in below] == [("PAN", -3)]
    neg.buy(item, "10", "120")
    assert neg.ok("/api/reports/negative-stock", method="GET") == []
    costs = neg.ok("/api/reports/negative-stock-costs", method="GET")
    assert len(costs) == 1 and D(str(costs[0]["settlement_amount"])) == neg.balance(DIFF) == 60

    set_role_permissions(
        neg.db, "branch_manager", add={"reports:read", "audit:read"}, remove={"costs:read"}
    )
    http: TestClient = neg.user("branch_manager", neg.ho)
    for url in ("/api/reports/negative-stock", "/api/reports/negative-stock-costs"):
        res = http.get(url)
        assert res.status_code == 200, res.text
        for row in res.json():
            for key in ("held_unit_cost", "incoming_unit_cost", "settlement_amount",
                        "cost_value", "unit_cost", "stock_value"):
                assert row.get(key) is None, (url, key)
        assert "120" not in http.get(f"{url}?export=csv").text
    logs = [log for log in http.get("/api/settings/audit-logs?limit=500").json()
            if log["action"] == "stock.sold_below_zero"]
    assert len(logs) == 1 and not any("cost" in k for k in _keys(logs[0]["details"]))
