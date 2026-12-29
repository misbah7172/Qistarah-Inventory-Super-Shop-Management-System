"""Accounting routes: Chart of Accounts, Fiscal Years/Periods, Journals, and GL Reconciliation."""

import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.domain.enums import AccountType
from app.models.auth import User
from app.models.cash import Counter
from app.schemas.accounting import (
    AccountCreateRequest,
    AccountOut,
    AccountUpdateRequest,
    FiscalYearCreateRequest,
    FiscalYearOut,
    GlReconciliationOut,
    JournalEntryCreateRequest,
    JournalEntryOut,
    JournalEntryReverseRequest,
    PeriodActionRequest,
)
from app.services.accounting_service import (
    close_accounting_period,
    create_account,
    create_fiscal_year,
    create_manual_journal_entry,
    delete_account,
    delete_draft_journal_entry,
    get_journal_entry,
    list_accounts,
    list_fiscal_years,
    list_journal_entries,
    post_draft_journal_entry,
    reconcile_general_ledger,
    reopen_accounting_period,
    reverse_journal_entry,
    scoped_account_balances,
    update_account,
)

router = APIRouter(prefix="/accounting", tags=["accounting"])


@router.get("/accounts", response_model=list[AccountOut])
def list_accounts_endpoint(
    include_inactive: bool = False,
    account_type: AccountType | None = None,
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[AccountOut]:
    """Chart of accounts. ``current_balance`` is the company balance under "All branches",
    otherwise the balance of the scope's branches' journal lines."""
    rows = list_accounts(db, include_inactive=include_inactive, account_type=account_type)
    out = [AccountOut.model_validate(a) for a in rows]
    drawers = dict(db.execute(select(Counter.cash_account_id, Counter.id)).tuples().all())
    for acc in out:
        acc.counter_id = drawers.get(acc.id)
    if not scope.is_all:
        balances = scoped_account_balances(db, scope)
        for acc in out:
            acc.current_balance = balances.get(acc.id, Decimal("0"))
    return out


@router.post("/accounts", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
def create_account_endpoint(
    payload: AccountCreateRequest,
    current_user: User = Depends(require_permission("accounting:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AccountOut:
    return AccountOut.model_validate(
        create_account(db, payload, actor_id=current_user.id)
    )


@router.patch("/accounts/{account_id}", response_model=AccountOut)
def update_account_endpoint(
    account_id: uuid.UUID,
    payload: AccountUpdateRequest,
    current_user: User = Depends(require_permission("accounting:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> AccountOut:
    return AccountOut.model_validate(
        update_account(db, account_id, payload, actor_id=current_user.id)
    )


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_account_endpoint(
    account_id: uuid.UUID,
    current_user: User = Depends(require_permission("accounting:write")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_account(db, account_id, actor_id=current_user.id)


@router.get("/fiscal-years", response_model=list[FiscalYearOut])
def list_fiscal_years_endpoint(
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[FiscalYearOut]:
    return list_fiscal_years(db)


@router.post("/fiscal-years", response_model=FiscalYearOut, status_code=status.HTTP_201_CREATED)
def create_fiscal_year_endpoint(
    payload: FiscalYearCreateRequest,
    current_user: User = Depends(require_permission("accounting:close_period")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FiscalYearOut:
    return create_fiscal_year(db, payload, actor_id=current_user.id)


@router.post("/periods/{period_id}/close", response_model=FiscalYearOut)
def close_period_endpoint(
    period_id: uuid.UUID,
    payload: PeriodActionRequest,
    current_user: User = Depends(require_permission("accounting:close_period")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FiscalYearOut:
    return close_accounting_period(
        db, period_id, reason=payload.reason, actor_id=current_user.id
    )


@router.post("/periods/{period_id}/reopen", response_model=FiscalYearOut)
def reopen_period_endpoint(
    period_id: uuid.UUID,
    payload: PeriodActionRequest,
    current_user: User = Depends(require_permission("accounting:reopen_period")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> FiscalYearOut:
    return reopen_accounting_period(
        db, period_id, reason=payload.reason, actor_id=current_user.id
    )


@router.get("/journal-entries", response_model=list[JournalEntryOut])
def list_journal_entries_endpoint(
    account_id: uuid.UUID | None = None,
    source_type: str | None = None,
    status_filter: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[JournalEntryOut]:
    return list_journal_entries(
        db,
        account_id=account_id,
        source_type=source_type,
        status_filter=status_filter,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        scope=scope,
    )


@router.post(
    "/journal-entries",
    response_model=JournalEntryOut,
    status_code=status.HTTP_201_CREATED,
)
def create_journal_entry_endpoint(
    payload: JournalEntryCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_permission("accounting:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JournalEntryOut:
    return create_manual_journal_entry(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.get("/journal-entries/{entry_id}", response_model=JournalEntryOut)
def get_journal_entry_endpoint(
    entry_id: uuid.UUID,
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JournalEntryOut:
    return get_journal_entry(db, entry_id, scope)


@router.post("/journal-entries/{entry_id}/post", response_model=JournalEntryOut)
def post_journal_entry_endpoint(
    entry_id: uuid.UUID,
    current_user: User = Depends(require_permission("accounting:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JournalEntryOut:
    return post_draft_journal_entry(db, entry_id, actor_id=current_user.id, scope=scope)


@router.delete("/journal-entries/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_draft_journal_entry_endpoint(
    entry_id: uuid.UUID,
    current_user: User = Depends(require_permission("accounting:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> None:
    delete_draft_journal_entry(db, entry_id, actor_id=current_user.id, scope=scope)


@router.post(
    "/journal-entries/{entry_id}/reverse",
    response_model=JournalEntryOut,
    status_code=status.HTTP_201_CREATED,
)
def reverse_journal_entry_endpoint(
    entry_id: uuid.UUID,
    payload: JournalEntryReverseRequest,
    current_user: User = Depends(require_permission("accounting:post")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> JournalEntryOut:
    return reverse_journal_entry(db, entry_id, payload, actor_id=current_user.id, scope=scope)


@router.get("/reconcile", response_model=GlReconciliationOut)
def reconcile_gl_endpoint(
    _user: User = Depends(require_permission("accounting:read")),  # noqa: B008
    # Company-wide control-account check: group users only (403 otherwise).
    _group: User = Depends(require_permission("branches:all")),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> GlReconciliationOut:
    return reconcile_general_ledger(db)
