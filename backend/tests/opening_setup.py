"""Driver for the opening import tests: every file goes through the check first, and both must
agree about the first problem."""

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.models.settings import AuditLog
from tests.stock_take import Take

SETUP = "/api/setup"
STOCK = "sku,warehouse_code,quantity,unit,unit_cost,serial_numbers,batch_no,mfg_date,expiry_date"


class Opening(Take):
    def send_file(
        self, url: str, content: str, *, branch: str | None = None, by: TestClient | None = None,
        key: str | None = None, **extra: Any,
    ) -> Any:
        """Check, then import; returns the answer of the import."""
        headers = {"X-Branch-Id": branch} if branch is not None else {}
        body = {"csv_content": content, **extra}
        http = by or self.http
        checked = http.post(f"{url}/check", json=body, headers=headers)
        self.last_check = checked.json()
        if key is not None:
            headers["Idempotency-Key"] = key
        done = http.post(url, json=body, headers=headers)
        if checked.status_code != 200:
            assert done.status_code == checked.status_code, done.text
            assert done.json()["detail"] == checked.json()["detail"]
        elif problems := self.last_check["problems"]:
            first = problems[0]
            where = f"Row {first['row']}: " if first["row"] is not None else ""
            assert done.status_code in (403, 404, 409, 422), done.text
            assert done.json()["detail"].startswith(where + first["message"]), done.text
            assert ("more problem" in done.json()["detail"]) == (len(problems) > 1)
        else:
            assert done.status_code in (200, 201), done.text
        return done

    def load(self, kind: str, *lines: str, header: str = "", status: int = 201, **how: Any) -> Any:
        """Import a file; returns the batch, or the message of the refusal."""
        done = self.send_file(
            f"{SETUP}/import/{kind}", "\n".join([*([header] if header else []), *lines]), **how
        )
        assert done.status_code == status, f"{done.status_code} {done.text}"
        return done.json() if status == 201 else str(done.json()["detail"])

    def open(self, *lines: str, **how: Any) -> Any:
        """Opening stock; the columns of ``STOCK``."""
        return self.load("opening-stock", *lines, header=STOCK, **how)

    def undo(self, batch: Any, status: int = 200, key: str | None = None, **how: Any) -> Any:
        done = self.call(
            "POST", f"{SETUP}/imports/{batch['id']}/undo", {"reason": "Wrong file"}, status,
            key=key, **how,
        )
        return done if status == 200 else str(done["detail"])

    def messages(self) -> list[str]:
        return [p["message"] for p in self.last_check["problems"]]

    def warnings(self) -> list[str]:
        return [p["message"] for p in self.last_check["warnings"]]

    def audit(self, action: str) -> dict[str, Any]:
        self.db.expire_all()
        entry = self.db.scalar(
            select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.created_at.desc())
        )
        assert entry is not None
        return entry.details or {}

    def everything(self) -> dict[str, Any]:
        """Rows of every table and the next numbers of every sequence."""
        self.db.rollback()
        tables = self.db.scalars(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")
        ).all()
        out: dict[str, Any] = {
            t: self.db.scalar(text(f'SELECT count(*) FROM "{t}"')) for t in tables
        }
        out["numbers"] = self.db.execute(
            text("SELECT prefix, last_number FROM serial_sequences ORDER BY 1")
        ).all()
        out["stock"] = self.db.execute(
            text("SELECT item_id, location_id, quantity_on_hand, unit_cost "
                 "FROM inventory_balances ORDER BY 1, 2")
        ).all()
        self.db.rollback()
        return out

    def serial_status(self, number: str) -> str | None:
        return self.db.scalar(
            text("SELECT status FROM serial_units WHERE serial_number = :n"), {"n": number}
        )


def key() -> str:
    return uuid.uuid4().hex
