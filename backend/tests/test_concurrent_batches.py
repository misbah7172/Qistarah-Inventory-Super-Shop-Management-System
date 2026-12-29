"""Two sessions on the same batches at the same time (see ``overlap``). After every race the
batches still add up to the stock, and nothing was sold twice."""

import uuid
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from app.core.exceptions import ConflictError, ForbiddenError
from app.domain.branch_scope import BranchScope
from app.models.auth import User
from app.models.batch import ItemBatch
from app.schemas.batches import BatchCorrectRequest, BatchMoveRequest, BatchTrackingRequest
from app.schemas.inventory import ReceiveStockRequest
from app.schemas.payables import PurchaseReturnCreateRequest
from app.schemas.purchasing import PurchaseOrderReceiveRequest
from app.schemas.sales import SalesInvoiceCreateRequest, SalesReturnCreateRequest
from app.schemas.transfer import StockTransferCreateRequest
from app.services.batch_tracking_service import (
    correct_batch,
    move_between_batches,
    set_batch_tracking,
)
from app.services.expense_return_service import create_purchase_return
from app.services.inventory_service import receive_stock
from app.services.purchasing_service import receive_purchase_order_items
from app.services.sales_return_service import create_sales_return
from app.services.sales_service import create_sales_invoice
from app.services.stock_adjustment_service import approve_adjustment_request
from app.services.transfer_service import create_transfer
from tests.test_batches import Lots, day, lot, lots, shown
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_document_posting_characterization import shop

__all__ = ["actor", "lots", "shop"]  # fixtures


def _sell(lots: Lots, actor: Actor, item: str, quantity: str, *batches: Any) -> Call:
    payload = SalesInvoiceCreateRequest.model_validate(lots.sale(item, quantity, *batches))
    return lambda db: create_sales_invoice(db, payload, **actor.args)


def _sold(invoice: Any) -> dict[str, Any]:
    assert not isinstance(invoice, Exception), invoice
    return shown([b.model_dump() for b in invoice.lines[0].batches])


def test_two_sales_of_the_last_pieces(lots: Lots, actor: Actor, test_engine: Engine) -> None:
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "3", 5), lot("B", "4", 9))
    first, second = overlap(
        test_engine, _sell(lots, actor, item, "3"), _sell(lots, actor, item, "3")
    )
    assert _sold(first) == {"A": 3} and _sold(second) == {"B": 3}
    assert lots.lots(item) == {"B": 1}
    lots.check()

    lots.buy_lots(item, lot("A", "3", 5))
    pick = lots.pick(item, A="3")
    first, second = overlap(
        test_engine, _sell(lots, actor, item, "3", *pick), _sell(lots, actor, item, "3", *pick)
    )
    assert _sold(first) == {"A": 3}
    assert isinstance(second, ConflictError) and second.code == "insufficient_batch", second
    assert lots.lots(item) == {"B": 1}
    lots.check()


@pytest.mark.parametrize("sale_first", [True, False])
def test_sale_and_write_off(
    lots: Lots, actor: Actor, test_engine: Engine, sale_first: bool
) -> None:
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "3", 5), lot("B", "4", 9))
    asked = lots.ask(item, "damaged", direction="decrease", quantity="3")
    assert shown(asked["lines"][0]["batches"]) == {"A": 3}

    def approve(db: Any) -> Any:
        return approve_adjustment_request(
            db, uuid.UUID(asked["id"]), decision_notes=None, **actor.args
        )

    sell = _sell(lots, actor, item, "2")
    if sale_first:
        sale, written_off = overlap(test_engine, sell, approve)
        assert _sold(sale) == {"A": 2}
        assert isinstance(written_off, ConflictError)
        assert written_off.code == "insufficient_batch"
        assert lots.lots(item) == {"A": 1, "B": 4}
    else:
        written_off, sale = overlap(test_engine, approve, sell)
        assert written_off.status == "approved" and _sold(sale) == {"B": 2}
        assert lots.lots(item) == {"B": 2}
    lots.check()


def test_transfer_and_sale(lots: Lots, actor: Actor, test_engine: Engine) -> None:
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "3", 5), lot("B", "4", 9))
    payload = StockTransferCreateRequest.model_validate({
        "source_location_id": lots.main, "dest_location_id": lots.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "4"}],
    })
    sent, sale = overlap(
        test_engine,
        lambda db: create_transfer(db, payload, **actor.args),
        _sell(lots, actor, item, "2"),
    )
    assert _sold(sent) == {"A": 3, "B": 1} and _sold(sale) == {"B": 2}
    assert lots.lots(item) == {"B": 1}
    lots.check()


