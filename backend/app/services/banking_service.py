"""ERP Phase 5a: bank register, manual bank transactions and statement reconciliation.

Bank accounts are the Chart-of-Accounts accounts with subtype ``cash_bank``; every
posting from any module (bill payments, expenses, customer receipts, bank
transactions...) appears in that account's register. Reconciliation marks individual
journal lines as cleared against a bank statement; a reconciliation can be completed
only when the cleared balance equals the statement ending balance.

Branches (Phase 1 part 2d): bank accounts stay shared GL accounts (``accounts.branch_id`` is a
later phase). A bank transaction belongs to the active write branch and its journal (both
lines, also for transfers between two bank accounts) posts on that branch. Registers and
transaction lists cover the request scope's branches; the account list shows the company
balance under "All branches" and otherwise the scope's net activity on the account
(``balance_scope = "branch_activity"``), which is not a bank balance.

**Bank reconciliation is company-wide in v1:** a bank statement covers the whole account, so
sessions are per bank account, candidate lines come from every branch (each line carries its
branch code), and every reconciliation endpoint (list, detail, start, clear, complete, void)
needs ``branches:all`` (403 otherwise). "One in progress" and "last completed statement" are
per account. ``bank_reconciliations.branch_id`` is metadata only (stamped with the head
office).
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import Select, and_, func, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    BankReconciliationStatus,
    BankTransactionStatus,
    BankTransactionType,
    JournalSourceType,
    JournalStatus,
)
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.auth import User
from app.models.banking import BankReconciliation, BankReconciliationLine, BankTransaction
from app.models.cash import Counter, DrawerSession
from app.models.shipment import Recipient
from app.schemas.accounting import JournalLineInput
from app.schemas.banking import (
    BankAccountSummaryOut,
    BankRegisterOut,
    BankTransactionCreateRequest,
    BankTransactionOut,
    BankTransactionReverseRequest,
    ReconciliationClearRequest,
    ReconciliationLineOut,
    ReconciliationOut,
    ReconciliationStartRequest,
    ReconciliationVoidRequest,
    RegisterLineOut,
)
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    lock_accounts,
    quantize_money,
    validate_non_control_account,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_record_in_scope,
    branch_codes,
)
from app.services.branch_service import default_branch_id
from app.services.cash_guard import cash_date, refuse_drawer, reversal_date
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.sequence_service import next_sequence_codes

BANK_TXN_PREFIX = "QST-BNK"
# Journals whose lines hit the GL (a reversed journal's lines still count; its reversal
# journal carries the compensating lines).
EFFECTIVE_JOURNAL_STATUSES = (JournalStatus.POSTED.value, JournalStatus.REVERSED.value)
ACTIVE_REC_STATUSES = (
    BankReconciliationStatus.IN_PROGRESS.value,
    BankReconciliationStatus.COMPLETED.value,
)


# --------------------------------------------------------------------------- helpers


def get_bank_account(db: Session, account_id: uuid.UUID, *, for_update: bool = False) -> Account:
    stmt = select(Account).where(Account.id == account_id)
    if for_update:
        stmt = stmt.with_for_update()
    acc = db.scalar(stmt)
    if acc is None:
        raise NotFoundError("Bank account not found")
    if acc.account_subtype != AccountSubtype.CASH_BANK.value:
        raise ValidationDomainError(
            f"Account '{acc.code} - {acc.name}' is not a Cash / Bank account"
        )
    return acc


def _usernames(db: Session) -> dict[uuid.UUID, str]:
    return {u.id: u.username for u in db.scalars(select(User)).all()}


def _recipient_names(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return {r.id: r.name for r in db.scalars(select(Recipient).where(Recipient.id.in_(ids)))}


def _reconciled_line_status(
    db: Session, line_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not line_ids:
        return {}
    rows = db.execute(
        select(BankReconciliationLine.journal_line_id, BankReconciliation.status)
        .join(BankReconciliation, BankReconciliation.id == BankReconciliationLine.reconciliation_id)
        .where(BankReconciliationLine.journal_line_id.in_(line_ids))
    ).all()
    return {
        jl_id: ("reconciled" if st == BankReconciliationStatus.COMPLETED.value else "cleared")
        for jl_id, st in rows
    }


def _bank_lines_query(account_id: uuid.UUID) -> Select[JournalLine, JournalEntry]:
    return (
        select(JournalLine, JournalEntry)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(
            JournalLine.account_id == account_id,
            JournalEntry.status.in_(EFFECTIVE_JOURNAL_STATUSES),
        )
    )


def _assert_txn_in_scope(
    db: Session, scope: BranchScope, txn_id: uuid.UUID, *, for_write: bool
) -> None:
    branch_id = db.scalar(select(BankTransaction.branch_id).where(BankTransaction.id == txn_id))
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Bank transaction not found"
    )


RECONCILIATION_NEEDS_ALL = (
    "Bank reconciliation is company-wide; it needs the 'branches:all' permission"
)


def _require_company_wide(scope: BranchScope) -> None:
    """Reconciliation reads and writes cover every branch's lines: ``branches:all`` (403)."""
    if not scope.is_group:
        raise ForbiddenError(RECONCILIATION_NEEDS_ALL)


