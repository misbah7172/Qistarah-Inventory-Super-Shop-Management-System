"""Sales, receipts and the policy switch at the same moment, in two real sessions."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.domain.enums import NegativeStockPolicy
from app.schemas.purchasing import PurchaseOrderReceiveRequest
from app.schemas.sales import SalesInvoiceCreateRequest, SalesInvoiceReverseRequest
from app.services.purchasing_service import receive_purchase_order_items
from app.services.sales_service import create_sales_invoice, reverse_sales_invoice
from app.services.stock_policy_service import (
    set_company_negative_stock,
    set_item_negative_stock,
)
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_document_posting_characterization import shop
from tests.test_negative_stock import DIFF, Neg

__all__ = ["actor", "shop"]  # fixtures
D = Decimal


@pytest.fixture()
def race(shop: Any) -> Neg:
    return Neg(shop)


def sale(neg: Neg, actor: Actor, *lines: tuple[str, str]) -> Call:
    payload = SalesInvoiceCreateRequest.model_validate({
        "customer_id": neg.customer, "location_id": neg.main, "post_immediately": True,
        "lines": [
            {"item_id": item, "quantity": quantity, "unit_price": "150"}
            for item, quantity in lines
        ],
    })
    return lambda db: create_sales_invoice(db, payload, **actor.args)


def receipt(neg: Neg, actor: Actor, item: str, quantity: str, cost: str) -> Call:
    po = neg.order({"item_id": item, "quantity_ordered": quantity, "unit_cost": cost})
    payload = PurchaseOrderReceiveRequest.model_validate({
        "lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": quantity}]
    })
    return lambda db: receive_purchase_order_items(
        db, uuid.UUID(po["id"]), payload, **actor.args
    )


def test_last_unit(race: Neg, actor: Actor, test_engine: Engine) -> None:
    item = race.stocked("LAST", "1")
    first, second = overlap(
        test_engine, sale(race, actor, (item, "1")), sale(race, actor, (item, "1"))
    )
    assert first.status == "posted"
    assert isinstance(second, ConflictError) and second.code == "insufficient_stock"
    assert race.at_location(item) == (0, 100)
    race.check()

    race.allow()
    race.buy(item, "1", "100")
    for result in overlap(
        test_engine, sale(race, actor, (item, "1")), sale(race, actor, (item, "1"))
    ):
        assert result.status == "posted" and result.total_cogs == 100
    assert race.at_location(item) == (-1, 100)
    race.check()


@pytest.mark.parametrize("sale_first", [True, False])
def test_sale_against_receipt(
    race: Neg, actor: Actor, test_engine: Engine, sale_first: bool
) -> None:
    race.allow()
    item = race.stocked("BOTH")
    calls = [sale(race, actor, (item, "5")), receipt(race, actor, item, "10", "120")]
    if not sale_first:
        calls.reverse()
    results = overlap(test_engine, *calls)
    assert not [r for r in results if isinstance(r, Exception)], results
    # 12 pcs at 1,400 in all; which part is cost of sales depends on the order.
    on_hand, cost = race.at_location(item)
    assert on_hand == 7
    if sale_first:
        assert cost == 120 and race.balance(DIFF) == 60
        race.check()
    else:
        assert cost == D("116.6667") and race.balance(DIFF) == 0
        # 1,400 / 12 has more than 4 decimals: the drift of the average, as before.
        assert abs(race.balance("inventory") - on_hand * cost) <= D("0.0005")


def test_sale_against_receipt_while_below_zero(
    race: Neg, actor: Actor, test_engine: Engine
) -> None:
    race.allow()
    item = race.stocked("DEEP")
    race.sell(item, "4")
    results = overlap(
        test_engine,
        receipt(race, actor, item, "1", "130"),
        receipt(race, actor, item, "6", "140"),
    )
    assert not [r for r in results if isinstance(r, Exception)], results
    assert race.at_location(item) == (5, 140)
    assert race.balance(DIFF) == 30 + 40
    race.check()


def test_policy_switched_off_during_a_sale(
    race: Neg, actor: Actor, test_engine: Engine
) -> None:
    race.allow()
    item = race.stocked("SWITCH")

    def switch_off(db: Session) -> Any:
        return set_company_negative_stock(
            db, allow=False, reason="Stop it", actor_id=actor.id
        ).allow_negative_stock

    # The switch neither waits for the sale nor breaks it.
    sold, off = overlap(test_engine, sale(race, actor, (item, "3")), switch_off)
    assert sold.status == "posted" and off is False
    refused = race.send("POST", "/api/sales/invoices", {
        "customer_id": race.customer, "location_id": race.main, "post_immediately": True,
        "lines": [{"item_id": item, "quantity": "1", "unit_price": "150"}],
    })
    assert refused.status_code == 409
    assert race.at_location(item) == (-1, 100)
    race.check()


def test_policy_of_the_item_counts_after_the_lock(
    race: Neg, actor: Actor, test_engine: Engine
) -> None:
    """The second sale has read the item before the policy changed, then waits for the stock."""
    race.allow()
    item = race.stocked("LATE")
    results = overlap(
        test_engine,
        lambda db: set_item_negative_stock(
            db, uuid.UUID(item), policy=NegativeStockPolicy.BLOCK, reason="Stop it",
            actor_id=actor.id,
        ),
        sale(race, actor, (item, "3")),
    )
    assert isinstance(results[1], ConflictError), results
    assert race.at_location(item) == (2, 100)
    race.check()


def test_reversal_and_sale_of_the_same_items_do_not_deadlock(
    race: Neg, actor: Actor, test_engine: Engine
) -> None:
    race.allow()
    one, two = race.stocked("ONE", "5"), race.stocked("TWO", "5")
    invoice = race.invoice(*(
        {"item_id": item, "quantity": "1", "unit_price": "150"}
        for item in sorted((one, two), reverse=True)
    ))
    reversal = SalesInvoiceReverseRequest.model_validate({"reason": "Wrong customer"})
    results = overlap(
        test_engine,
        sale(race, actor, *sorted([(one, "1"), (two, "1")])),
        lambda db: reverse_sales_invoice(
            db, uuid.UUID(invoice["id"]), reversal, **actor.args
        ),
    )
    assert not [r for r in results if isinstance(r, Exception)], results
    assert race.at_location(one) == race.at_location(two) == (4, 100)
    race.check()
