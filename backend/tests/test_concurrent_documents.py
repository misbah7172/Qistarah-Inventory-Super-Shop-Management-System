"""Two database sessions working on the same documents at the same time.

``overlap`` runs the first call up to its commit, starts the second one, waits until that one
is blocked by a lock (or done) and only then lets the first commit. So the second call has
always read its documents before the first one's changes were visible.

SQLAlchemy forgets objects nobody refers to, and a row that is locked later is then read fresh.
Whether that happens is luck (a loop variable is enough to keep one), so ``overlap`` keeps every
loaded object alive: a lock that does not re-read its row fails here.
"""

import threading
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.domain.branch_scope import BranchScope
from app.models.auth import User
from app.models.catalogue import InventoryItem, Location
from app.models.sales import SalesInvoiceLine
from app.schemas.catalogue import ItemUpdateRequest
from app.schemas.payables import VendorBillCreateRequest, VendorBillPostRequest
from app.schemas.purchasing import PurchaseOrderReceiveRequest
from app.schemas.recurring import RecurringTemplateCreateRequest
from app.schemas.sales import (
    CustomerPaymentCreateRequest,
    QuotationConvertRequest,
    SalesInvoiceCreateRequest,
    SalesInvoicePostRequest,
    SalesReturnCreateRequest,
    SalesReturnReverseRequest,
)
from app.schemas.transfer import StockTransferCreateRequest
from app.services.catalogue_service import update_item
from app.services.payables_service import (
    create_vendor_bill,
    delete_draft_vendor_bill,
    post_vendor_bill,
)
from app.services.purchasing_service import receive_purchase_order_items
from app.services.recurring_service import create_template, delete_template, run_due_templates
from app.services.sales_return_service import create_sales_return, reverse_sales_return
from app.services.sales_service import (
    convert_quotation_to_invoice,
    create_customer_payment,
    create_sales_invoice,
    delete_draft_sales_invoice,
    delete_quotation,
    post_sales_invoice,
)
from app.services.transfer_service import create_transfer
from tests.test_document_posting_characterization import AP, AR, CLEARING, GRNI, Shop, shop
from tests.test_item_units import _expense_account

__all__ = ["shop"]  # fixture
Call = Callable[[Session], Any]


def overlap(engine: Engine, first: Call, second: Call) -> tuple[Any, Any]:
    """Results of both calls; a refused call gives its error."""
    results: list[Any] = [None, None]

    with engine.connect() as conn_a, engine.connect() as conn_b, engine.connect() as watch:
        watch = watch.execution_options(isolation_level="AUTOCOMMIT")
        pid = conn_b.scalar(text("SELECT pg_backend_pid()"))
        conn_b.rollback()

        def run(index: int, conn: Any, call: Call, on_commit: Any = None) -> None:
            with Session(conn, autoflush=False, expire_on_commit=False) as db:
                loaded: list[object] = []
                event.listen(db, "loaded_as_persistent", lambda _db, obj: loaded.append(obj))
                if on_commit is not None:
                    commit = db.commit
                    db.commit = lambda: on_commit(commit)  # type: ignore[method-assign]
                try:
                    results[index] = call(db)
                except AppError as exc:
                    results[index] = exc
                except Exception as exc:  # noqa: BLE001 - e.g. a deadlock; the test looks at it
                    results[index] = exc

        other = threading.Thread(target=run, args=(1, conn_b, second))

        def commit_when_other_waits(commit: Callable[[], None]) -> None:
            if other.ident is None:
                other.start()
                deadline = time.monotonic() + 15
                waiting = text(
                    "SELECT coalesce(wait_event_type = 'Lock', false) "
                    "FROM pg_stat_activity WHERE pid = :pid"
                )
                while other.is_alive() and not watch.scalar(waiting, {"pid": pid}):
                    assert time.monotonic() < deadline, "the second call neither waits nor ends"
                    time.sleep(0.02)
            commit()

        run(0, conn_a, first, commit_when_other_waits)
        assert other.ident is not None, f"the first call did not commit: {results[0]!r}"
        other.join(timeout=30)
        assert not other.is_alive()
    return results[0], results[1]