def test_same_new_batch_in_two_branches(lots: Lots, actor: Actor, test_engine: Engine) -> None:
    item = lots.tracked("MILK")

    def receive(location: str, branch: str, expiry: int) -> Call:
        payload = ReceiveStockRequest.model_validate({
            "item_id": item, "location_id": location, "quantity": "5", "unit_cost": "10",
            "batches": [lot("N1", "5", expiry)],
        })
        scope = BranchScope.single(uuid.UUID(branch))
        return lambda db: receive_stock(db, payload, actor_id=actor.id, scope=scope)

    results = overlap(
        test_engine, receive(lots.main, lots.ho, 30), receive(lots.b2_loc, lots.b2, 30)
    )
    assert not [r for r in results if isinstance(r, Exception)], results
    assert lots.lots(item) == lots.lots(item, lots.b2_loc) == {"N1": 5}
    assert lots.db.scalar(select(func.count()).select_from(ItemBatch)) == 1
    lots.check(drift="100")  # this simple receipt has no journal

    # The same new number with two dates: the second one hears about it.
    item = lots.tracked("CREAM")
    first, second = overlap(
        test_engine, receive(lots.main, lots.ho, 30), receive(lots.b2_loc, lots.b2, 31)
    )
    assert not isinstance(first, Exception), first
    assert isinstance(second, ConflictError) and second.code == "batch_date_differs", second
    lots.check(drift="150")


@pytest.mark.parametrize("stocked", [True, False])
@pytest.mark.parametrize("switch_first", [True, False])
def test_receipt_and_switch(
    lots: Lots, actor: Actor, test_engine: Engine, stocked: bool, switch_first: bool
) -> None:
    item = lots.item("MILK")
    if stocked:
        lots.buy(item, "2", "10")
    po = lots.order({"item_id": item, "quantity_ordered": "5", "unit_cost": "10"})
    payload = PurchaseOrderReceiveRequest.model_validate({
        "location_id": lots.main,
        "lines": [{"po_item_id": po["items"][0]["id"], "quantity_received": "5"}],
    })
    on = BatchTrackingRequest(track_batch=True, track_expiry=True, reason="Milk has dates")

    def switch(db: Any) -> Any:
        return set_batch_tracking(db, uuid.UUID(item), on, actor_id=actor.id)

    def receive(db: Any) -> Any:
        return receive_purchase_order_items(db, uuid.UUID(po["id"]), payload, **actor.args)

    if switch_first:
        _, received = overlap(test_engine, switch, receive)
        # The receipt sees the new flags: it needs the batch now.
        assert getattr(received, "code", None) == "batch_required", received
        assert lots.lots(item) == ({"OLD": 2} if stocked else {})
    else:
        received, switched = overlap(test_engine, receive, switch)
        assert not isinstance(received, Exception), received
        if switched is None:
            assert lots.lots(item) == {"OLD": 7 if stocked else 5}
        else:  # stock at a new location: try again
            assert isinstance(switched, ConflictError) and not stocked, switched
            assert "try again" in switched.message
            lots.track(item)
            assert lots.lots(item) == {"OLD": 5}
    lots.check()


def test_date_correction_and_sale(lots: Lots, actor: Actor, test_engine: Engine) -> None:
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "3", 5), lot("B", "4", 9))
    batch = uuid.UUID(lots.batch_id(item, "A"))
    expired = BatchCorrectRequest.model_validate({"expiry_date": day(-1), "reason": "Read wrong"})
    corrected, sale = overlap(
        test_engine,
        lambda db: correct_batch(db, batch, expired, actor_id=actor.id),
        _sell(lots, actor, item, "2"),
    )
    assert corrected.expiry_date.isoformat() == day(-1)
    assert _sold(sale) == {"B": 2}  # not the batch that just turned out to be expired
    lots.check()


def test_move_and_sale(lots: Lots, actor: Actor, test_engine: Engine) -> None:
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "3", 5), lot("B", "4", 9))
    move = BatchMoveRequest.model_validate({
        "location_id": lots.main, "from_batch_id": lots.batch_id(item, "A"), "quantity": "3",
        "to": {"batch_id": lots.batch_id(item, "B")}, "reason": "Wrong box",
    })
    moved, sale = overlap(
        test_engine,
        lambda db: move_between_batches(
            db, move, idempotency_key="k", actor_role=db.get(User, actor.id), **actor.args
        ),
        _sell(lots, actor, item, "2"),
    )
    assert not isinstance(moved, Exception), moved
    assert _sold(sale) == {"B": 2} and lots.lots(item) == {"B": 5}
    lots.check()


def test_date_correction_and_move(lots: Lots, actor: Actor, test_engine: Engine) -> None:
    """The manager's move waits for the owner, who makes the batch expire earlier. What was an
    earlier date when the move began is a later one now."""
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "3", 9), lot("B", "4", 5))
    lots.user("branch_manager", lots.ho)
    manager = lots.db.scalar(select(User.id).where(User.username == "user_branch_manager"))
    assert manager is not None
    batch = uuid.UUID(lots.batch_id(item, "A"))
    expired = BatchCorrectRequest.model_validate({"expiry_date": day(-1), "reason": "Read wrong"})
    move = BatchMoveRequest.model_validate({
        "location_id": lots.main, "from_batch_id": str(batch), "quantity": "3",
        "to": {"batch_id": lots.batch_id(item, "B")}, "reason": "Wrong box",
    })
    args = {**actor.args, "actor_id": manager}
    lots.db.rollback()
    corrected, moved = overlap(
        test_engine,
        lambda db: correct_batch(db, batch, expired, actor_id=actor.id),
        lambda db: move_between_batches(
            db, move, idempotency_key="k", actor_role=db.get(User, manager), **args
        ),
    )
    assert corrected.expiry_date.isoformat() == day(-1)
    assert isinstance(moved, ForbiddenError), moved
    assert lots.lots(item) == {"A": 3, "B": 4}
    lots.check()


