"""Defects found in the reviews of the stock rules (phase 2d), one section per finding."""

import re
import threading
import time
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.domain.branch_scope import BranchScope
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.inventory import StockMovement
from app.models.stock_rules import StockCostSettlement
from app.schemas.inventory import AdjustStockRequest, TransferStockRequest
from app.schemas.payables import PurchaseReturnReverseRequest
from app.schemas.sales import (
    SalesInvoiceCreateRequest,
    SalesInvoicePostRequest,
    SalesInvoiceReverseRequest,
    SalesReturnReverseRequest,
)
from app.services.accounting_service import bootstrap_accounting_defaults
from app.services.expense_return_service import reverse_purchase_return
from app.services.inventory_service import adjust_stock, transfer_stock
from app.services.sales_return_service import reverse_sales_return
from app.services.sales_service import (
    create_sales_invoice,
    post_sales_invoice,
    reverse_sales_invoice,
)
from app.services.settings_service import get_system_settings
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_concurrent_stock import receipt, sale
from tests.test_document_posting_characterization import COGS, INV, cr, dr, shop
from tests.test_negative_stock import ADJUST, DIFF, Neg, neg, oversold

__all__ = ["actor", "neg", "oversold", "shop"]  # fixtures
D = Decimal
SETTINGS = "/api/settings"


def movements(neg: Neg, item: str, kind: str) -> list[str]:
    """Ids of the item's movements of a type, oldest first."""
    ids = neg.db.scalars(
        select(StockMovement.id)
        .where(StockMovement.item_id == uuid.UUID(item), StockMovement.movement_type == kind)
        .order_by(StockMovement.created_at)
    ).all()
    neg.db.rollback()
    return [str(i) for i in ids]


def reported(neg: Neg) -> Decimal:
    rows = neg.at(
        "all", "GET",
        f"/api/reports/negative-stock-costs?start_date={date.today().year}-01-01"
        f"&end_date={date.today().year}-12-31",
    )
    return sum((D(r["settlement_amount"]) for r in rows), D(0))


def books(neg: Neg, difference: str) -> None:
    """Stock equals the ledger, and the report equals the balance of 5050."""
    neg.check()
    assert neg.balance(DIFF) == D(difference)
    assert reported(neg) == D(difference)


def below_zero_at_110(neg: Neg, sku: str = "PAN") -> tuple[str, Any]:
    """On hand -3 at a held cost of 110, and an invoice of 1 pc sold at 100."""
    item = neg.stocked(sku)
    first = neg.sell(item, "1")
    neg.buy(item, "1", "120")
    neg.sell(item, "5")
    assert neg.at_location(item) == (-3, 110)
    return item, first


# ------------------------------------------------------- 1. deleting ledger movements


def test_reversal_movement_cannot_be_deleted(neg: Neg) -> None:
    item = neg.stocked("PAN", "10")
    invoice = neg.sell(item, "5")
    neg.ok(f"/api/sales/invoices/{invoice['id']}/reverse", {"reason": "Wrong customer"})
    [reversal] = movements(neg, item, "reversal")
    neg.refused("DELETE", f"/api/movements/{reversal}")
    assert neg.at_location(item) == (10, 100) and neg.balance(INV) == 1000
    neg.check()


def test_reversal_with_a_cost_difference_cannot_be_deleted(
    oversold: tuple[Neg, str, Any]
) -> None:
    neg, item, _invoice = oversold
    neg.ok(f"/api/items/{item}", {"unit_cost": "100"}, method="PATCH")
    other, first = below_zero_at_110(neg, "POT")
    neg.ok(f"/api/sales/invoices/{first['id']}/reverse", {"reason": "Wrong customer"})
    assert neg.db.scalars(select(StockCostSettlement)).one().amount == -10
    [reversal] = movements(neg, other, "reversal")
    neg.refused("DELETE", f"/api/movements/{reversal}")
    books(neg, "-10")


