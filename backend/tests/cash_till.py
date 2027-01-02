"""Driver for the tests of counters, cash drawers, payment methods and day close."""

import itertools
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.main import app
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.cash import DrawerSession, PaymentMode
from app.services.accounting_service import reconcile_general_ledger
from tests.conftest import (
    login_client,
    make_user,
    older_fiscal_years,
    set_role_permissions,
)
from tests.test_document_posting_characterization import Shop

DHAKA = ZoneInfo("Asia/Dhaka")
_keys = itertools.count(1)


def money(value: Any) -> Decimal:
    return Decimal(str(value))


def set_clock(monkeypatch: pytest.MonkeyPatch, day: date, hhmm: str) -> None:
    """The clock on the wall of the shop."""
    hour, minute = (int(part) for part in hhmm.split(":"))
    now = datetime(day.year, day.month, day.day, hour, minute, tzinfo=DHAKA)
    monkeypatch.setattr("app.domain.pricing.shop_now", lambda: now)


class Person:
    """One signed-in user."""

    def __init__(self, till: "Till", username: str, role: str) -> None:
        self.till = till
        self.user_id = make_user(till.db, username=username, role=role).id
        self.http = TestClient(app)
        self.http.headers.update(login_client(self.http, username))

    def send(
        self, method: str, url: str, body: Any = None, *, key: str | None = None,
        branch: str | None = None,
    ) -> Any:
        headers = {"Idempotency-Key": key or f"key-{next(_keys)}"}
        if branch is not None:
            headers["X-Branch-Id"] = branch
        res = self.http.request(method, f"/api{url}", json=body, headers=headers)
        self.till.db.expire_all()
        return res

    def ok(self, method: str, url: str, body: Any = None, **kw: Any) -> Any:
        res = self.send(method, url, body, **kw)
        assert res.status_code in (200, 201), f"{url}: {res.status_code} {res.text}"
        return res.json()

    def fails(self, status: int, method: str, url: str, body: Any = None, **kw: Any) -> str:
        """The message of a refused request, or its error code when it has one."""
        res = self.send(method, url, body, **kw)
        assert res.status_code == status, f"{url}: {res.status_code} {res.text}"
        out = res.json()
        self.till.message = str(out["detail"])
        return str(out.get("code") or out["detail"])

    # ------------------------------------------------------------------ cash drawer

    def open(self, amount: str = "0", counter: str | None = None, **kw: Any) -> Any:
        body = {"counter_id": counter or self.till.counter, "opening_float": amount}
        return self.ok("POST", "/drawer-sessions", body, **kw)

    def move(self, session: Any, direction: str, amount: str) -> Any:
        body = {"direction": direction, "amount": amount}
        return self.ok("POST", f"/drawer-sessions/{session['id']}/cash-moves", body)

    def close(self, session: Any, counted: str, **extra: Any) -> Any:
        body = {"counted_cash": counted, **extra}
        return self.ok("POST", f"/drawer-sessions/{session['id']}/close", body)

    # --------------------------------------------------------------------- documents

    def sale(self, amount: str, mode: str = "cash", **extra: Any) -> dict[str, Any]:
        return {
            "payment_mode_id": self.till.mode(mode),
            "lines": [{"item_id": self.till.item, "quantity": "1", "unit_price": amount}],
            **extra,
        }

    def sell(self, amount: str, mode: str = "cash", **extra: Any) -> Any:
        return self.ok("POST", "/sales/quick-sale", self.sale(amount, mode, **extra))

    def expense(self, account: str, amount: str, **extra: Any) -> dict[str, Any]:
        return {
            "payee_name": "Tea stall",
            "payment_account_id": account,
            "payment_method": "cash",
            "lines": [{"account_id": self.till.account("6000"), "amount": amount}],
            **extra,
        }


class Till:
    """Counter C1 in the head office, account 1000 as the safe with 10,000 in it, a cashier who
    may sell, and the admin."""

    def __init__(self, shop: Shop) -> None:
        self.shop, self.db, self.message = shop, shop.db, ""
        set_role_permissions(self.db, "cashier", add={"sales:post", "expenses:write"})
        self.admin = Person(self, "boss", "super_admin")
        self.cashier = Person(self, "rina", "cashier")
        self.item = shop.item("WRAP", item_type="service", selling_price="100")
        self.safe = self.account("1000")
        self.bank = self.account("1010")
        self.owner = self.new_account("3200", "Owner", "equity", "owner_equity")
        older_fiscal_years(self.db)
        self.put_in_safe("10000", "2026-01-01")
        self.admin.ok("PUT", "/counters/safe-account", {"account_id": self.safe})
        made = self.admin.ok(
            "POST", "/counters", {"code": "c1", "name": "Front", "default_float": "2000"}
        )
        self.counter, self.drawer = made["id"], made["cash_account_id"]

    def put_in_safe(self, amount: str, day: str) -> Any:
        return self.admin.ok(
            "POST",
            "/banking/transactions",
            {
                "transaction_type": "deposit", "bank_account_id": self.account("1000"),
                "offset_account_id": self.owner, "amount": amount, "transaction_date": day,
            },
        )

    def new_account(self, code: str, name: str, kind: str, subtype: str) -> str:
        body = {"code": code, "name": name, "account_type": kind, "account_subtype": subtype}
        return str(self.shop.ok("/api/accounting/accounts", body)["id"])

    def account(self, code: str) -> str:
        return str(self.db.scalar(select(Account.id).where(Account.code == code)))

    def balance(self, account_id: str) -> Decimal:
        self.db.expire_all()
        found = self.db.get(Account, uuid.UUID(account_id))
        assert found is not None
        return found.current_balance

    def mode(self, code: str) -> str:
        return str(self.db.scalar(select(PaymentMode.id).where(PaymentMode.code == code)))

    def wallet(self, code: str = "bkash", charge: str = "1.85", number: str = "1020") -> str:
        """Switch a payment method on with an account of its own."""
        account = self.new_account(number, f"{code} wallet", "asset", "cash_bank")
        self.admin.ok(
            "PATCH",
            f"/payment-modes/{self.mode(code)}",
            {"settlement_account_id": account, "charge_pct": charge, "is_active": True},
        )
        return account

    def session(self, session: Any) -> DrawerSession:
        self.db.expire_all()
        found = self.db.get(DrawerSession, uuid.UUID(session["id"]))
        assert found is not None
        return found

    def lines(self, journal_id: Any) -> dict[str, Decimal]:
        """Account code -> debit less credit of one journal."""
        rows = self.db.execute(
            select(Account.code, JournalLine.debit - JournalLine.credit)
            .join(JournalLine, JournalLine.account_id == Account.id)
            .where(JournalLine.journal_entry_id == uuid.UUID(str(journal_id)))
        ).all()
        return {code: amount for code, amount in rows}

    def journal_date(self, journal_id: Any) -> date:
        entry = self.db.get(JournalEntry, uuid.UUID(str(journal_id)))
        assert entry is not None
        return entry.entry_date

    def branch(self) -> str:
        return str(self.db.scalar(text("SELECT id FROM branches WHERE code = 'HO'")))

    def check(self) -> None:
        """Every control account ties, and every drawer holds exactly its open session."""
        self.shop.reconcile()
        assert reconcile_general_ledger(self.db).drawer_discrepancies == []
