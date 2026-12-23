"""ERP Phase 5a banking API: bank register, bank transactions and reconciliation."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.orm import Session

from app.api.deps import BranchScope, get_branch_scope, require_permission
from app.core.database import get_db
from app.models.auth import User
from app.schemas.banking import (
    BankAccountSummaryOut,
    BankRegisterOut,
    BankTransactionCreateRequest,
    BankTransactionOut,
    BankTransactionReverseRequest,
    ReconciliationClearRequest,
    ReconciliationOut,
    ReconciliationStartRequest,
    ReconciliationVoidRequest,
)
from app.services.banking_service import (
    complete_reconciliation,
    create_bank_transaction,
    get_bank_register,
    get_bank_transaction,
    get_reconciliation,
    list_bank_accounts,
    list_bank_transactions,
    list_reconciliations,
    reverse_bank_transaction,
    set_reconciliation_lines,
    start_reconciliation,
    void_reconciliation,
)

router = APIRouter(prefix="/banking", tags=["banking"])


@router.get("/accounts", response_model=list[BankAccountSummaryOut])
def list_bank_accounts_endpoint(
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BankAccountSummaryOut]:
    return list_bank_accounts(db, scope=scope)


@router.get("/accounts/{account_id}/register", response_model=BankRegisterOut)
def bank_register_endpoint(
    account_id: uuid.UUID,
    date_from: date | None = None,
    date_to: date | None = None,
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BankRegisterOut:
    return get_bank_register(
        db, account_id, date_from=date_from, date_to=date_to, scope=scope
    )


@router.get("/transactions", response_model=list[BankTransactionOut])
def list_bank_transactions_endpoint(
    bank_account_id: uuid.UUID | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[BankTransactionOut]:
    return list_bank_transactions(
        db, bank_account_id=bank_account_id, limit=limit, scope=scope
    )


@router.get("/transactions/{txn_id}", response_model=BankTransactionOut)
def get_bank_transaction_endpoint(
    txn_id: uuid.UUID,
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BankTransactionOut:
    return get_bank_transaction(db, txn_id, scope=scope)


@router.post(
    "/transactions", response_model=BankTransactionOut, status_code=status.HTTP_201_CREATED
)
def create_bank_transaction_endpoint(
    payload: BankTransactionCreateRequest,
    current_user: User = Depends(require_permission("banking:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> BankTransactionOut:
    return create_bank_transaction(
        db, payload, actor_id=current_user.id, scope=scope, idempotency_key=idempotency_key
    )


@router.post("/transactions/{txn_id}/reverse", response_model=BankTransactionOut)
def reverse_bank_transaction_endpoint(
    txn_id: uuid.UUID,
    payload: BankTransactionReverseRequest,
    current_user: User = Depends(require_permission("banking:write")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> BankTransactionOut:
    return reverse_bank_transaction(
        db, txn_id, payload, actor_id=current_user.id, scope=scope
    )


@router.get("/reconciliations", response_model=list[ReconciliationOut])
def list_reconciliations_endpoint(
    bank_account_id: uuid.UUID | None = None,
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ReconciliationOut]:
    return list_reconciliations(db, bank_account_id=bank_account_id, scope=scope)


@router.get("/reconciliations/{rec_id}", response_model=ReconciliationOut)
def get_reconciliation_endpoint(
    rec_id: uuid.UUID,
    _user: User = Depends(require_permission("banking:read")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReconciliationOut:
    return get_reconciliation(db, rec_id, scope=scope)


@router.post(
    "/reconciliations", response_model=ReconciliationOut, status_code=status.HTTP_201_CREATED
)
def start_reconciliation_endpoint(
    payload: ReconciliationStartRequest,
    current_user: User = Depends(require_permission("banking:reconcile")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReconciliationOut:
    return start_reconciliation(db, payload, actor_id=current_user.id, scope=scope)


@router.put("/reconciliations/{rec_id}/lines", response_model=ReconciliationOut)
def set_reconciliation_lines_endpoint(
    rec_id: uuid.UUID,
    payload: ReconciliationClearRequest,
    current_user: User = Depends(require_permission("banking:reconcile")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReconciliationOut:
    return set_reconciliation_lines(
        db, rec_id, payload, actor_id=current_user.id, scope=scope
    )


@router.post("/reconciliations/{rec_id}/complete", response_model=ReconciliationOut)
def complete_reconciliation_endpoint(
    rec_id: uuid.UUID,
    current_user: User = Depends(require_permission("banking:reconcile")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReconciliationOut:
    return complete_reconciliation(db, rec_id, actor_id=current_user.id, scope=scope)


@router.post("/reconciliations/{rec_id}/void", response_model=ReconciliationOut)
def void_reconciliation_endpoint(
    rec_id: uuid.UUID,
    payload: ReconciliationVoidRequest,
    current_user: User = Depends(require_permission("banking:reconcile")),  # noqa: B008
    scope: BranchScope = Depends(get_branch_scope),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> ReconciliationOut:
    return void_reconciliation(
        db, rec_id, payload, actor_id=current_user.id, scope=scope
    )