def test_movement_with_a_cost_difference_gives_409(neg: Neg) -> None:
    """Also when the movement has no journal of its own (rows from before the fix)."""
    item, first = below_zero_at_110(neg)
    neg.sales_return(first, quantity="1")
    row = neg.db.scalars(select(StockCostSettlement)).one()
    movement = neg.db.get(StockMovement, row.stock_movement_id)
    assert movement is not None
    movement.journal_entry_id, movement.movement_type = None, "purchase_receive"
    neg.db.commit()
    neg.refused("DELETE", f"/api/movements/{movement.id}")
    # Such a row still shows in the report, on the day it was made.
    assert reported(neg) == -10


def test_one_leg_of_a_transfer_cannot_be_undone(neg: Neg, actor: Actor) -> None:
    item = neg.stocked("PAN", "10")
    shelf = neg.at(
        neg.ho, "POST", "/api/locations", {"code": "MAIN2", "name": "Second store"}, 201
    )["id"]
    # The old direct transfer: its endpoint is switched off, its rows are still in databases.
    transfer_stock(neg.db, TransferStockRequest.model_validate({
        "item_id": item, "source_location_id": neg.main, "dest_location_id": shelf,
        "quantity": "4", "reason": "Move",
    }), **actor.args)
    neg.ok("/api/transfers", {
        "source_location_id": neg.main, "dest_location_id": neg.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "2"}],
    })
    legs = movements(neg, item, "transfer_out") + movements(neg, item, "transfer_in")
    assert len(legs) == 3
    for leg in legs:
        neg.refused("DELETE", f"/api/movements/{leg}")
        neg.refused("POST", f"/api/movements/{leg}/reverse", {"reason": "Mistake"}, 422)
    neg.check()


def test_reversed_raw_receipt_stays(neg: Neg) -> None:
    item = neg.item("PAN")
    neg.stock_in(neg.ho, neg.main, item, "2")
    [received] = movements(neg, item, "purchase_receive")
    neg.ok(f"/api/movements/{received}/reverse", {"reason": "Mistake"})
    [reversal] = movements(neg, item, "reversal")
    for movement in (reversal, received):
        detail = neg.refused("DELETE", f"/api/movements/{movement}")
        assert "first" not in detail  # no advice that cannot be followed


# ---------------------------------------- 2. and 3. journal links, report and reversals


def test_report_equals_5050_after_every_settling_path(neg: Neg) -> None:
    # Goods receipt of an order.
    pan, first = below_zero_at_110(neg)
    neg.buy(pan, "1", "130")
    books(neg, "20")
    # Sales return.
    back = neg.sales_return(first, quantity="1")
    books(neg, "10")
    neg.buy(pan, "2", "110")
    # Its reversal.
    neg.ok(f"/api/sales/returns/{back['id']}/reverse", {"reason": "Mistake"})
    books(neg, "20")

    # Reversal of an invoice.
    pot, invoice = below_zero_at_110(neg, "POT")
    neg.ok(f"/api/sales/invoices/{invoice['id']}/reverse", {"reason": "Wrong customer"})
    books(neg, "10")

    # Reversal of a purchase return.
    jug = neg.item("JUG")
    receipt_ = neg.buy(jug, "5", "100")
    po = next(
        p for p in neg.ok("/api/purchase-orders", method="GET")
        if any(r["id"] == receipt_["id"] for r in neg.ok(
            f"/api/purchase-orders/{p['id']}", method="GET")["receipts"])
    )
    returned = neg.purchase_return(
        jug, po=po, po_receipt_line_id=receipt_["lines"][0]["id"], quantity="3"
    )
    neg.buy(jug, "2", "200")
    neg.sell(jug, "5")
    neg.ok(f"/api/payables/purchase-returns/{returned['id']}/reverse", {"reason": "Kept them"})
    books(neg, "-40")

    # Cancelled transfer, and a transfer received in another branch.
    for step, total in (("cancel", "-90"), ("receive", "-90")):
        cup = neg.stocked(f"CUP{step}", "4")
        transfer = neg.ok("/api/transfers", {
            "source_location_id": neg.main, "dest_location_id": neg.b2_loc,
            "dispatch_immediately": True, "lines": [{"item_id": cup, "quantity": "3"}],
        })
        if step == "cancel":
            neg.buy(cup, "1", "150")
            neg.sell(cup, "4")
            neg.ok(f"/api/transfers/{transfer['id']}/cancel", {"reason": "Truck broke"})
        else:
            neg.at(neg.b2, "POST", f"/api/transfers/{transfer['id']}/receive", {
                "lines": [{"transfer_line_id": transfer["lines"][0]["id"],
                           "quantity_received": "3"}],
            })
        books(neg, total)

    # Every reversal that posted a journal knows it.
    loose = neg.db.scalars(
        select(StockMovement).where(
            StockMovement.movement_type == "reversal", StockMovement.journal_entry_id.is_(None)
        )
    ).all()
    assert loose == []


