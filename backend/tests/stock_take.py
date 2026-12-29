"""Driver for the stock take tests: starts, counts, submits and approves through the API."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app.models.inventory import StockMovement
from app.models.stock_count import StockCount, StockCountEntry, StockCountLine
from tests.test_batches import Lots

COUNTS = "/api/stock-counts"


class Take(Lots):
    """``Lots`` with one stock take at the main location. The admin does everything unless ``by``
    says otherwise; he is the only one who may approve, so he can approve his own count."""

    count: dict[str, Any]

    def call(
        self, method: str, url: str, body: Any = None, status: int = 200,
        by: TestClient | None = None, key: str | None = None, branch: str | None = None,
    ) -> Any:
        headers = {"Idempotency-Key": key or uuid.uuid4().hex}
        if branch is not None:
            headers["X-Branch-Id"] = branch
        res = (by or self.http).request(method, url, json=body, headers=headers)
        assert res.status_code == status, f"{url}: {res.status_code} {res.text}"
        return res.json()

    def start(self, status: int = 201, by: TestClient | None = None, **extra: Any) -> Any:
        out = self.call(
            "POST", COUNTS, {"location_id": self.main, **extra}, status, by=by
        )
        if status == 201:
            self.count = out
        return out

    @property
    def url(self) -> str:
        return f"{COUNTS}/{self.count['id']}"

    def do(self, action: str, body: Any = None, status: int = 200, **how: Any) -> Any:
        return self.call("POST", f"{self.url}/{action}", body, status, **how)

    def get(self, what: str = "", status: int = 200, **how: Any) -> Any:
        return self.call("GET", f"{self.url}{what}", None, status, **how)

    def enter(
        self, item: str, *quantities: str | dict[str, Any], status: int = 200, age: str = "0",
        mode: str | None = None, **how: Any,
    ) -> Any:
        """Count one item now; a part is a quantity or a whole ``parts`` row."""
        parts = [q if isinstance(q, dict) else {"quantity": q} for q in quantities]
        return self.do("entries", {"source": "live", "items": [
            {"item_id": item, "mode": mode, "age_seconds": age, "parts": parts}]}, status, **how)

    def paper(self, item: str, quantity: str, started: datetime, finished: datetime,
              status: int = 200, **how: Any) -> Any:
        return self.do("entries", {
            "source": "paper", "started_at": wall(started), "finished_at": wall(finished),
            "items": [{"item_id": item, "parts": [{"quantity": quantity}]}],
        }, status, **how)

    def submit(self, status: int = 200, **how: Any) -> Any:
        out = self.do("submit", None, status, **how)
        if status == 200:
            self.count = out
        return out

    def approve_count(self, status: int = 200, **how: Any) -> Any:
        extra = how.pop("extra", {})
        out = self.do(
            "approve", {"revision": self.count["revision"], **extra}, status, **how
        )
        if status == 200:
            self.count = out
        return out

    def post(self) -> Any:
        self.submit()
        return self.approve_count()

    def problems(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for p in self.get("/problems"):
            out.setdefault(p["sku"], set()).add(p["code"])
        return out

    def review(self, wanted: str = "all") -> dict[str, dict[str, Any]]:
        return {r["sku"]: r for r in self.get(f"/review?filter={wanted}")["items"]}

    def adjustment(self) -> Any:
        return self.ok(
            f"/api/inventory/adjustments/{self.count['stock_adjustment_id']}", method="GET"
        )

    def shift(self, hours: float) -> None:
        """Let everything so far have happened ``hours`` earlier, so that a paper sheet can lie in
        the past."""
        by = timedelta(hours=hours)
        self.db.rollback()
        for table, columns in (
            (StockMovement, ("created_at",)),
            (StockCount, ("created_at",)),
            (StockCountLine, ("started_at", "counted_at")),
            (StockCountEntry, ("started_at", "counted_at", "saved_at")),
        ):
            self.db.execute(
                update(table).values({c: getattr(table, c) - by for c in columns})
                .execution_options(synchronize_session=False)
            )
        self.db.execute(
            text("UPDATE stock_batch_entries SET created_at = created_at - :by"), {"by": by}
        )
        self.db.commit()

    def entries(self) -> list[StockCountEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(StockCountEntry).order_by(StockCountEntry.saved_at)))


def wall(moment: datetime) -> str:
    """The clock in the shop, as a user types it."""
    return moment.astimezone(ZoneInfo("Asia/Dhaka")).strftime("%Y-%m-%dT%H:%M")


def ago(**delta: float) -> datetime:
    return datetime.now(UTC) - timedelta(**delta)