def test_two_returns_of_one_sale(lots: Lots, actor: Actor, test_engine: Engine) -> None:
    item = lots.tracked("MILK")
    lots.buy_lots(item, lot("A", "3", 5), lot("B", "4", 9))
    invoice = lots.ok("/api/sales/invoices", lots.sale(item, "5"))
    payload = SalesReturnCreateRequest.model_validate({
        "customer_id": lots.customer, "sales_invoice_id": invoice["id"],
        "location_id": lots.main, "reason": "Not wanted",
        "lines": [{"sales_invoice_line_id": invoice["lines"][0]["id"], "quantity": "3",
                   "batches": lots.pick(item, A="3")}],
    })
    first, second = overlap(
        test_engine,
        lambda db: create_sales_return(db, payload, **actor.args),
        lambda db: create_sales_return(db, payload, **actor.args),
    )
    assert _sold(first) == {"A": 3}
    assert isinstance(second, ConflictError), second
    assert lots.lots(item) == {"A": 3, "B": 2}
    lots.check()


def test_two_sales_with_the_lines_in_another_order(
    lots: Lots, actor: Actor, test_engine: Engine
) -> None:
    """Two items on each invoice, the other way round: no deadlock, every batch sold once."""
    milk, curd = lots.tracked("MILK"), lots.tracked("CURD")
    for item in (milk, curd):
        lots.buy_lots(item, lot("A", "3", 5), lot("B", "4", 9))

    def sell(*items: str) -> Call:
        body = lots.sale(items[0], "3")
        body["lines"] = [lots.sale(item, "3")["lines"][0] for item in items]
        payload = SalesInvoiceCreateRequest.model_validate(body)
        return lambda db: create_sales_invoice(db, payload, **actor.args)

    first, second = overlap(test_engine, sell(milk, curd), sell(curd, milk))
    for result, number in ((first, "A"), (second, "B")):
        assert not isinstance(result, Exception), result
        assert [shown([b.model_dump() for b in ln.batches]) for ln in result.lines] == [
            {number: 3}, {number: 3}]
    assert lots.lots(milk) == lots.lots(curd) == {"B": 1}
    lots.check()


@pytest.mark.parametrize("switch_first", [True, False])
def test_dispatch_and_switch(
    lots: Lots, actor: Actor, test_engine: Engine, switch_first: bool
) -> None:
    item = lots.item("MILK")
    lots.buy(item, "5", "10")
    payload = StockTransferCreateRequest.model_validate({
        "source_location_id": lots.main, "dest_location_id": lots.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "2"}],
    })
    on = BatchTrackingRequest(track_batch=True, track_expiry=True, reason="Milk has dates")

    def send(db: Any) -> Any:
        return create_transfer(db, payload, **actor.args)

    def switch(db: Any) -> Any:
        return set_batch_tracking(db, uuid.UUID(item), on, actor_id=actor.id)

    if switch_first:
        switched, sent = overlap(test_engine, switch, send)
        assert switched is None and _sold(sent) == {"OLD": 2}
        assert lots.lots(item) == {"OLD": 3}
    else:
        sent, switched = overlap(test_engine, send, switch)
        assert _sold(sent) == {}
        # The transfer made a new balance row at the other branch: "try again" says why then.
        assert isinstance(switched, ConflictError) and "try again" in switched.message
        assert "on the way" in lots.track(item, status=409)["detail"]
        assert lots.lots(item) == {}
    lots.check()


@pytest.mark.parametrize("sale_first", [True, False])
def test_purchase_return_and_sale(
    lots: Lots, actor: Actor, test_engine: Engine, sale_first: bool
) -> None:
    item = lots.tracked("MILK")
    receipt = lots.buy_lots(item, lot("A", "5", 5))
    lots.buy_lots(item, lot("B", "4", 9))
    payload = PurchaseReturnCreateRequest.model_validate({
        "vendor_id": lots.vendor, "purchase_order_id": receipt["po"]["id"],
        "location_id": lots.main, "reason": "Vendor return",
        "lines": [{"item_id": item, "quantity": "4",
                   "po_receipt_line_id": receipt["lines"][0]["id"]}],
    })

    def give_back(db: Any) -> Any:
        return create_purchase_return(db, payload, **actor.args)

    sell = _sell(lots, actor, item, "3")
    if sale_first:
        sale, back = overlap(test_engine, sell, give_back)
        assert _sold(sale) == {"A": 3}
        assert isinstance(back, ConflictError) and "from that receipt" in back.message, back
        assert lots.lots(item) == {"A": 2, "B": 4}
    else:
        back, sale = overlap(test_engine, give_back, sell)
        assert _sold(back) == {"A": 4} and _sold(sale) == {"A": 1, "B": 2}
        assert lots.lots(item) == {"B": 2}
    lots.check()
