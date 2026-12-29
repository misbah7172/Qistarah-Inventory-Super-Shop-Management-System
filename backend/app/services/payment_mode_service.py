"""Payment methods: which account the money of a card, bank or bKash payment goes to, and what the
provider keeps back.

The charge is a cost of the shop (owner decision): the invoice is settled in full, the account gets
the amount less the charge.
"""

import re
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.enums import AccountSubtype, PaymentMethod, PaymentModeKind
from app.models.accounting import Account
from app.models.branch import Branch
from app.models.cash import DrawerSession, PaymentMode
from app.models.sales import CustomerPayment
from app.schemas.cash import PaymentModeOut, PaymentModeUpdateRequest
from app.services.accounting_service import bootstrap_accounting_defaults
from app.services.audit_service import record_audit
from app.services.cash_guard import refuse_drawer
from app.services.settings_service import get_system_settings

ZERO = Decimal("0")
CENT = Decimal("0.01")

# The older column ``payment_method`` stays filled for lists and reports.
LEGACY_METHOD = {
    PaymentModeKind.CASH.value: PaymentMethod.CASH,
    PaymentModeKind.CARD.value: PaymentMethod.CARD,
    PaymentModeKind.BANK.value: PaymentMethod.BANK_TRANSFER,
    PaymentModeKind.MFS.value: PaymentMethod.OTHER,
}


@dataclass(frozen=True)
class ResolvedMode:
    """Where the money of a payment goes. Nothing is locked yet."""

    mode: PaymentMode
    account_id: uuid.UUID
    charge_account_id: uuid.UUID | None
    txn_ref: str | None

    @property
    def method(self) -> PaymentMethod:
        return LEGACY_METHOD[self.mode.kind]

    def charge(self, amount: Decimal) -> Decimal:
        return charge_of(amount, self.mode.charge_pct)


def charge_of(amount: Decimal, pct: Decimal) -> Decimal:
    """Rounded half up to 2 places, and never more than the amount."""
    return min(amount, (amount * pct / 100).quantize(CENT, rounding=ROUND_HALF_UP))


def clean_txn_ref(reference: str | None) -> str | None:
    """A transaction id as it is compared: capitals, no spaces."""
    cleaned = re.sub(r"\s+", "", reference or "").upper()
    if len(cleaned) > 64:
        raise ValidationDomainError("The transaction id is too long (at most 64 characters)")
    return cleaned or None


def resolve_payment_mode(
    db: Session,
    mode_id: uuid.UUID,
    *,
    branch_id: uuid.UUID,
    reference: str | None,
    session: DrawerSession | None,
) -> ResolvedMode:
    """The account and charge of a payment method. Cash goes to the drawer of ``session``, else to
    the safe of the branch."""
    mode = db.scalar(
        select(PaymentMode)
        .where(PaymentMode.id == mode_id)
        .execution_options(populate_existing=True)
    )
    if mode is None:
        raise NotFoundError("Payment method not found")
    if not mode.is_active:
        raise ConflictError(f"{mode.name} is switched off. Choose another payment method")

    if mode.kind == PaymentModeKind.CASH.value:
        account_id = (
            session.counter.cash_account_id
            if session is not None
            else db.scalar(select(Branch.safe_account_id).where(Branch.id == branch_id))
        )
        if account_id is None:
            raise ValidationDomainError(
                "Choose the account the cash goes to: this branch has no open drawer and no safe"
            )
        return ResolvedMode(mode, account_id, None, None)

    if mode.requires_reference and not (reference and reference.strip()):
        raise ValidationDomainError(f"Enter the transaction id of the {mode.name} payment")
    assert mode.settlement_account_id is not None  # CHECK active_has_account
    charge_account_id = None
    if mode.charge_pct > ZERO:
        charge_account_id = get_system_settings(db).default_payment_charge_account_id
        if charge_account_id is None:
            raise ValidationDomainError(
                "Choose the account for payment charges in the accounting settings first"
            )
    return ResolvedMode(
        mode,
        mode.settlement_account_id,
        charge_account_id,
        clean_txn_ref(reference) if mode.kind == PaymentModeKind.MFS.value else None,
    )


