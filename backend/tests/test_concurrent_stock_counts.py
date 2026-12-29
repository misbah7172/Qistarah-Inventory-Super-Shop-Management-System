"""Two sessions on the same stock take, or on the same stock (see ``overlap``)."""

import threading
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, ValidationDomainError
from app.models.auth import User
from app.schemas.batches import BatchTrackingRequest
from app.schemas.inventory import AdjustStockRequest
from app.schemas.purchasing import PurchaseOrderReceiveRequest
from app.schemas.stock_counts import (
    CountApproveRequest,
    CountEntriesRequest,
    CountStartRequest,
)
from app.schemas.transfer import StockTransferCreateRequest
from app.services import purchasing_service
from app.services import stock_count_service as service
from app.services.batch_tracking_service import set_batch_tracking
from app.services.inventory_service import adjust_stock
from app.services.stock_adjustment_service import approve_adjustment_request
from app.services.transfer_service import create_transfer
from tests.stock_take import Take
from tests.test_concurrent_batches import _sell
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_document_posting_characterization import shop

__all__ = ["actor", "shop"]  # fixtures


@pytest.fixture()
def take(shop: Any) -> Take:
    return Take(shop)


def _key(key: str | None) -> str:
    return key or uuid.uuid4().hex


def _count(take: Take, actor: Actor, item: str, quantity: str, key: str | None = None) -> Call:
    payload = CountEntriesRequest.model_validate({"source": "live", "items": [
        {"item_id": item, "age_seconds": 0, "parts": [{"quantity": quantity}]}]})
    count_id = uuid.UUID(take.count["id"])
    return lambda db: service.save_entries(
        db, count_id, payload, idempotency_key=_key(key), **actor.args)


def _submit(take: Take, actor: Actor) -> Call:
    count_id = uuid.UUID(take.count["id"])
    return lambda db: service.submit_count(db, count_id, idempotency_key=_key(None), **actor.args)


def _approve(take: Take, actor: Actor, key: str | None = None) -> Call:
    count_id = uuid.UUID(take.count["id"])
    payload = CountApproveRequest(revision=take.count["revision"])

    def run(db: Any) -> Any:
        user = db.get(User, actor.id)
        return service.approve_count(
            db, count_id, payload, idempotency_key=_key(key), actor_role=user.role, **actor.args)

    return run


def _refused(result: Any, code: str | None = None) -> None:
    assert isinstance(result, ConflictError), result
    if code is not None:
        assert result.code == code, result.message


@pytest.mark.parametrize("sale_first", [True, False])
def test_sale_and_entry(take: Take, actor: Actor, test_engine: Engine, sale_first: bool) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    sell = _sell(take, actor, pan, "2")
    if sale_first:
        results = overlap(test_engine, sell, _count(take, actor, pan, "18"))
    else:
        results = overlap(test_engine, _count(take, actor, pan, "20"), sell)
    assert not any(isinstance(r, Exception) for r in results), results
    assert take.problems() == {}
    take.post()
    assert take.at_location(pan)[0] == 18
    take.check()


@pytest.mark.parametrize("sale_first", [True, False])
def test_sale_and_approval(
    take: Take, actor: Actor, test_engine: Engine, sale_first: bool
) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "17")
    take.submit()
    calls = [_sell(take, actor, pan, "2"), _approve(take, actor)]
    results = overlap(test_engine, *(calls if sale_first else reversed(calls)))
    assert not any(isinstance(r, Exception) for r in results), results
    assert take.at_location(pan)[0] == 15
    take.check()


def test_two_approvals(take: Take, actor: Actor, test_engine: Engine) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "17")
    take.submit()
    first, second = overlap(test_engine, _approve(take, actor), _approve(take, actor))
    assert first.status == "posted"
    _refused(second, "count_status")
    assert take.at_location(pan)[0] == 17

    take.start()
    take.enter(pan, "16")
    take.submit()
    first, second = overlap(
        test_engine, _approve(take, actor, "same"), _approve(take, actor, "same"))
    assert first.status == second.status == "posted"
    assert first.adjustment_code == second.adjustment_code
    assert take.at_location(pan)[0] == 16
    take.check()


def test_two_counts_of_one_location(take: Take, actor: Actor, test_engine: Engine) -> None:
    take.stocked("PAN", "20", "10")
    payload = CountStartRequest.model_validate({"location_id": take.main})

    def start(db: Any) -> Any:
        user = db.get(User, actor.id)
        return service.start_count(
            db, payload, idempotency_key=_key(None), actor_role=user.role, **actor.args)

    first, second = overlap(test_engine, start, start)
    assert first.status == "counting"
    _refused(second, "count_open")


