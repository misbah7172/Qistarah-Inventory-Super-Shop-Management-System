"""Money documents that run at the same time must wait for each other, never deadlock.

``interrupt`` stops the first call in the middle, starts the second one and lets the first go on
when the second is blocked (or done). ``overlap`` (test_concurrent_documents) does the same at the
commit of the first call.
"""

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.domain.branch_scope import BranchScope
from app.domain.pricing import business_today
from app.models.accounting import Account
from app.models.auth import User
from app.models.cash import DrawerSession
from app.schemas.banking import BankTransactionCreateRequest
from app.schemas.cash import DayCloseRequest, DrawerCloseRequest, DrawerOpenRequest
from app.schemas.payables import ExpenseCreateRequest, ExpenseUpdateRequest
from app.schemas.sales import CustomerPaymentCreateRequest, QuickSaleRequest
from app.services import expense_return_service, quick_sale_service
from app.services.banking_service import create_bank_transaction
from app.services.day_close_service import close_day
from app.services.drawer_service import close_drawer, open_drawer
from app.services.expense_return_service import create_expense, update_expense
from app.services.quick_sale_service import create_quick_sale
from app.services.sales_service import create_customer_payment
from tests.cash_till import Till, set_clock
from tests.test_concurrent_documents import Actor, actor, overlap
from tests.test_document_posting_characterization import Shop, shop

__all__ = ["actor", "shop"]  # fixtures
Call = Callable[[Session], Any]


def interrupt(
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    where: tuple[Any, str],
    first: Call,
    second: Call,
) -> tuple[Any, Any]:
    """Results of both calls, where ``second`` starts just before the first call of the function
    ``where`` (module, name) inside ``first``. A refused or failed call gives its error."""
    results: list[Any] = [None, None]
    first_thread = threading.get_ident()
    with engine.connect() as conn_b, engine.connect() as watch:
        watch = watch.execution_options(isolation_level="AUTOCOMMIT")
        pid = conn_b.scalar(text("SELECT pg_backend_pid()"))
        conn_b.rollback()

        def run(index: int, db: Session, call: Call) -> None:
            try:
                results[index] = call(db)
            except Exception as exc:  # noqa: BLE001 - e.g. a deadlock; the test looks at it
                db.rollback()
                results[index] = exc

        def run_second() -> None:
            with Session(conn_b, autoflush=False, expire_on_commit=False) as db:
                run(1, db, second)

        other = threading.Thread(target=run_second)
        original = getattr(*where)

        def stopped(*args: Any, **kwargs: Any) -> Any:
            if threading.get_ident() == first_thread and other.ident is None:
                other.start()
                deadline = time.monotonic() + 15
                waiting = text(
                    "SELECT coalesce(wait_event_type = 'Lock', false) "
                    "FROM pg_stat_activity WHERE pid = :pid"
                )
                while other.is_alive() and not watch.scalar(waiting, {"pid": pid}):
                    assert time.monotonic() < deadline, "the second call neither waits nor ends"
                    time.sleep(0.02)
            return original(*args, **kwargs)

        monkeypatch.setattr(*where, stopped)
        with Session(engine, autoflush=False, expire_on_commit=False) as db:
            run(0, db, first)
        assert other.ident is not None, f"the first call was never stopped: {results[0]!r}"
        other.join(timeout=30)
        assert not other.is_alive()
        monkeypatch.setattr(*where, original)
    return results[0], results[1]


def ok(*results: Any) -> None:
    for result in results:
        assert not isinstance(result, Exception), repr(result)


def refused(result: Any, status: int) -> str:
    assert isinstance(result, AppError), repr(result)
    assert result.status_code == status, result.message
    return result.message


def account(db: Session, code: str) -> uuid.UUID:
    found = db.scalar(select(Account.id).where(Account.code == code))
    assert found is not None
    db.rollback()
    return found


def quick_sale(item: str, **extra: Any) -> QuickSaleRequest:
    line = {"item_id": item, "quantity": "1", "unit_price": "100"}
    return QuickSaleRequest.model_validate({"lines": [line], **extra})


def _transfer(source: Any, target: Any, amount: str = "5") -> BankTransactionCreateRequest:
    return BankTransactionCreateRequest.model_validate(
        {
            "transaction_type": "transfer",
            "bank_account_id": str(source),
            "to_bank_account_id": str(target),
            "amount": amount,
        }
    )


def _service(shop: Shop) -> str:
    return shop.item("WRAP", item_type="service", selling_price="100")