class Actor:
    """The admin of ``shop`` for direct service calls."""

    def __init__(self, shop: Shop) -> None:
        user = shop.db.scalar(select(User).where(User.username == "shop_admin"))
        branch_id = shop.db.scalar(select(Location.branch_id).where(Location.code == "MAIN"))
        assert user is not None and branch_id is not None
        self.id: uuid.UUID = user.id
        self.args: dict[str, Any] = {"actor_id": user.id, "scope": BranchScope.single(branch_id)}
        shop.db.rollback()


@pytest.fixture()
def actor(shop: Shop) -> Actor:
    return Actor(shop)


def _received(shop: Shop, sku: str, quantity: str = "10", cost: str = "10") -> tuple[str, Any]:
    item = shop.item(sku)
    po = shop.order({"item_id": item, "quantity_ordered": quantity, "unit_cost": cost})
    return item, shop.receive(po, {"quantity_received": quantity})


def _bill(shop: Shop, actor: Actor, line: dict[str, Any], **extra: Any) -> Call:
    payload = VendorBillCreateRequest.model_validate(
        {"vendor_id": shop.vendor, "post_immediately": True, "lines": [line], **extra}
    )
    return lambda db: create_vendor_bill(db, payload, **actor.args)


def test_two_bills_for_one_receipt(shop: Shop, actor: Actor, test_engine: Engine) -> None:
    _item, receipt = _received(shop, "RACE-BILL")
    line = {"po_receipt_line_id": receipt["lines"][0]["id"], "quantity": "10", "unit_price": "10"}
    first, second = overlap(
        test_engine, _bill(shop, actor, line), _bill(shop, actor, line)
    )
    assert first.status == "posted"
    assert isinstance(second, ConflictError) and "quantity discrepancy" in second.message
    assert shop.balance(GRNI) == 0 and shop.balance(AP) == 100
    shop.reconcile()

    # With the override the second bill is billed ahead of receipt, not cleared twice.
    override = {
        "allow_discrepancy_override": True, "discrepancy_override_reason": "Vendor sent two",
    }
    _item, receipt = _received(shop, "RACE-BILL-2")
    line["po_receipt_line_id"] = receipt["lines"][0]["id"]
    first, second = overlap(
        test_engine, _bill(shop, actor, line), _bill(shop, actor, line, **override)
    )
    assert second.lines[0].unreceived_excess_qty == 10
    assert shop.balance(GRNI) == 0 and shop.balance(CLEARING) == 100
    shop.reconcile()


def _still_there(shop: Shop, url: str, status: str) -> None:
    shop.db.rollback()
    shop.db.expire_all()
    assert shop.ok(url, method="GET")["status"] == status
    shop.reconcile()