@pytest.mark.parametrize("submit_first", [True, False])
def test_entry_and_submit(
    take: Take, actor: Actor, test_engine: Engine, submit_first: bool
) -> None:
    pan, pot = take.stocked("PAN", "20", "10"), take.stocked("POT", "20", "10")
    take.start()
    take.enter(pan, "20")
    calls = [_submit(take, actor), _count(take, actor, pot, "19")]
    first, second = overlap(test_engine, *(calls if submit_first else reversed(calls)))
    assert not isinstance(first, Exception), first
    if submit_first:
        _refused(second, "count_status")
        assert first.progress.counted == 1
    else:
        assert second.progress.counted == 2


def test_two_people_on_one_item(take: Take, actor: Actor, test_engine: Engine) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    first, second = overlap(
        test_engine, _count(take, actor, pan, "12"), _count(take, actor, pan, "8"))
    assert not isinstance(first, Exception), first
    _refused(second, "already_counted")
    assert len(take.entries()) == 1


def test_one_new_item_scanned_by_two(take: Take, actor: Actor, test_engine: Engine) -> None:
    found = take.item("FOUND")
    take.start()
    first, second = overlap(
        test_engine, _count(take, actor, found, "1"), _count(take, actor, found, "1"))
    assert not isinstance(first, Exception), first
    _refused(second, "already_counted")


def test_direct_correction_and_approval(take: Take, actor: Actor, test_engine: Engine) -> None:
    """The correction is refused while the item is counted. One that waited for the approval comes
    after the count, so it is a new fact."""
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "17")
    take.submit()
    payload = AdjustStockRequest.model_validate({
        "item_id": pan, "location_id": take.main, "quantity": "1", "direction": "decrease",
        "reason": "Broken"})
    before = take.snapshot()
    with pytest.raises(ConflictError) as refused:
        adjust_stock(take.db, payload, **actor.args)
    take.db.rollback()
    assert refused.value.code == "being_counted" and take.snapshot() == before
    approval, correction = overlap(
        test_engine, _approve(take, actor), lambda db: adjust_stock(db, payload, **actor.args))
    assert approval.status == "posted", approval
    assert not isinstance(correction, Exception), correction
    assert take.at_location(pan)[0] == 16
    take.check()


def test_correction_and_entry(take: Take, actor: Actor, test_engine: Engine) -> None:
    """An adjustment is approved while the item is entered for the first time. The entry waits
    and starts after it; the other way round the adjustment is refused."""
    pan = take.stocked("PAN", "20", "10")
    take.start()
    asked = take.ask(pan, "damaged", direction="decrease", quantity="2")

    def approve(db: Any) -> Any:
        return approve_adjustment_request(
            db, uuid.UUID(asked["id"]), decision_notes=None, **actor.args)

    first, second = overlap(test_engine, _count(take, actor, pan, "18"), approve)
    assert not isinstance(first, Exception), first
    _refused(second, "being_counted")
    take.do("cancel", {"reason": "Again"})
    take.start()
    first, second = overlap(test_engine, approve, _count(take, actor, pan, "18"))
    assert first.status == "approved" and not isinstance(second, Exception), (first, second)
    assert take.problems() == {}
    take.post()
    assert take.at_location(pan)[0] == 18
    take.check()


def test_leaving_out_and_approval(take: Take, actor: Actor, test_engine: Engine) -> None:
    pan, pot = take.stocked("PAN", "20", "10"), take.stocked("POT", "20", "10")
    take.start()
    take.enter(pan, "17")
    take.enter(pot, "17")
    take.submit()
    count_id = uuid.UUID(take.count["id"])
    left, approval = overlap(
        test_engine,
        lambda db: service.leave_out(
            db, count_id, item_ids=[uuid.UUID(pan)], reason="Not sure", **actor.args),
        _approve(take, actor),
    )
    assert left.status == "submitted"
    _refused(approval, "count_changed")
    assert take.at_location(pan)[0] == 20


def _receive(take: Take, actor: Actor, *items: str, quantity: str = "5") -> Call:
    po = take.order(
        *({"item_id": i, "quantity_ordered": quantity, "unit_cost": "10"} for i in items))
    payload = PurchaseOrderReceiveRequest.model_validate({"lines": [
        {"po_item_id": ln["id"], "quantity_received": quantity} for ln in po["items"]]})
    return lambda db: purchasing_service.receive_purchase_order_items(
        db, uuid.UUID(po["id"]), payload, **actor.args)


def _send(take: Take, actor: Actor, item: str) -> Call:
    payload = StockTransferCreateRequest.model_validate({
        "source_location_id": take.main, "dest_location_id": take.b2_loc,
        "dispatch_immediately": True, "lines": [{"item_id": item, "quantity": "5"}]})
    return lambda db: create_transfer(db, payload, **actor.args)