def test_quick_sale_and_customer_payment(
    shop: Shop, actor: Actor, test_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sale holds the receivables account when it takes the receipt number."""
    item = _service(shop)
    invoice = shop.invoice({"item_id": item, "quantity": "1", "unit_price": "100"})
    payment = CustomerPaymentCreateRequest.model_validate(
        {
            "customer_id": shop.customer,
            "allocations": [{"invoice_id": invoice["id"], "amount_applied": "100"}],
        }
    )
    sold, paid = interrupt(
        test_engine,
        monkeypatch,
        (quick_sale_service, "create_customer_payment"),
        lambda db: create_quick_sale(db, quick_sale(item), **actor.args),
        lambda db: create_customer_payment(db, payment, **actor.args),
    )
    ok(sold, paid)
    shop.reconcile()


def test_quick_sale_and_expense(
    shop: Shop, actor: Actor, test_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sale holds the journal number when it needs the cash account of the expense."""
    item = _service(shop)
    expense = ExpenseCreateRequest.model_validate(
        {
            "payee_name": "Tea stall",
            "payment_account_id": str(account(shop.db, "1000")),
            "lines": [{"account_id": str(account(shop.db, "6000")), "amount": "10"}],
        }
    )
    sold, spent = interrupt(
        test_engine,
        monkeypatch,
        (quick_sale_service, "create_customer_payment"),
        lambda db: create_quick_sale(db, quick_sale(item), **actor.args),
        lambda db: create_expense(db, expense, **actor.args),
    )
    ok(sold, spent)
    shop.reconcile()


def test_edited_expense_and_transfer(
    shop: Shop, actor: Actor, test_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edit posts two journals; the second one needs the account of the old payment."""
    cash, bank = account(shop.db, "1000"), account(shop.db, "1010")

    def body(money: uuid.UUID, cost: str) -> dict[str, Any]:
        return {
            "payee_name": "Landlord",
            "payment_account_id": str(money),
            "lines": [{"account_id": str(account(shop.db, cost)), "amount": "10"}],
        }

    old = shop.ok("/api/expenses", body(cash, "6000"))
    edit = ExpenseUpdateRequest.model_validate(body(bank, "6100"))
    other_bank = shop.ok(
        "/api/accounting/accounts",
        {"code": "1020", "name": "B", "account_type": "asset", "account_subtype": "cash_bank"},
    )["id"]
    move = _transfer(cash, other_bank)
    edited, moved = interrupt(
        test_engine,
        monkeypatch,
        (expense_return_service, "record_audit"),
        lambda db: update_expense(db, uuid.UUID(old["id"]), edit, **actor.args),
        lambda db: create_bank_transaction(db, move, **actor.args),
    )
    ok(edited, moved)
    shop.reconcile()


# --------------------------------------------------------------------------- cash drawers


class Desk:
    """Direct service calls on the counter of ``till``."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.scope = BranchScope.single(uuid.UUID(till.branch()))
        self.ids = {"boss": till.admin.user_id, "rina": till.cashier.user_id}
        till.db.rollback()

    def _user(self, db: Session, name: str) -> User:
        user = db.get(User, self.ids[name])
        assert user is not None
        return user

    def open(self, name: str) -> Call:
        body = DrawerOpenRequest.model_validate(
            {"counter_id": self.till.counter, "opening_float": "10"}
        )
        return lambda db: open_drawer(
            db, body, actor=self._user(db, name), scope=self.scope,
            idempotency_key=uuid.uuid4().hex,
        )

    def close(self, drawer: Any, counted: str) -> Call:
        body = DrawerCloseRequest.model_validate({"counted_cash": counted})
        return lambda db: close_drawer(
            db, uuid.UUID(drawer["id"]), body, actor=self._user(db, "rina"), scope=self.scope,
            idempotency_key=uuid.uuid4().hex,
        )

    def sell(self) -> Call:
        body = QuickSaleRequest.model_validate(self.till.cashier.sale("100"))
        self.till.db.rollback()
        return lambda db: create_quick_sale(
            db, body, actor_id=self.ids["rina"], scope=self.scope
        )

    def spend(self, account_id: str) -> Call:
        body = ExpenseCreateRequest.model_validate(self.till.cashier.expense(account_id, "10"))
        self.till.db.rollback()
        return lambda db: create_expense(
            db, body, actor_id=self.ids["rina"], scope=self.scope
        )

    def close_day(self, counted: str) -> Call:
        body = DayCloseRequest.model_validate({"safe_counted": counted, "note": "Counted"})
        return lambda db: close_day(
            db, business_today(), body, actor=self._user(db, "boss"), scope=self.scope,
            idempotency_key=uuid.uuid4().hex,
        )


@pytest.fixture()
def desk(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> Desk:
    # At noon the shop day is the date, also when the tests run after midnight.
    set_clock(monkeypatch, business_today(), "12:00")
    return Desk(Till(shop))


def test_two_people_open_one_counter(desk: Desk, test_engine: Engine) -> None:
    first, second = overlap(test_engine, desk.open("rina"), desk.open("boss"))
    ok(first)
    assert "already open by" in refused(second, 409)
    assert desk.till.db.query(DrawerSession).count() == 1
    assert desk.till.balance(desk.till.drawer) == 10
    desk.till.check()


@pytest.mark.parametrize("what", ["sale", "expense"])
def test_money_moves_while_the_drawer_closes(
    desk: Desk, test_engine: Engine, what: str
) -> None:
    """Whoever comes first wins: the closing counts it, or it finds the drawer closed."""
    till = desk.till
    call = desk.sell() if what == "sale" else desk.spend(till.drawer)
    after = "150" if what == "sale" else "40"
    drawer = till.cashier.open("50")
    till.db.rollback()
    moved, closed = overlap(test_engine, call, desk.close(drawer, after))
    if what == "sale":
        after_first = closed.expected_cash
        assert after_first == 150 and closed.difference == 0
    else:
        assert closed.expected_cash == 40 and closed.difference == 0
    ok(moved, closed)

    drawer = till.cashier.open("50")
    till.db.rollback()
    closed, moved = overlap(test_engine, desk.close(drawer, "50"), call)
    ok(closed)
    refused(moved, 409)
    assert closed.expected_cash == 50 and till.balance(till.drawer) == 0
    till.check()


def test_the_safe_changes_while_the_day_closes(desk: Desk, test_engine: Engine) -> None:
    till = desk.till
    spend = desk.spend(till.safe)
    spent, closed = overlap(test_engine, spend, desk.close_day("9990"))
    ok(spent, closed)
    assert closed.safe_expected == 9990 and closed.difference == 0
    till.admin.ok("POST", f"/branch-days/{business_today()}/reopen", {"reason": "Again"})
    till.db.rollback()
    closed, late = overlap(test_engine, desk.close_day("9990"), spend)
    ok(closed)
    assert "is closed" in refused(late, 409)
    till.check()