def test_cancelled_shipment_links_its_movements(neg: Neg) -> None:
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
    neg.ok(f"{url}/cancel", {"reason": "Not needed"})
    [reversal] = movements(neg, item, "reversal")
    movement = neg.db.get(StockMovement, uuid.UUID(reversal))
    assert movement is not None and movement.journal_entry_id is not None
    neg.check()


@pytest.mark.parametrize(("cost", "stock_value", "difference"), [
    ("110", "220", "0"),   # the example of the review
    ("130", "260", "60"),  # the 3 that were sold really cost 130
    ("90", "180", "-60"),
])
def test_reversed_sales_return_that_settled(
    neg: Neg, cost: str, stock_value: str, difference: str
) -> None:
    item, first = below_zero_at_110(neg)
    back = neg.sales_return(first, quantity="1")
    assert neg.balance(DIFF) == -10
    neg.buy(item, "5", cost)
    neg.ok(f"/api/sales/returns/{back['id']}/reverse", {"reason": "Mistake"})
    assert neg.at_location(item) == (2, D(cost))
    assert neg.balance(INV) == D(stock_value)
    books(neg, difference)
    moved = D(cost) - 100
    side = (dr(DIFF, str(moved)), cr(INV, str(moved))) if moved > 0 else (
        dr(INV, str(-moved)), cr(DIFF, str(-moved)))
    rows = [r for r in neg.last_entry() if r[0] in (INV, COGS, DIFF)]
    assert rows == sorted([dr(COGS, "100"), cr(INV, "100"), *side])


def test_reversed_return_that_went_over_zero(neg: Neg) -> None:
    """3 come back at 100 while 1 is missing at 110; reversed when stock stands at 100."""
    item = neg.stocked("PAN", "4")
    first = neg.sell(item, "3")
    neg.buy(item, "1", "120")
    neg.sell(item, "3")
    assert neg.at_location(item) == (-1, 110)
    back = neg.sales_return(first, quantity="3")
    assert neg.at_location(item) == (2, 100)
    books(neg, "-10")
    url = f"/api/sales/returns/{back['id']}/reverse"
    neg.refused("POST", url, {"reason": "Mistake"})
    neg.buy(item, "5", "100")
    neg.ok(url, {"reason": "Mistake"})
    # The missing one is now one of the five that cost 100: the 10 less stays right.
    assert neg.at_location(item) == (4, 100) and neg.balance(INV) == 400
    books(neg, "-10")


def test_return_at_the_held_cost_is_reversed_at_a_new_cost(oversold: tuple[Neg, str, Any]) -> None:
    neg, item, invoice = oversold
    back = neg.sales_return(invoice, quantity="1")
    books(neg, "0")
    neg.buy(item, "5", "130")
    books(neg, "60")
    neg.ok(f"/api/sales/returns/{back['id']}/reverse", {"reason": "Mistake"})
    assert neg.at_location(item) == (2, 130)
    books(neg, "90")


@pytest.mark.parametrize("path", ["request", "direct"])
def test_reversed_increase_made_below_zero(neg: Neg, actor: Actor, path: str) -> None:
    item, _first = below_zero_at_110(neg)
    if path == "request":
        url = f"{ADJUST}/{neg.adjust(item, direction='increase', quantity='1')['id']}/reverse"
    else:
        done = adjust_stock(neg.db, AdjustStockRequest.model_validate({
            "item_id": item, "direction": "increase", "quantity": "1", "reason": "Found one",
        }), **actor.args)
        url = f"/api/movements/{done.id}/reverse"
    neg.buy(item, "5", "130")
    books(neg, "40")
    neg.ok(url, {"reason": "Mistake"})
    assert neg.at_location(item) == (2, 130) and neg.balance(INV) == 260
    books(neg, "60")


