"""Opening balances of ledger accounts from a CSV file, balanced against Opening Balance Equity."""

import uuid
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.sql import in_array
from app.domain.branch_scope import BranchScope
from app.domain.enums import JournalSourceType, JournalStatus, OpeningImportType
from app.models.accounting import Account, JournalEntry, JournalLine, OpeningImportBatch
from app.schemas.accounting import (
    ImportCheckOut,
    JournalLineInput,
    OpeningAccountBalanceImportRequest,
    OpeningImportBatchOut,
)
from app.services.accounting_service import (
    SUBLEDGER_CONTROL_SUBTYPES,
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.csv_files import COLUMN_LIMIT, CsvRow, csv_number
from app.services.idempotency_service import acquire_idempotency_guard, hash_request_payload
from app.services.opening_import_common import (
    ImportPlan,
    Row,
    finish,
    limited,
    opening_date,
    read_only,
    repeated,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings

IMPORT_SCOPE = "setup_import_opening_accounts"
COLUMNS = ("account_code", "debit", "credit", "description")
ZERO = Decimal("0")


class _AccountsPlan(ImportPlan):
    def __init__(
        self,
        db: Session,
        payload: OpeningAccountBalanceImportRequest,
        *,
        branch_id: uuid.UUID,
        lock: bool,
    ) -> None:
        super().__init__()
        self.lines: list[JournalLineInput] = []
        self.total = self.difference = ZERO
        opening_date(db, self, payload.as_of_date)
        equity_id = get_system_settings(db).default_opening_equity_account_id
        if equity_id is None:
            self.problem("Default Opening Balance Equity account missing")
            return
        sources = [
            CsvRow(
                idx,
                {
                    "account_code": r.account_code.strip(),
                    "debit": format(r.debit, "f"),
                    "credit": format(r.credit, "f"),
                    "description": (r.description or "").strip(),
                },
                False,
            )
            for idx, r in enumerate(payload.rows, start=1)
        ]
        if payload.csv_content:
            sources += self.read(
                payload.csv_content, columns=COLUMNS, required=("account_code",)
            )
        self.row_count = len(sources)
        if not sources:
            if not self.problems:
                self.problem("Provide CSV rows or account balance rows to import")
            return
        if lock:
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_opening_accounts'))"))
        rows = [Row(self, s, subject="account_code") for s in sources]
        codes = {r.text("account_code").upper() for r in rows} - {""}
        self.accounts = {
            a.code.upper(): a
            for a in db.scalars(
                select(Account)
                .where(in_array(func.upper(Account.code), codes))
                .execution_options(populate_existing=True)
            )
        }
        self.opened = _opened_accounts(db, branch_id, but=equity_id)
        for row in rows:
            self._read(row)
        if not self.lines:
            if not self.problems:
                self.problem("At least one non-zero opening balance row is required")
            return
        self._balance(equity_id, may_balance=payload.auto_balance_opening_equity)

    def _read(self, row: Row) -> None:
        code = row.required("account_code")
        debit = row.cell("debit", lambda raw: csv_number(raw, "debit")) or ZERO
        credit = row.cell("credit", lambda raw: csv_number(raw, "credit")) or ZERO
        description = row.cell("description", limited("description", 500))
        account = (
            row.attempt(lambda: self._account(code), "account_code") if code is not None else None
        )
        if debit > ZERO and credit > ZERO:
            row.problem("provide either debit or credit, not both")
        if not row.ok or account is None or debit == credit:
            return
        self.lines.append(
            JournalLineInput(
                account_id=account.id,
                debit=debit,
                credit=credit,
                description=description or f"Opening balance — {account.code} {account.name}",
            )
        )

    def _account(self, code: str) -> Account:
        account = self.accounts.get(code.upper())
        if account is None or not account.is_active:
            raise NotFoundError(f"active account '{code}' not found")
        if account.account_subtype in SUBLEDGER_CONTROL_SUBTYPES:
            raise ValidationDomainError(
                f"'{account.code} - {account.name}' is a control account carried by a subledger; "
                "import its opening balance as opening invoices, bills, vendor advances or the "
                "opening stock import instead"
            )
        if (journal := self.opened.get(account.id)) is not None:
            raise ConflictError(
                f"'{account.code} - {account.name}' already has an opening balance in this "
                f"branch ({journal}); reverse that journal with the same date first"
            )
        return account

    def _balance(self, equity_id: uuid.UUID, *, may_balance: bool) -> None:
        debits = quantize_money(sum((ln.debit for ln in self.lines), ZERO))
        credits = quantize_money(sum((ln.credit for ln in self.lines), ZERO))
        self.total = max(debits, credits)
        self.difference = debits - credits
        if self.total >= COLUMN_LIMIT:
            self.problem("The total of the file is too large")
        if self.difference == ZERO:
            return
        if not may_balance:
            self.problem(
                f"Opening balances do not balance (Debits {debits} vs Credits {credits})"
            )
            return
        self.notes.append(
            f"Debits {debits:,.2f}, credits {credits:,.2f}; the difference of "
            f"{abs(self.difference):,.2f} goes to Opening Balance Equity"
        )
        self.lines.append(
            JournalLineInput(
                account_id=equity_id,
                debit=max(-self.difference, ZERO),
                credit=max(self.difference, ZERO),
                description="Auto-balancing Opening Balance Equity offset",
            )
        )


def _opened_accounts(
    db: Session, branch_id: uuid.UUID, *, but: uuid.UUID
) -> dict[uuid.UUID, str]:
    """Accounts with an opening balance in the branch, imported or typed as a journal, that was
    not reversed, with the number of the journal. The balancing account ``but`` can take part in
    every import."""
    return {
        account_id: number
        for account_id, number in db.execute(
            select(JournalLine.account_id, JournalEntry.entry_number)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(
                JournalEntry.source_type == JournalSourceType.OPENING_BALANCE.value,
                JournalEntry.status == JournalStatus.POSTED.value,
                JournalLine.branch_id == branch_id,
                JournalLine.account_id != but,
            )
        ).tuples()
    }


def check_opening_account_balances(
    db: Session, payload: OpeningAccountBalanceImportRequest, *, scope: BranchScope
) -> ImportCheckOut:
    """Everything ``import_opening_account_balances`` would refuse; saves nothing."""
    branch_id = scope.require_write_branch()
    bootstrap_accounting_defaults(db)
    read_only(db)
    try:
        plan = _AccountsPlan(db, payload, branch_id=branch_id, lock=False)
        return plan.check_out(total_value=None if plan.problems else plan.total)
    finally:
        db.rollback()


def import_opening_account_balances(
    db: Session,
    payload: OpeningAccountBalanceImportRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> OpeningImportBatchOut:
    """Post the opening balances in one journal of the active branch (422 under 'All branches')."""
    branch_id = scope.require_write_branch()
    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope=IMPORT_SCOPE, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return repeated(db, cached)
    plan = _AccountsPlan(db, payload, branch_id=branch_id, lock=True)
    plan.refuse()

    batch_code = next_sequence_codes(db, prefix="OPEN-GL", count=1, width=5)[0]
    journal = create_and_post_journal_entry(
        db,
        entry_date=payload.as_of_date,
        memo=f"One-time opening account balances import ({batch_code})",
        lines=plan.lines,
        source_type=JournalSourceType.OPENING_BALANCE,
        source_id=batch_code,
        source_reference=batch_code,
        actor_id=actor_id,
        branch_id=branch_id,
        is_opening=True,
        post_immediately=True,
        commit=False,
    )
    settings = get_system_settings(db)
    if settings.accounting_go_live_date is None:
        settings.accounting_go_live_date = payload.as_of_date
    batch = OpeningImportBatch(
        batch_code=batch_code,
        import_type=OpeningImportType.OPENING_ACCOUNTS.value,
        file_name=payload.file_name or "opening_accounts.csv",
        as_of_date=payload.as_of_date,
        row_count=len(plan.lines),
        total_value=plan.total,
        journal_entry_id=journal.id,
        branch_id=branch_id,
        summary={
            "journal_entry_number": journal.entry_number,
            "auto_balanced_diff": str(plan.difference),
        },
        imported_by=actor_id,
    )
    db.add(batch)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.import_opening_accounts",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={"batch_code": batch_code, "total": str(plan.total), "je": journal.entry_number},
    )
    return finish(
        db, batch, scope=IMPORT_SCOPE, key=idempotency_key, request_hash=req_hash,
        actor_id=actor_id,
    )