def _last_completed(db: Session, account_id: uuid.UUID) -> BankReconciliation | None:
    """Latest completed statement of the account (company-wide)."""
    return db.scalar(
        select(BankReconciliation)
        .where(
            BankReconciliation.bank_account_id == account_id,
            BankReconciliation.status == BankReconciliationStatus.COMPLETED.value,
        )
        .order_by(BankReconciliation.statement_date.desc(), BankReconciliation.completed_at.desc())
        .limit(1)
    )


# ----------------------------------------------------------------- accounts & register


def list_bank_accounts(db: Session, *, scope: BranchScope) -> list[BankAccountSummaryOut]:
    """Shared bank accounts.

    Under "All branches" (``branches:all``) ``gl_balance`` is the company balance of the
    account. Otherwise it is the scope's **net activity** on the account
    (``balance_scope = "branch_activity"``): a branch that pays from a shared account shows a
    negative figure, which is not the bank balance, so the UI labels it. Uncleared counts follow
    the same lines. Reconciliation fields are company-wide and only shown to group users.
    """
    bootstrap_accounting_defaults(db)
    company_view = scope.is_all and scope.is_group
    out: list[BankAccountSummaryOut] = []
    drawers = {
        counter.cash_account_id: counter for counter in db.scalars(select(Counter)).all()
    }
    accounts = db.scalars(
        select(Account)
        .where(Account.account_subtype == AccountSubtype.CASH_BANK.value)
        .order_by(Account.code.asc())
    ).all()
    figures = {
        r.account_id: r
        for r in db.execute(
            select(
                JournalLine.account_id,
                func.sum(JournalLine.debit - JournalLine.credit).label("balance"),
                func.count().filter(BankReconciliationLine.id.is_(None)).label("uncleared"),
            )
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .outerjoin(
                BankReconciliationLine,
                BankReconciliationLine.journal_line_id == JournalLine.id,
            )
            .where(
                JournalLine.account_id.in_([acc.id for acc in accounts]),
                JournalEntry.status.in_(EFFECTIVE_JOURNAL_STATUSES),
                scope.clause(JournalLine.branch_id),
            )
            .group_by(JournalLine.account_id)
        )
    }
    completed: dict[uuid.UUID, BankReconciliation] = {}
    in_progress: dict[uuid.UUID, uuid.UUID] = {}
    if scope.is_group:
        completed = {
            r.bank_account_id: r
            for r in db.scalars(
                select(BankReconciliation)
                .where(BankReconciliation.status == BankReconciliationStatus.COMPLETED.value)
                .distinct(BankReconciliation.bank_account_id)
                .order_by(
                    BankReconciliation.bank_account_id,
                    BankReconciliation.statement_date.desc(),
                    BankReconciliation.completed_at.desc(),
                )
            )
        }
        in_progress = dict(
            db.execute(
                select(BankReconciliation.bank_account_id, BankReconciliation.id).where(
                    BankReconciliation.status == BankReconciliationStatus.IN_PROGRESS.value
                )
            )
            .tuples()
            .all()
        )
    for acc in accounts:
        counter = drawers.get(acc.id)
        if counter is not None and not scope.is_visible(counter.branch_id):
            continue
        figure = figures.get(acc.id)
        last = completed.get(acc.id)
        out.append(
            BankAccountSummaryOut(
                id=acc.id,
                code=acc.code,
                name=acc.name,
                is_active=acc.is_active,
                counter_id=counter.id if counter is not None else None,
                gl_balance=quantize_money(Decimal(figure.balance if figure else 0)),
                balance_scope="company" if company_view else "branch_activity",
                last_reconciled_date=last.statement_date if last else None,
                last_reconciled_balance=last.statement_ending_balance if last else None,
                uncleared_count=figure.uncleared if figure else 0,
                in_progress_reconciliation_id=in_progress.get(acc.id),
            )
        )
    return out