def test_purchase_return_of_goods_that_settled(oversold: tuple[Neg, str, Any]) -> None:
    """The goods leave at the cost they have now; the settled part stays with the 3 sold."""
    neg, item, _invoice = oversold
    received = neg.buy(item, "10", "120")
    po = neg.ok("/api/purchase-orders", method="GET")[0]
    neg.purchase_return(
        item, po=po, po_receipt_line_id=received["lines"][0]["id"], quantity="5"
    )
    assert neg.at_location(item) == (2, 120) and neg.balance(INV) == 240
    books(neg, "60")


# ------------------------------------------------------------- 4. the two new accounts


def own_account(neg: Neg, code: str, kind: str = "cogs", subtype: str = "cogs") -> str:
    return str(neg.ok("/api/accounting/accounts", {
        "code": code, "name": f"Own {code}", "account_type": kind, "account_subtype": subtype,
    })["id"])


def test_own_accounts_with_these_codes_are_not_wired(neg: Neg) -> None:
    db = neg.db
    settings = get_system_settings(db)
    settings.default_samples_account_id = settings.default_negative_stock_account_id = None
    for code in ("6300", "5050"):
        account = db.scalar(select(Account).where(Account.code == code))
        assert account is not None
        account.is_system = False  # same type and subtype, but made by a user
    db.commit()
    bootstrap_accounting_defaults(db)
    db.expire_all()
    assert settings.default_samples_account_id is None
    assert settings.default_negative_stock_account_id is None


def test_new_defaults_are_editable_with_a_type_check(neg: Neg) -> None:
    good = {
        "default_negative_stock_account_id": own_account(neg, "5060"),
        "default_samples_account_id": own_account(neg, "6310", "expense", "operating_expense"),
    }
    bank = str(neg.db.scalar(select(Account.id).where(Account.code == "1010")))
    off = own_account(neg, "5070")
    neg.ok(f"/api/accounting/accounts/{off}", {"is_active": False}, method="PATCH")
    for field, account in good.items():
        for wrong, status in ((bank, 422), (off, 409), (str(uuid.uuid4()), 404)):
            res = neg.send("PATCH", SETTINGS, {field: wrong})
            assert res.status_code == status, res.text
        assert neg.ok(SETTINGS, {field: account}, method="PATCH")[field] == account


def test_inactive_difference_account_does_not_block_receipts(
    oversold: tuple[Neg, str, Any]
) -> None:
    neg, item, _invoice = oversold
    own = own_account(neg, "5060")
    neg.ok(SETTINGS, {"default_negative_stock_account_id": own}, method="PATCH")
    neg.ok(f"/api/accounting/accounts/{own}", {"is_active": False}, method="PATCH")
    neg.buy(item, "10", "120")
    assert neg.balance(COGS) == 560
    neg.check()


# ------------------------------------------------------------------ 5. offset accounts