def refuse_used_txn_ref(
    db: Session, resolved: ResolvedMode, *, branch_id: uuid.UUID
) -> None:
    """One bKash transaction pays once. Call it after the account locks, so that two payments
    cannot check at the same time."""
    if resolved.txn_ref is None:
        return
    used = db.execute(
        select(CustomerPayment.payment_number, CustomerPayment.branch_id).where(
            CustomerPayment.payment_mode_id == resolved.mode.id,
            CustomerPayment.mfs_txn_ref == resolved.txn_ref,
            CustomerPayment.status == "posted",
        )
    ).first()
    if used is not None:
        # The receipt number of another branch stays private.
        where = f" on {used.payment_number}" if used.branch_id == branch_id else ""
        raise ConflictError(
            f"The {resolved.mode.name} transaction id {resolved.txn_ref} was already used{where}",
            code="txn_ref_used",
        )


# ------------------------------------------------------------------------------- the screen


def _out(mode: PaymentMode) -> PaymentModeOut:
    account = mode.settlement_account
    return PaymentModeOut(
        id=mode.id,
        code=mode.code,
        name=mode.name,
        name_bn=mode.name_bn,
        kind=PaymentModeKind(mode.kind),
        settlement_account_id=mode.settlement_account_id,
        settlement_account_name=f"{account.code} - {account.name}" if account else None,
        charge_pct=mode.charge_pct,
        requires_reference=mode.requires_reference,
        is_active=mode.is_active,
        sort_order=mode.sort_order,
    )


def list_payment_modes(db: Session, *, include_inactive: bool) -> list[PaymentModeOut]:
    bootstrap_accounting_defaults(db)
    stmt = (
        select(PaymentMode)
        .options(joinedload(PaymentMode.settlement_account))
        .order_by(PaymentMode.sort_order, PaymentMode.name)
    )
    if not include_inactive:
        stmt = stmt.where(PaymentMode.is_active)
    return [_out(mode) for mode in db.scalars(stmt)]


def lock_money_account(db: Session, account_id: uuid.UUID, *, what: str) -> Account:
    """An active money account that is not a drawer. The lock keeps it active until the commit."""
    db.flush()
    account = db.scalar(
        select(Account)
        .where(Account.id == account_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    if account is None:
        raise NotFoundError("Account not found")
    if not account.is_active:
        raise ConflictError(f"Account '{account.code} - {account.name}' is inactive")
    if account.account_subtype != AccountSubtype.CASH_BANK.value:
        raise ValidationDomainError(
            f"Account '{account.code} - {account.name}' must be a Cash / Bank account"
        )
    refuse_drawer(db, account_id, what)
    return account


def update_payment_mode(
    db: Session, mode_id: uuid.UUID, payload: PaymentModeUpdateRequest, *, actor_id: uuid.UUID
) -> PaymentModeOut:
    mode = db.scalar(
        select(PaymentMode)
        .where(PaymentMode.id == mode_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if mode is None:
        raise NotFoundError("Payment method not found")
    changes = {
        name: value
        for name, value in payload.model_dump(exclude_unset=True).items()
        if value != getattr(mode, name)
    }
    if mode.kind == PaymentModeKind.CASH.value and changes.keys() & {
        "settlement_account_id", "charge_pct", "requires_reference", "is_active",
    }:
        raise ValidationDomainError(
            "Cash is always on, has no charge and goes to the cash drawer or the safe"
        )
    before = {name: getattr(mode, name) for name in changes}
    for name, value in changes.items():
        setattr(mode, name, value)
    if mode.kind != PaymentModeKind.CASH.value:
        if mode.is_active and mode.settlement_account_id is None:
            raise ValidationDomainError(
                f"Choose the account that receives {mode.name} payments before you switch it on"
            )
        if mode.settlement_account_id is not None and changes.keys() & {
            "settlement_account_id", "is_active",
        }:
            lock_money_account(
                db, mode.settlement_account_id, what=f"the account for {mode.name} payments"
            )
            if db.scalar(
                select(Branch.id)
                .where(Branch.safe_account_id == mode.settlement_account_id)
                .limit(1)
            ):
                raise ValidationDomainError(
                    f"The safe only holds cash. Choose another account for {mode.name} payments"
                )
    if changes:
        plain: dict[str, Any] = {
            name: {
                "from": None if before[name] is None else str(before[name]),
                "to": None if value is None else str(value),
            }
            for name, value in changes.items()
        }
        record_audit(
            db,
            actor_id=actor_id,
            action="payment_mode.update",
            entity_type="payment_mode",
            entity_id=str(mode.id),
            details={"code": mode.code, "changes": plain},
        )
    db.commit()
    db.expire(mode)
    return _out(mode)