def get_bank_register(
    db: Session,
    account_id: uuid.UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    scope: BranchScope,
) -> BankRegisterOut:
    """Register of the account's journal lines on the scope's branches."""
    acc = get_bank_account(db, account_id)
    opening = Decimal("0")
    if date_from is not None:
        opening = Decimal(
            db.scalar(
                select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0))
                .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
                .where(
                    JournalLine.account_id == acc.id,
                    JournalEntry.status.in_(EFFECTIVE_JOURNAL_STATUSES),
                    JournalEntry.entry_date < date_from,
                    scope.clause(JournalLine.branch_id),
                )
            )
            or 0
        )
    stmt = scope.filter(_bank_lines_query(acc.id), JournalLine.branch_id)
    if date_from is not None:
        stmt = stmt.where(JournalEntry.entry_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(JournalEntry.entry_date <= date_to)
    rows = db.execute(
        stmt.order_by(
            JournalEntry.entry_date.asc(), JournalEntry.entry_number.asc(), JournalLine.line_no
        )
    ).tuples().all()
    status_by_line = _reconciled_line_status(db, [jl.id for jl, _ in rows])
    payees = _recipient_names(db, {jl.recipient_id for jl, _ in rows if jl.recipient_id})
    running = opening
    lines: list[RegisterLineOut] = []
    for jl, je in rows:
        running += jl.debit - jl.credit
        lines.append(
            RegisterLineOut(
                journal_line_id=jl.id,
                journal_entry_id=je.id,
                entry_number=je.entry_number,
                entry_date=je.entry_date,
                source_type=je.source_type,
                source_reference=je.source_reference,
                memo=je.memo,
                description=jl.description,
                payee=payees.get(jl.recipient_id) if jl.recipient_id else None,
                deposit=jl.debit,
                payment=jl.credit,
                running_balance=quantize_money(running),
                cleared_status=status_by_line.get(jl.id, "uncleared"),
            )
        )
    return BankRegisterOut(
        account_id=acc.id,
        account_code=acc.code,
        account_name=acc.name,
        date_from=date_from,
        date_to=date_to,
        opening_balance=quantize_money(opening),
        closing_balance=quantize_money(running),
        lines=lines,
    )


# ------------------------------------------------------------------ bank transactions


def _txn_out(
    db: Session,
    txn: BankTransaction,
    users: dict[uuid.UUID, str],
    codes: dict[uuid.UUID, str],
) -> BankTransactionOut:
    return BankTransactionOut(
        id=txn.id,
        branch_id=txn.branch_id,
        branch_code=codes.get(txn.branch_id, ""),
        transaction_number=txn.transaction_number,
        transaction_type=txn.transaction_type,
        bank_account_id=txn.bank_account_id,
        bank_account_name=f"{txn.bank_account.code} - {txn.bank_account.name}",
        offset_account_id=txn.offset_account_id,
        offset_account_name=(
            f"{txn.offset_account.code} - {txn.offset_account.name}"
            if txn.offset_account
            else None
        ),
        to_bank_account_id=txn.to_bank_account_id,
        to_bank_account_name=(
            f"{txn.to_bank_account.code} - {txn.to_bank_account.name}"
            if txn.to_bank_account
            else None
        ),
        recipient_id=txn.recipient_id,
        payee_name=txn.payee_name or (txn.recipient.name if txn.recipient else None),
        transaction_date=txn.transaction_date,
        amount=txn.amount,
        reference_number=txn.reference_number,
        memo=txn.memo,
        status=txn.status,
        journal_entry_id=txn.journal_entry_id,
        reversal_journal_entry_id=txn.reversal_journal_entry_id,
        reversal_reason=txn.reversal_reason,
        created_by_username=users.get(txn.created_by),
        created_at=txn.created_at,
    )


def get_bank_transaction(
    db: Session, txn_id: uuid.UUID, *, scope: BranchScope | None = None
) -> BankTransactionOut:
    """One transaction; with a scope (API reads) a transaction of another branch is 404."""
    if scope is not None:
        _assert_txn_in_scope(db, scope, txn_id, for_write=False)
    txn = db.get(BankTransaction, txn_id)
    if txn is None:
        raise NotFoundError("Bank transaction not found")
    return _txn_out(db, txn, _usernames(db), branch_codes(db))


def list_bank_transactions(
    db: Session,
    *,
    bank_account_id: uuid.UUID | None = None,
    limit: int = 200,
    scope: BranchScope,
) -> list[BankTransactionOut]:
    stmt = scope.filter(
        select(BankTransaction).order_by(
            BankTransaction.transaction_date.desc(), BankTransaction.created_at.desc()
        ),
        BankTransaction.branch_id,
    )
    if bank_account_id is not None:
        stmt = stmt.where(
            (BankTransaction.bank_account_id == bank_account_id)
            | (BankTransaction.to_bank_account_id == bank_account_id)
        )
    users = _usernames(db)
    codes = branch_codes(db)
    return [_txn_out(db, t, users, codes) for t in db.scalars(stmt.limit(limit)).all()]


def create_bank_transaction(
    db: Session,
    payload: BankTransactionCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
    commit: bool = True,
) -> BankTransactionOut:
    """Post a deposit / withdrawal / transfer on the active write branch. A transfer between
    two (shared) bank accounts stays single-branch: both journal lines carry that branch."""
    doc_branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(doc_branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="bank_transaction_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return BankTransactionOut.model_validate(cached)

    bootstrap_accounting_defaults(db)
    bank = get_bank_account(db, payload.bank_account_id)
    if not bank.is_active:
        raise ConflictError(f"Bank account '{bank.code} - {bank.name}' is inactive")
    amount = quantize_money(payload.amount)
    if amount <= Decimal("0"):
        raise ValidationDomainError("Amount must be greater than zero")

    recipient: Recipient | None = None
    if payload.recipient_id is not None:
        recipient = db.get(Recipient, payload.recipient_id)
        if recipient is None:
            raise NotFoundError("Payee / recipient not found")
    payee = (payload.payee_name or "").strip() or (recipient.name if recipient else None)

    ttype = payload.transaction_type
    offset: Account | None = None
    to_bank: Account | None = None
    if ttype == BankTransactionType.TRANSFER:
        if payload.to_bank_account_id is None:
            raise ValidationDomainError("Transfers require to_bank_account_id")
        if payload.offset_account_id is not None:
            raise ValidationDomainError("Transfers move money between bank accounts only")
        to_bank = get_bank_account(db, payload.to_bank_account_id)
        if not to_bank.is_active:
            raise ConflictError(f"Bank account '{to_bank.code} - {to_bank.name}' is inactive")
        if to_bank.id == bank.id:
            raise ValidationDomainError("Cannot transfer to the same bank account")
    else:
        if payload.offset_account_id is None:
            raise ValidationDomainError(
                "Deposits and withdrawals require an offset (category) account"
            )
        if payload.to_bank_account_id is not None:
            raise ValidationDomainError("to_bank_account_id is only valid for transfers")
        offset = validate_non_control_account(db, payload.offset_account_id)
        if offset.account_subtype == AccountSubtype.CASH_BANK.value:
            raise ValidationDomainError(
                "Use a transfer to move money between cash / bank accounts"
            )

    txn_id = uuid.uuid4()
    lock_accounts(db, [a.id for a in (bank, to_bank, offset) if a is not None])
    txn_number = next_sequence_codes(db, prefix=BANK_TXN_PREFIX, count=1)[0]
    txn_date = cash_date(
        db, [a.id for a in (bank, to_bank) if a is not None], payload.transaction_date
    )
    desc = payload.memo.strip() if payload.memo and payload.memo.strip() else None
    rid = recipient.id if recipient else None

    if ttype == BankTransactionType.DEPOSIT:
        assert offset is not None
        lines = [
            JournalLineInput(
                account_id=bank.id, debit=amount, credit=Decimal("0"),
                recipient_id=rid, description=desc or f"Deposit {txn_number}",
            ),
            JournalLineInput(
                account_id=offset.id, debit=Decimal("0"), credit=amount,
                recipient_id=rid, description=desc or f"Deposit {txn_number}",
            ),
        ]
        memo = f"Bank deposit {txn_number} to {bank.name}"
    elif ttype == BankTransactionType.WITHDRAWAL:
        assert offset is not None
        lines = [
            JournalLineInput(
                account_id=offset.id, debit=amount, credit=Decimal("0"),
                recipient_id=rid, description=desc or f"Withdrawal {txn_number}",
            ),
            JournalLineInput(
                account_id=bank.id, debit=Decimal("0"), credit=amount,
                recipient_id=rid, description=desc or f"Withdrawal {txn_number}",
            ),
        ]
        memo = f"Bank withdrawal {txn_number} from {bank.name}"
    else:
        assert to_bank is not None
        lines = [
            JournalLineInput(
                account_id=to_bank.id, debit=amount, credit=Decimal("0"),
                description=desc or f"Transfer from {bank.name}",
            ),
            JournalLineInput(
                account_id=bank.id, debit=Decimal("0"), credit=amount,
                description=desc or f"Transfer to {to_bank.name}",
            ),
        ]
        memo = f"Bank transfer {txn_number}: {bank.name} -> {to_bank.name}"
    if payee:
        memo = f"{memo} ({payee})"

    je = create_and_post_journal_entry(
        db,
        entry_date=txn_date,
        memo=memo,
        lines=lines,
        source_type=JournalSourceType.BANK_TRANSACTION,
        source_id=str(txn_id),
        source_reference=txn_number,
        actor_id=actor_id,
        branch_id=doc_branch_id,
        commit=False,
    )
    txn = BankTransaction(
        branch_id=doc_branch_id,
        id=txn_id,
        transaction_number=txn_number,
        transaction_type=ttype.value,
        bank_account_id=bank.id,
        offset_account_id=offset.id if offset else None,
        to_bank_account_id=to_bank.id if to_bank else None,
        recipient_id=rid,
        payee_name=payee,
        transaction_date=txn_date,
        amount=amount,
        reference_number=(payload.reference_number or "").strip() or None,
        memo=desc,
        status=BankTransactionStatus.POSTED.value,
        journal_entry_id=je.id,
        created_by=actor_id,
    )
    db.add(txn)
    record_audit(
        db,
        actor_id=actor_id,
        action="bank_transaction.create",
        entity_type="bank_transaction",
        entity_id=str(txn_id),
        details={
            "transaction_number": txn_number,
            "type": ttype.value,
            "amount": str(amount),
            "bank_account": bank.code,
        },
    )
    db.flush()
    db.expire_all()
    out = get_bank_transaction(db, txn_id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="bank_transaction_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    if commit:
        db.commit()
    return out


def reverse_bank_transaction(
    db: Session,
    txn_id: uuid.UUID,
    payload: BankTransactionReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> BankTransactionOut:
    _assert_txn_in_scope(db, scope, txn_id, for_write=True)
    txn = db.scalar(
        select(BankTransaction).where(BankTransaction.id == txn_id).with_for_update()
    )
    if txn is None:
        raise NotFoundError("Bank transaction not found")
    if txn.status == BankTransactionStatus.REVERSED.value:
        raise ConflictError("Bank transaction is already reversed")

    orig_lines = list(
        db.scalars(
            select(JournalLine)
            .where(JournalLine.journal_entry_id == txn.journal_entry_id)
            .order_by(JournalLine.line_no)
        ).all()
    )
    if db.scalar(
        select(BankReconciliationLine.id)
        .where(BankReconciliationLine.journal_line_id.in_([ln.id for ln in orig_lines]))
        .limit(1)
    ):
        raise ConflictError(
            f"{txn.transaction_number} is cleared in a bank reconciliation; "
            "unclear it or void that reconciliation before reversing"
        )

    opened = db.scalar(
        select(DrawerSession.number).where(
            DrawerSession.opening_journal_entry_id == txn.journal_entry_id
        )
    )
    if opened is not None:
        raise ConflictError(
            f"This is the change money of cash drawer {opened}. Count and close the drawer "
            "instead: the cash goes back to the safe"
        )

    rev_je = create_and_post_journal_entry(
        db,
        entry_date=reversal_date(db, txn.journal_entry_id, payload.reversal_date),
        memo=f"Reverse {txn.transaction_number}: {payload.reason.strip()}",
        lines=[
            JournalLineInput(
                account_id=ln.account_id,
                debit=ln.credit,
                credit=ln.debit,
                recipient_id=ln.recipient_id,
                branch_id=ln.branch_id,
                description=f"Reversal of {txn.transaction_number}",
            )
            for ln in orig_lines
        ],
        source_type=JournalSourceType.REVERSAL,
        source_id=str(txn.id),
        source_reference=txn.transaction_number,
        reversed_entry_id=txn.journal_entry_id,
        actor_id=actor_id,
        branch_id=txn.branch_id,
        commit=False,
    )
    orig_je = db.get(JournalEntry, txn.journal_entry_id)
    if orig_je is not None:
        orig_je.status = JournalStatus.REVERSED.value
    txn.status = BankTransactionStatus.REVERSED.value
    txn.reversal_journal_entry_id = rev_je.id
    txn.reversed_by = actor_id
    txn.reversed_at = datetime.now(UTC)
    txn.reversal_reason = payload.reason.strip()
    record_audit(
        db,
        actor_id=actor_id,
        action="bank_transaction.reverse",
        entity_type="bank_transaction",
        entity_id=str(txn.id),
        details={"transaction_number": txn.transaction_number, "reason": txn.reversal_reason},
    )
    db.commit()
    return get_bank_transaction(db, txn.id)


# --------------------------------------------------------------------- reconciliation


def _rec_totals(db: Session, rec: BankReconciliation) -> tuple[Decimal, Decimal]:
    deposits, payments = db.execute(
        select(
            func.coalesce(func.sum(JournalLine.debit), 0),
            func.coalesce(func.sum(JournalLine.credit), 0),
        )
        .join(BankReconciliationLine, BankReconciliationLine.journal_line_id == JournalLine.id)
        .where(BankReconciliationLine.reconciliation_id == rec.id)
    ).one()
    return quantize_money(Decimal(deposits)), quantize_money(Decimal(payments))


def get_reconciliation(
    db: Session,
    rec_id: uuid.UUID,
    *,
    include_lines: bool = True,
    scope: BranchScope | None = None,
) -> ReconciliationOut:
    """One session; with a scope (API reads) ``branches:all`` is required. Candidate lines are
    the bank account's lines of every branch."""
    if scope is not None:
        _require_company_wide(scope)
    rec = db.get(BankReconciliation, rec_id)
    if rec is None:
        raise NotFoundError("Bank reconciliation not found")
    acc = rec.bank_account
    if rec.status == BankReconciliationStatus.IN_PROGRESS.value:
        deposits, payments = _rec_totals(db, rec)
    else:
        deposits, payments = rec.cleared_deposits, rec.cleared_payments
    cleared_balance = quantize_money(rec.beginning_balance + deposits - payments)
    users = _usernames(db)

    lines: list[ReconciliationLineOut] = []
    if include_lines:
        own_ids = set(
            db.scalars(
                select(BankReconciliationLine.journal_line_id).where(
                    BankReconciliationLine.reconciliation_id == rec.id
                )
            ).all()
        )
        stmt = _bank_lines_query(acc.id)
        if rec.status == BankReconciliationStatus.IN_PROGRESS.value:
            # Candidates: everything up to the statement date not cleared elsewhere.
            stmt = stmt.outerjoin(
                BankReconciliationLine,
                BankReconciliationLine.journal_line_id == JournalLine.id,
            ).where(
                JournalEntry.entry_date <= rec.statement_date,
                (BankReconciliationLine.id.is_(None))
                | (BankReconciliationLine.reconciliation_id == rec.id),
            )
        else:
            stmt = stmt.where(JournalLine.id.in_(own_ids or {uuid.uuid4()}))
        rows = db.execute(
            stmt.order_by(
                JournalEntry.entry_date.asc(),
                JournalEntry.entry_number.asc(),
                JournalLine.line_no,
            )
        ).tuples().all()
        payees = _recipient_names(db, {jl.recipient_id for jl, _ in rows if jl.recipient_id})
        line_codes = branch_codes(db)
        for jl, je in rows:
            lines.append(
                ReconciliationLineOut(
                    journal_line_id=jl.id,
                    entry_number=je.entry_number,
                    entry_date=je.entry_date,
                    source_type=je.source_type,
                    source_reference=je.source_reference,
                    description=jl.description or je.memo,
                    payee=payees.get(jl.recipient_id) if jl.recipient_id else None,
                    deposit=jl.debit,
                    payment=jl.credit,
                    cleared=jl.id in own_ids,
                    branch_id=jl.branch_id,
                    branch_code=line_codes.get(jl.branch_id, ""),
                )
            )

    return ReconciliationOut(
        id=rec.id,
        branch_id=rec.branch_id,
        branch_code=branch_codes(db).get(rec.branch_id, ""),
        bank_account_id=acc.id,
        bank_account_code=acc.code,
        bank_account_name=acc.name,
        statement_date=rec.statement_date,
        beginning_balance=rec.beginning_balance,
        statement_ending_balance=rec.statement_ending_balance,
        cleared_deposits=deposits,
        cleared_payments=payments,
        cleared_balance=cleared_balance,
        difference=quantize_money(rec.statement_ending_balance - cleared_balance),
        status=rec.status,
        notes=rec.notes,
        started_by_username=users.get(rec.started_by),
        started_at=rec.started_at,
        completed_by_username=users.get(rec.completed_by) if rec.completed_by else None,
        completed_at=rec.completed_at,
        void_reason=rec.void_reason,
        lines=lines,
    )


def list_reconciliations(
    db: Session, *, bank_account_id: uuid.UUID | None = None, scope: BranchScope
) -> list[ReconciliationOut]:
    _require_company_wide(scope)
    stmt = select(BankReconciliation).order_by(
        BankReconciliation.statement_date.desc(), BankReconciliation.started_at.desc()
    )
    if bank_account_id is not None:
        stmt = stmt.where(BankReconciliation.bank_account_id == bank_account_id)
    return [
        get_reconciliation(db, r.id, include_lines=False) for r in db.scalars(stmt).all()
    ]


def start_reconciliation(
    db: Session,
    payload: ReconciliationStartRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> ReconciliationOut:
    """Start a company-wide session (one in progress per account; needs branches:all).

    The row's ``branch_id`` is metadata: the head office."""
    _require_company_wide(scope)
    branch_id = default_branch_id(db)
    # Lock the bank account row to serialise reconciliation sessions per account.
    acc = get_bank_account(db, payload.bank_account_id, for_update=True)
    refuse_drawer(db, acc.id, "matched with a bank statement; counting it is its check")
    if db.scalar(
        select(BankReconciliation.id).where(
            BankReconciliation.bank_account_id == acc.id,
            BankReconciliation.status == BankReconciliationStatus.IN_PROGRESS.value,
        )
    ):
        raise ConflictError(
            f"A reconciliation for '{acc.code} - {acc.name}' is already in progress"
        )
    last = _last_completed(db, acc.id)
    if last is not None and payload.statement_date <= last.statement_date:
        raise ValidationDomainError(
            f"Statement date must be after the last reconciled statement "
            f"({last.statement_date.isoformat()})"
        )
    rec = BankReconciliation(
        branch_id=branch_id,
        bank_account_id=acc.id,
        statement_date=payload.statement_date,
        beginning_balance=last.statement_ending_balance if last else Decimal("0"),
        statement_ending_balance=quantize_money(payload.statement_ending_balance),
        status=BankReconciliationStatus.IN_PROGRESS.value,
        notes=payload.notes,
        started_by=actor_id,
    )
    db.add(rec)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="bank_reconciliation.start",
        entity_type="bank_reconciliation",
        entity_id=str(rec.id),
        details={
            "bank_account": acc.code,
            "statement_date": payload.statement_date.isoformat(),
            "statement_ending_balance": str(rec.statement_ending_balance),
        },
    )
    db.commit()
    return get_reconciliation(db, rec.id)


def _lock_in_progress(db: Session, rec_id: uuid.UUID) -> BankReconciliation:
    rec = db.scalar(
        select(BankReconciliation).where(BankReconciliation.id == rec_id).with_for_update()
    )
    if rec is None:
        raise NotFoundError("Bank reconciliation not found")
    if rec.status != BankReconciliationStatus.IN_PROGRESS.value:
        raise ConflictError(f"Reconciliation is '{rec.status}' and can no longer be edited")
    return rec


def set_reconciliation_lines(
    db: Session,
    rec_id: uuid.UUID,
    payload: ReconciliationClearRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> ReconciliationOut:
    """Clear / unclear lines of the session's bank account (any branch; needs branches:all)."""
    _require_company_wide(scope)
    rec = _lock_in_progress(db, rec_id)
    ids = list(dict.fromkeys(payload.journal_line_ids))
    rows = db.execute(
        select(
            JournalLine.id,
            JournalLine.account_id,
            JournalEntry.entry_date,
            JournalEntry.status,
        )
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(JournalLine.id.in_(ids))
    ).all()
    found = {r[0]: r for r in rows}
    for jl_id in ids:
        row = found.get(jl_id)
        if row is None:
            raise NotFoundError(f"Journal line {jl_id} not found")
        _, account_id, entry_date, je_status = row
        if account_id != rec.bank_account_id:
            raise ValidationDomainError("Journal line does not belong to this bank account")
        if je_status not in EFFECTIVE_JOURNAL_STATUSES:
            raise ValidationDomainError("Only posted journal lines can be cleared")
        if entry_date > rec.statement_date:
            raise ValidationDomainError(
                f"Line dated {entry_date.isoformat()} is after the statement date"
            )

    existing = {
        rl.journal_line_id: rl
        for rl in db.scalars(
            select(BankReconciliationLine).where(BankReconciliationLine.journal_line_id.in_(ids))
        ).all()
    }
    for jl_id in ids:
        link = existing.get(jl_id)
        if payload.cleared:
            if link is None:
                db.add(BankReconciliationLine(reconciliation_id=rec.id, journal_line_id=jl_id))
            elif link.reconciliation_id != rec.id:
                raise ConflictError("Journal line is already cleared in another reconciliation")
        elif link is not None:
            if link.reconciliation_id != rec.id:
                raise ConflictError("Journal line is cleared in another reconciliation")
            db.delete(link)
    db.flush()
    _ = actor_id
    db.commit()
    return get_reconciliation(db, rec.id)


def complete_reconciliation(
    db: Session, rec_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> ReconciliationOut:
    _require_company_wide(scope)
    rec = _lock_in_progress(db, rec_id)
    deposits, payments = _rec_totals(db, rec)
    cleared_balance = quantize_money(rec.beginning_balance + deposits - payments)
    difference = quantize_money(rec.statement_ending_balance - cleared_balance)
    if difference != Decimal("0"):
        raise ConflictError(
            f"Cannot finish: difference between statement and cleared balance is {difference}"
        )
    rec.cleared_deposits = deposits
    rec.cleared_payments = payments
    rec.status = BankReconciliationStatus.COMPLETED.value
    rec.completed_by = actor_id
    rec.completed_at = datetime.now(UTC)
    record_audit(
        db,
        actor_id=actor_id,
        action="bank_reconciliation.complete",
        entity_type="bank_reconciliation",
        entity_id=str(rec.id),
        details={
            "statement_date": rec.statement_date.isoformat(),
            "statement_ending_balance": str(rec.statement_ending_balance),
            "cleared_deposits": str(deposits),
            "cleared_payments": str(payments),
        },
    )
    db.commit()
    return get_reconciliation(db, rec.id)


def void_reconciliation(
    db: Session,
    rec_id: uuid.UUID,
    payload: ReconciliationVoidRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> ReconciliationOut:
    """Cancel an in-progress session, or undo the account's LATEST completed reconciliation."""
    _require_company_wide(scope)
    rec = db.scalar(
        select(BankReconciliation).where(BankReconciliation.id == rec_id).with_for_update()
    )
    if rec is None:
        raise NotFoundError("Bank reconciliation not found")
    get_bank_account(db, rec.bank_account_id, for_update=True)
    if rec.status == BankReconciliationStatus.VOIDED.value:
        raise ConflictError("Reconciliation is already voided")
    if rec.status == BankReconciliationStatus.COMPLETED.value:
        newer = db.scalar(
            select(BankReconciliation.id).where(
                and_(
                    BankReconciliation.bank_account_id == rec.bank_account_id,
                    BankReconciliation.id != rec.id,
                    BankReconciliation.status.in_(ACTIVE_REC_STATUSES),
                    BankReconciliation.statement_date >= rec.statement_date,
                )
            )
        )
        if newer is not None:
            raise ConflictError(
                "Only the most recent reconciliation can be undone; undo later ones first"
            )
    previous_status = rec.status
    for link in list(rec.lines):
        db.delete(link)
    rec.status = BankReconciliationStatus.VOIDED.value
    rec.voided_by = actor_id
    rec.voided_at = datetime.now(UTC)
    rec.void_reason = payload.reason.strip()
    record_audit(
        db,
        actor_id=actor_id,
        action="bank_reconciliation.void",
        entity_type="bank_reconciliation",
        entity_id=str(rec.id),
        details={"previous_status": previous_status, "reason": rec.void_reason},
    )
    db.commit()
    return get_reconciliation(db, rec.id, include_lines=False)