def test_offset_accounts_of_adjustments(neg: Neg, actor: Actor) -> None:
    item = neg.stocked("PAN", "10")
    codes = {
        code: str(neg.db.scalar(select(Account.id).where(Account.code == code)))
        for code in ("1010", "1500", "3100", "4000", "4200", "4900", "5000", "5100", "6000")
    }
    codes["owner"] = own_account(neg, "3200", "equity", "owner_equity")
    codes["loan"] = own_account(neg, "2200", "liability", "other_current_liability")

    def ask(account: str | None, direction: str) -> Any:
        return neg.send("POST", ADJUST, {
            "reason_category": "entry_correction", "reason_notes": "Test count",
            "offset_account_id": account,
            "lines": [{"item_id": item, "direction": direction, "quantity": "1"}],
        })

    def direct(account: str, direction: str) -> int:
        """``adjust_stock`` has no endpoint; the demo data uses it."""
        try:
            adjust_stock(neg.db, AdjustStockRequest.model_validate({
                "item_id": item, "direction": direction, "quantity": "1", "reason": "Test",
                "offset_account_id": account,
            }), **actor.args)
        except AppError as exc:
            neg.db.rollback()
            return exc.status_code
        return 201

    for direction in ("increase", "decrease"):
        pending = ask(None, direction).json()["id"]
        for code, account in codes.items():
            allowed = code in ("5000", "5100", "6000") or (
                code == "4900" and direction == "increase"
            )
            expected = 201 if allowed else 422
            assert ask(account, direction).status_code == expected, (code, direction)
            assert direct(account, direction) == expected, (code, direction)
            if not allowed:
                neg.refused(
                    "POST", f"{ADJUST}/{pending}/approve", {"offset_account_id": account}, 422
                )
        neg.ok(f"{ADJUST}/{pending}/approve", {})
    neg.check()

    # Other income only when every line adds stock.
    pot = neg.stocked("POT")
    res = neg.send("POST", ADJUST, {
        "reason_category": "entry_correction", "reason_notes": "Test count",
        "offset_account_id": codes["4900"],
        "lines": [{"item_id": item, "direction": "increase", "quantity": "1"},
                  {"item_id": pot, "direction": "decrease", "quantity": "1"}],
    })
    assert res.status_code == 422


# ------------------------------------------------------------- 6. policy of new variants


@pytest.mark.parametrize(
    ("policy", "copied"), [("block", "block"), ("allow", "inherit"), ("inherit", "inherit")]
)
def test_policy_of_a_new_variant(neg: Neg, policy: str, copied: str) -> None:
    source = neg.item("PAN")
    if policy != "inherit":
        neg.ok(f"/api/items/{source}/negative-stock", {"policy": policy, "reason": "Test policy"},
               method="PUT")
    axes = [{"key": "size", "values": ["20 cm", "24 cm"]}]
    rows = neg.ok(f"/api/items/{source}/variants/preview", {"axes": axes})["rows"]
    group = neg.ok(f"/api/items/{source}/variants/generate", {
        "axes": axes,
        "variants": [{k: r[k] for k in ("attributes", "sku", "name")} for r in rows],
    })
    assert group
    for row in rows:
        found = neg.ok(f"/api/items?search={row['sku']}", method="GET")["items"]
        item = next(i for i in found if i["sku"] == row["sku"])
        detail = neg.ok(f"/api/items/{item['id']}", method="GET")
        assert detail["negative_stock_policy"] == copied


# ------------------------------------------------------------------- 7. order of locks


@pytest.fixture()
def pair(neg: Neg) -> tuple[Neg, str, str]:
    """Two items, lowest id first: 10 pcs at 115 here and 5 at 100 in B2, so that every movement
    changes the shared cost of the item."""
    one, two = sorted((neg.stocked("ONE", "10"), neg.stocked("TWO", "10")))
    transfer = neg.ok("/api/transfers", {
        "source_location_id": neg.main, "dest_location_id": neg.b2_loc,
        "dispatch_immediately": True,
        "lines": [{"item_id": i, "quantity": "5"} for i in (one, two)],
    })
    neg.at(neg.b2, "POST", f"/api/transfers/{transfer['id']}/receive", {
        "lines": [{"transfer_line_id": line["id"], "quantity_received": "5"}
                  for line in transfer["lines"]],
    })
    for item in (one, two):
        neg.buy(item, "5", "130")
        assert neg.at_location(item) == (10, 115)
    return neg, one, two


def in_b2(neg: Neg, actor: Actor, *lines: str) -> Call:
    payload = SalesInvoiceCreateRequest.model_validate({
        "customer_id": neg.customer, "location_id": neg.b2_loc, "post_immediately": True,
        "lines": [{"item_id": i, "quantity": "1", "unit_price": "150"} for i in lines],
    })
    scope = BranchScope.single(uuid.UUID(neg.b2))
    return lambda db: create_sales_invoice(db, payload, actor_id=actor.id, scope=scope)