@pytest.mark.parametrize("what", ["receipt", "transfer"])
@pytest.mark.parametrize("document_first", [True, False])
def test_receipt_or_transfer_and_entry(
    take: Take, actor: Actor, test_engine: Engine, what: str, document_first: bool
) -> None:
    pan = take.stocked("PAN", "20", "10")
    moved = 5 if what == "receipt" else -5
    document = (_receive if what == "receipt" else _send)(take, actor, pan)
    take.start()
    counted = 19 + (moved if document_first else 0)
    calls = [document, _count(take, actor, pan, str(counted))]
    results = overlap(test_engine, *(calls if document_first else reversed(calls)))
    assert not any(isinstance(r, Exception) for r in results), results
    assert take.problems() == {}
    take.post()
    assert take.at_location(pan)[0] == 19 + moved
    take.check()


@pytest.mark.parametrize("what", ["receipt", "transfer"])
@pytest.mark.parametrize("document_first", [True, False])
def test_receipt_or_transfer_and_approval(
    take: Take, actor: Actor, test_engine: Engine, what: str, document_first: bool
) -> None:
    pan = take.stocked("PAN", "20", "10")
    document = (_receive if what == "receipt" else _send)(take, actor, pan)
    take.start()
    take.enter(pan, "19")
    take.submit()
    calls = [document, _approve(take, actor)]
    results = overlap(test_engine, *(calls if document_first else reversed(calls)))
    assert not any(isinstance(r, Exception) for r in results), results
    assert take.at_location(pan)[0] == (24 if what == "receipt" else 14)
    take.check()


def _switch(actor: Actor, item: str) -> Call:
    on = BatchTrackingRequest(track_batch=True, track_expiry=True, reason="It has dates")
    return lambda db: set_batch_tracking(db, uuid.UUID(item), on, actor_id=actor.id)


@pytest.mark.parametrize("switch_first", [True, False])
def test_tracking_switch_and_entry(
    take: Take, actor: Actor, test_engine: Engine, switch_first: bool
) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    calls = [_switch(actor, pan), _count(take, actor, pan, "19")]
    first, second = overlap(test_engine, *(calls if switch_first else reversed(calls)))
    assert not isinstance(first, Exception), first
    if switch_first:
        assert isinstance(second, ValidationDomainError) and second.code == "batch_required"
    else:
        _refused(second, "being_counted")
    take.check()


def test_tracking_switch_and_approval(take: Take, actor: Actor, test_engine: Engine) -> None:
    pan = take.stocked("PAN", "20", "10")
    take.start()
    take.enter(pan, "19")
    take.submit()
    approval, switched = overlap(test_engine, _approve(take, actor), _switch(actor, pan))
    assert approval.status == "posted" and not isinstance(switched, Exception), switched
    assert take.lots(pan) == {"OLD": 19}
    take.check()


def test_new_balance_against_a_receipt(
    take: Take, actor: Actor, test_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two items, the second one never in stock here. The receipt holds the first balance and
    wants the second; the entry must not hold the second while it waits for the first."""
    ids = sorted([take.item("ONE"), take.item("TWO")])
    take.buy(ids[0], "20", "10")
    receipt = _receive(take, actor, *ids)
    take.start()
    payload = CountEntriesRequest.model_validate({"source": "live", "items": [
        {"item_id": i, "age_seconds": 0, "parts": [{"quantity": "5"}]} for i in ids]})
    count_id = uuid.UUID(take.count["id"])
    entry: list[Any] = []

    with test_engine.connect() as conn, test_engine.connect() as watch:
        watch = watch.execution_options(isolation_level="AUTOCOMMIT")
        pid = conn.scalar(text("SELECT pg_backend_pid()"))
        conn.rollback()

        def save() -> None:
            with Session(conn, autoflush=False, expire_on_commit=False) as db:
                try:
                    entry.append(service.save_entries(
                        db, count_id, payload, idempotency_key=_key(None), **actor.args))
                except Exception as exc:  # noqa: BLE001 - a deadlock; the test looks at it
                    entry.append(exc)

        other = threading.Thread(target=save)
        lock = purchasing_service.lock_or_create_balance

        def lock_then_let_the_entry_wait(db: Any, **which: Any) -> Any:
            found = lock(db, **which)
            if other.ident is None:
                other.start()
                deadline = time.monotonic() + 15
                waits = text("SELECT coalesce(wait_event_type = 'Lock', false) "
                             "FROM pg_stat_activity WHERE pid = :pid")
                while not watch.scalar(waits, {"pid": pid}):
                    assert time.monotonic() < deadline and other.is_alive(), entry
                    time.sleep(0.02)
            return found

        monkeypatch.setattr(
            purchasing_service, "lock_or_create_balance", lock_then_let_the_entry_wait)
        with Session(test_engine, autoflush=False, expire_on_commit=False) as db:
            receipt(db)
        other.join(timeout=30)
    assert len(entry) == 1 and not isinstance(entry[0], Exception), entry
    assert [take.at_location(i)[0] for i in ids] == [25, 5]
    assert take.problems() == {}
    take.check()