def test_delete_while_a_draft_is_posted(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    item, _receipt = _received(shop, "RACE-DELETE")
    bill = shop.bill(
        {"account_id": _expense_account(shop), "quantity": "1", "unit_price": "70"},
        post_immediately=False,
    )
    bill_id = uuid.UUID(bill["id"])
    posted, refused = overlap(
        test_engine,
        lambda db: post_vendor_bill(db, bill_id, VendorBillPostRequest(), **actor.args),
        lambda db: delete_draft_vendor_bill(db, bill_id, **actor.args),
    )
    assert posted.status == "posted"
    assert isinstance(refused, ConflictError) and "cannot be deleted" in refused.message
    _still_there(shop, f"/api/payables/bills/{bill_id}", "posted")

    invoice = shop.invoice(
        {"item_id": item, "quantity": "2", "unit_price": "20"}, post_immediately=False
    )
    invoice_id = uuid.UUID(invoice["id"])
    posted, refused = overlap(
        test_engine,
        lambda db: post_sales_invoice(db, invoice_id, SalesInvoicePostRequest(), **actor.args),
        lambda db: delete_draft_sales_invoice(db, invoice_id, **actor.args),
    )
    assert posted.status == "posted"
    assert isinstance(refused, ConflictError) and "cannot be deleted" in refused.message
    _still_there(shop, f"/api/sales/invoices/{invoice_id}", "posted")


def test_post_while_a_draft_is_deleted(shop: Shop, actor: Actor, test_engine: Engine) -> None:
    bill = shop.bill(
        {"account_id": _expense_account(shop), "quantity": "1", "unit_price": "70"},
        post_immediately=False,
    )
    bill_id = uuid.UUID(bill["id"])
    deleted, refused = overlap(
        test_engine,
        lambda db: delete_draft_vendor_bill(db, bill_id, **actor.args),
        lambda db: post_vendor_bill(db, bill_id, VendorBillPostRequest(), **actor.args),
    )
    assert deleted is None and isinstance(refused, NotFoundError)
    assert shop.balance(AP) == 0
    shop.reconcile()


def test_delete_while_a_quotation_is_converted(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    item = shop.item("RACE-QUOTE")
    quotation = shop.ok(
        "/api/sales/quotations",
        {
            "customer_id": shop.customer,
            "lines": [{"item_id": item, "quantity": "1", "unit_price": "10"}],
        },
    )
    quotation_id = uuid.UUID(quotation["id"])
    invoice, refused = overlap(
        test_engine,
        lambda db: convert_quotation_to_invoice(
            db, quotation_id, QuotationConvertRequest(), **actor.args
        ),
        lambda db: delete_quotation(db, quotation_id, **actor.args),
    )
    assert invoice.status == "draft"
    assert isinstance(refused, ConflictError) and "cannot be deleted" in refused.message
    _still_there(shop, f"/api/sales/quotations/{quotation_id}", "converted")


def test_template_deleted_while_its_draft_is_made(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    """The draft is committed before its run is recorded; in between the template can go."""
    item = shop.item("RACE-TEMPLATE", item_type="service", unit_of_measure="month")
    start = shop.db.scalar(text("SELECT start_date FROM fiscal_years ORDER BY 1 LIMIT 1"))
    template = shop.ok(
        "/api/recurring/templates",
        {
            "name": "Monthly",
            "template_type": "sales_invoice",
            "frequency": "monthly",
            "start_date": start.isoformat(),
            "payload": {
                "customer_id": shop.customer,
                "lines": [{"item_id": item, "quantity": "1", "unit_price": "10"}],
            },
        },
    )
    template_id = uuid.UUID(template["id"])

    def run_due(db: Session) -> Any:
        commit, commits = db.commit, 0

        def commit_then_delete() -> None:
            nonlocal commits
            commits += 1
            commit()
            if commits == 2:  # the first one ends the search for due templates
                with Session(test_engine, autoflush=False) as other:
                    delete_template(other, template_id, **actor.args)

        db.commit = commit_then_delete  # type: ignore[method-assign]
        return run_due_templates(
            db, as_of=start, template_id=template_id, actor_role=None,
            actor_id=actor.id, scope=actor.args["scope"],
        )

    with Session(test_engine, autoflush=False, expire_on_commit=False) as db:
        out = run_due(db)
    assert out.generated == []
    assert len(out.errors) == 1 and "deleted" in out.errors[0].error
    assert "QST-INV" in out.errors[0].error


def test_bill_ahead_while_the_goods_arrive(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    item = shop.item("RACE-AHEAD")
    po = shop.order({"item_id": item, "quantity_ordered": "10", "unit_cost": "10"})
    po_item = po["items"][0]["id"]
    receive = PurchaseOrderReceiveRequest.model_validate(
        {"lines": [{"po_item_id": po_item, "quantity_received": "10"}]}
    )
    bill = _bill(
        shop,
        actor,
        {"po_item_id": po_item, "quantity": "10", "unit_price": "10"},
        allow_discrepancy_override=True,
        discrepancy_override_reason="Paid in advance",
    )
    received, refused = overlap(
        test_engine,
        lambda db: receive_purchase_order_items(db, uuid.UUID(po["id"]), receive, **actor.args),
        bill,
    )
    assert received.status == "received"
    assert isinstance(refused, ConflictError) and "Goods arrived" in refused.message
    with Session(test_engine, autoflush=False) as db:
        assert bill(db).lines[0].matched_receipt_qty == 10
    assert shop.balance(CLEARING) == shop.balance(GRNI) == 0
    shop.reconcile()


def test_two_payments_into_one_account(shop: Shop, actor: Actor, test_engine: Engine) -> None:
    item, _receipt = _received(shop, "RACE-PAY")
    invoices = [
        shop.invoice({"item_id": item, "quantity": "1", "unit_price": price})
        for price in ("100", "30")
    ]

    def pay(invoice: Any) -> Call:
        payload = CustomerPaymentCreateRequest.model_validate(
            {
                "customer_id": shop.customer,
                "payment_method": "cash",
                "allocations": [{"invoice_id": invoice["id"], "amount_applied": invoice["total"]}],
            }
        )
        return lambda db: create_customer_payment(db, payload, **actor.args)

    before = shop.balance("bank")
    results = overlap(test_engine, pay(invoices[0]), pay(invoices[1]))
    assert [r.total_amount for r in results] == [100, 30]
    assert shop.balance("bank") == before + 130 and shop.balance(AR) == 0
    shop.reconcile()


def test_two_transfers_of_the_same_stock(shop: Shop, actor: Actor, test_engine: Engine) -> None:
    item, _receipt = _received(shop, "RACE-MOVE")
    store = shop.ok("/api/locations", {"code": "STORE", "name": "Store"})["id"]
    payload = StockTransferCreateRequest.model_validate(
        {
            "source_location_id": shop.main,
            "dest_location_id": store,
            "dispatch_immediately": True,
            "lines": [{"item_id": item, "quantity": "7"}],
        }
    )
    first, second = overlap(
        test_engine,
        lambda db: create_transfer(db, payload, **actor.args),
        lambda db: create_transfer(db, payload, **actor.args),
    )
    assert first.status == "in_transit"
    assert isinstance(second, ConflictError), second
    shop.reconcile()


def test_sales_return_while_another_is_reversed(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    item, _receipt = _received(shop, "RACE-RET")
    invoice = shop.invoice({"item_id": item, "quantity": "10", "unit_price": "10"})
    old = shop.sales_return(invoice, quantity="3")
    payload = SalesReturnCreateRequest.model_validate(
        {
            "customer_id": shop.customer,
            "sales_invoice_id": invoice["id"],
            "reason": "Customer return",
            "lines": [{"sales_invoice_line_id": invoice["lines"][0]["id"], "quantity": "4"}],
        }
    )
    undo = SalesReturnReverseRequest(reason="Wrong")
    first, second = overlap(
        test_engine,
        lambda db: create_sales_return(db, payload, **actor.args),
        lambda db: reverse_sales_return(db, uuid.UUID(old["id"]), undo, **actor.args),
    )
    assert first.status == "posted" and second.status == "reversed"
    shop.db.rollback()
    line = shop.db.get(
        SalesInvoiceLine, uuid.UUID(invoice["lines"][0]["id"]), populate_existing=True
    )
    assert line is not None and line.quantity_returned == 4
    shop.reconcile()


# ------------------------------------------------------------- base unit and first document


def _rename(shop: Shop, actor: Actor, item: str) -> Call:
    return lambda db: update_item(
        db, uuid.UUID(item), ItemUpdateRequest(unit_of_measure="box"), actor_id=actor.id
    )


def _sale(
    shop: Shop, actor: Actor, *items: str, post: bool = False, unit: str | None = None
) -> Call:
    line: dict[str, Any] = {"quantity": "1", "unit_price": "10"}
    if unit is not None:
        line = {"entry": {"unit_code": unit, **line}}
    payload = SalesInvoiceCreateRequest.model_validate(
        {
            "customer_id": shop.customer,
            "location_id": shop.main,
            "post_immediately": post,
            "lines": [{"item_id": i, **line} for i in items],
        }
    )
    return lambda db: create_sales_invoice(db, payload, **actor.args)


def test_base_unit_change_and_the_first_document(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    item = shop.item("RACE-UNIT")
    saved, refused = overlap(
        test_engine, _sale(shop, actor, item), _rename(shop, actor, item)
    )
    assert saved.status == "draft"
    assert isinstance(refused, ConflictError) and "cannot change" in refused.message

    # The other way round the document waits, and is written in the new unit.
    item = shop.item("RACE-UNIT-2")
    changed, saved = overlap(
        test_engine, _rename(shop, actor, item), _sale(shop, actor, item)
    )
    assert changed.unit_of_measure == saved.lines[0].unit_of_measure == "box"

    # A form that still says "pcs" is refused.
    item = shop.item("RACE-UNIT-3")
    changed, refused = overlap(
        test_engine, _rename(shop, actor, item), _sale(shop, actor, item, unit="pcs")
    )
    assert isinstance(refused, AppError) and "has no unit 'pcs'" in refused.message


def test_base_unit_change_and_the_first_template(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    item = shop.item("RACE-REPEAT", item_type="service", unit_of_measure="month")
    payload = RecurringTemplateCreateRequest.model_validate(
        {
            "name": "Monthly",
            "template_type": "sales_invoice",
            "frequency": "monthly",
            "start_date": "2030-01-01",
            "payload": {
                "customer_id": shop.customer,
                "lines": [{"item_id": item, "quantity": "1", "unit_price": "10"}],
            },
        }
    )
    saved, refused = overlap(
        test_engine,
        lambda db: create_template(db, payload, actor_role=None, **actor.args),
        _rename(shop, actor, item),
    )
    assert saved.name == "Monthly"
    assert isinstance(refused, ConflictError) and "recurring" in refused.message


def test_no_deadlock_between_item_edits_and_documents(
    shop: Shop, actor: Actor, test_engine: Engine
) -> None:
    """Receipts, sales and item edits of the same two items, in opposite line order."""
    items = [_received(shop, f"BUSY-{n}", "100")[0] for n in (1, 2)]
    po = shop.order(
        *({"item_id": i, "quantity_ordered": "40", "unit_cost": "10"} for i in items)
    )
    receive = PurchaseOrderReceiveRequest.model_validate(
        {
            "lines": [
                {"po_item_id": ln["id"], "quantity_received": "1"} for ln in reversed(po["items"])
            ]
        }
    )

    def edit(db: Session, item: str) -> Any:
        return update_item(
            db,
            uuid.UUID(item),
            ItemUpdateRequest(notes="edited", whole_units_only=True),
            actor_id=actor.id,
        )

    calls: list[Call] = [
        _sale(shop, actor, *items, post=True),
        _sale(shop, actor, *reversed(items), post=True),
        lambda db: receive_purchase_order_items(db, uuid.UUID(po["id"]), receive, **actor.args),
        lambda db: edit(db, items[0]),
        lambda db: edit(db, items[1]),
    ]
    for first in calls:
        for second in calls:
            for result in overlap(test_engine, first, second):
                assert not isinstance(result, Exception), repr(result)

    errors: list[Exception] = []

    def repeat(call: Call) -> None:
        for _ in range(8):
            with Session(test_engine, autoflush=False, expire_on_commit=False) as db:
                try:
                    call(db)
                except Exception as exc:  # noqa: BLE001 - checked below
                    errors.append(exc)

    threads = [threading.Thread(target=repeat, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert not any(t.is_alive() for t in threads)
    assert errors == []
    shop.reconcile()
    shop.db.rollback()
    row = shop.db.get(InventoryItem, uuid.UUID(items[0]), populate_existing=True)
    assert row is not None and row.notes == "edited" and row.unit_cost == Decimal("10")