FIRST_ITEM_COST = re.compile(
    r"UPDATE inventory_items|FROM inventory_items.*FOR NO KEY UPDATE", re.S
)
FIRST_STOCK_LOCK = re.compile(r"FROM inventory_balances.*FOR UPDATE", re.S)


def both_done(engine: Engine, first: Call, second: Call, start: re.Pattern[str]) -> None:
    """``overlap``, but the second call starts in the middle of the first one: right after its
    first statement that matches ``start``. Both must succeed (no deadlock)."""
    results: list[Any] = [None, None]
    with engine.connect() as conn_a, engine.connect() as conn_b, engine.connect() as watch:
        watch = watch.execution_options(isolation_level="AUTOCOMMIT")
        pid = conn_b.scalar(text("SELECT pg_backend_pid()"))
        conn_b.rollback()

        def run(index: int, conn: Any, call: Call) -> None:
            with Session(conn, autoflush=False, expire_on_commit=False) as db:
                try:
                    results[index] = call(db)
                except Exception as exc:  # noqa: BLE001 - e.g. a deadlock
                    results[index] = exc

        other = threading.Thread(target=run, args=(1, conn_b, second))

        def start_other(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            if other.ident is not None or not start.search(statement):
                return
            other.start()
            waiting = text(
                "SELECT coalesce(wait_event_type = 'Lock', false) "
                "FROM pg_stat_activity WHERE pid = :pid"
            )
            deadline = time.monotonic() + 15
            while other.is_alive() and not watch.scalar(waiting, {"pid": pid}):
                assert time.monotonic() < deadline, "the second call neither waits nor ends"
                time.sleep(0.02)

        event.listen(conn_a, "after_cursor_execute", start_other)
        run(0, conn_a, first)
        assert other.ident is not None, f"the second call never started: {results[0]!r}"
        other.join(timeout=30)
        assert not other.is_alive()
    assert not [r for r in results if isinstance(r, Exception)], results


def posting(neg: Neg, actor: Actor, branch: str, location: str, items: tuple[str, ...]) -> Call:
    draft = neg.at(branch, "POST", "/api/sales/invoices", {
        "customer_id": neg.customer, "location_id": location,
        "lines": [{"item_id": i, "quantity": "1", "unit_price": "150"} for i in items],
    }, 201)
    assert draft["status"] == "draft"
    scope = BranchScope.single(uuid.UUID(branch))
    return lambda db: post_sales_invoice(
        db, uuid.UUID(draft["id"]), SalesInvoicePostRequest(), actor_id=actor.id, scope=scope
    )


@pytest.mark.parametrize("turned", [False, True])
def test_sales_in_two_branches_in_opposite_line_order(
    pair: tuple[Neg, str, str], actor: Actor, test_engine: Engine, turned: bool
) -> None:
    neg, one, two = pair
    here, there = ((one, two), (two, one)) if turned else ((two, one), (one, two))
    # Drafts: making a new invoice takes its number first, and that lock hides the problem.
    calls = [
        posting(neg, actor, branch, location, items)
        for branch, location, items in (
            (neg.ho, neg.main, here), (neg.b2, neg.b2_loc, there)
        )
    ]
    both_done(test_engine, *calls, FIRST_ITEM_COST)
    for item in pair[1:]:
        assert neg.at_location(item) == (9, 115)
        assert neg.at_location(item, neg.b2_loc) == (4, 100)
    neg.check()


def _documents(neg: Neg, one: str, two: str) -> dict[str, tuple[Any, Any, Any]]:
    """Documents whose lines run from the higher to the lower item id."""
    lines = [{"item_id": i, "quantity": "1", "unit_price": "150"} for i in (two, one)]
    invoice, returned = neg.invoice(*lines), neg.invoice(*lines)
    back = neg.ok("/api/sales/returns", {
        "customer_id": neg.customer, "sales_invoice_id": returned["id"], "reason": "Returned",
        "lines": [{"sales_invoice_line_id": ln["id"], "quantity": "1"}
                  for ln in returned["lines"]],
    })
    po = neg.order(*({"item_id": i, "quantity_ordered": "2", "unit_cost": "115"}
                     for i in (two, one)))
    received = neg.receive(po, {"quantity_received": "2"}, {"quantity_received": "2"})
    to_vendor = neg.ok("/api/payables/purchase-returns", {
        "vendor_id": neg.vendor, "purchase_order_id": po["id"], "location_id": neg.main,
        "reason": "Vendor return",
        "lines": [{"item_id": i, "quantity": "1", "po_receipt_line_id": next(
            rl["id"] for rl in received["lines"] if rl["item_id"] == i)} for i in (two, one)],
    })
    return {
        "invoice": (reverse_sales_invoice, invoice, SalesInvoiceReverseRequest),
        "sales_return": (reverse_sales_return, back, SalesReturnReverseRequest),
        "purchase_return": (reverse_purchase_return, to_vendor, PurchaseReturnReverseRequest),
    }


@pytest.mark.parametrize("branch", ["same", "other"])
@pytest.mark.parametrize("kind", ["invoice", "sales_return", "purchase_return"])
def test_reversal_against_a_sale(
    pair: tuple[Neg, str, str], actor: Actor, test_engine: Engine, kind: str, branch: str
) -> None:
    neg, one, two = pair
    service, document, schema = _documents(neg, one, two)[kind]
    payload = schema.model_validate({"reason": "Mistake"})
    sell = (
        sale(neg, actor, (one, "1"), (two, "1"))
        if branch == "same"
        else in_b2(neg, actor, one, two)
    )
    both_done(
        test_engine,
        lambda db: service(db, uuid.UUID(document["id"]), payload, **actor.args),
        sell,
        FIRST_STOCK_LOCK if branch == "same" else FIRST_ITEM_COST,
    )
    neg.check()


def test_receipt_against_a_sale_in_another_branch(
    pair: tuple[Neg, str, str], actor: Actor, test_engine: Engine
) -> None:
    neg, one, two = pair
    from app.schemas.purchasing import PurchaseOrderReceiveRequest
    from app.services.purchasing_service import receive_purchase_order_items

    po = neg.order(*({"item_id": i, "quantity_ordered": "2", "unit_cost": "100"}
                     for i in (two, one)))
    payload = PurchaseOrderReceiveRequest.model_validate({
        "lines": [{"po_item_id": ln["id"], "quantity_received": "2"} for ln in sorted(
            po["items"], key=lambda ln: ln["item_id"], reverse=True)]
    })
    both_done(
        test_engine,
        lambda db: receive_purchase_order_items(
            db, uuid.UUID(po["id"]), payload, **actor.args
        ),
        in_b2(neg, actor, one, two),
        FIRST_ITEM_COST,
    )
    neg.check()


def test_blended_cost_counts_the_receipt_of_the_other_branch(
    pair: tuple[Neg, str, str], actor: Actor, test_engine: Engine
) -> None:
    """The second session has read the item before the first one changed its cost."""
    neg, one, _two = pair
    results = overlap(test_engine, receipt(neg, actor, one, "5", "130"), in_b2(neg, actor, one))
    assert not [r for r in results if isinstance(r, Exception)], results
    # 15 at 120 here, 4 at 100 there.
    detail = neg.ok(f"/api/items/{one}", method="GET")
    assert D(detail["unit_cost"]) == D("115.7895")


def test_lines_and_journal_keep_the_order_of_the_document(pair: tuple[Neg, str, str]) -> None:
    neg, one, two = pair
    lines = [{"item_id": i, "quantity": "1", "unit_price": "150"} for i in (two, one)]
    invoice = neg.invoice(*lines)
    assert [ln["item_id"] for ln in invoice["lines"]] == [two, one]
    entry = neg.db.get(JournalEntry, uuid.UUID(invoice["journal_entry_id"]))
    assert entry is not None
    rows = neg.db.scalars(
        select(JournalLine.item_id)
        .where(JournalLine.journal_entry_id == entry.id, JournalLine.item_id.is_not(None))
        .order_by(JournalLine.line_no)
    ).all()
    assert [str(r) for r in rows] == [two, two, one, one]
    assert neg.db.scalar(select(func.count()).select_from(StockMovement)) == 10
