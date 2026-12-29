"""Branch master, user-branch assignments and per-user branch access resolution."""

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.enums import DrawerSessionStatus, RoleDataScope
from app.domain.permissions import has_permission
from app.models.auth import User
from app.models.branch import Branch, UserBranch
from app.models.cash import Counter, DrawerSession
from app.models.catalogue import Location
from app.models.inventory import InventoryBalance
from app.schemas.branches import BranchCreateRequest, BranchUpdateRequest
from app.services.audit_service import record_audit
from app.services.stock_count_guard import open_count_in_branch

logger = logging.getLogger(__name__)

BRANCHES_ALL_PERMISSION = "branches:all"

_AUDITED_FIELDS = (
    "code",
    "name",
    "name_bn",
    "address",
    "phone",
    "invoice_prefix",
    "vat_bin",
    "price_lock",
    "is_head_office",
    "is_active",
)


@dataclass(frozen=True)
class UserBranchAccess:
    """Active branches a user may work in, their default, and whether they see all branches."""

    branches: list[Branch]
    default_branch_id: uuid.UUID | None
    can_view_all: bool

    @property
    def allowed_ids(self) -> frozenset[uuid.UUID]:
        return frozenset(b.id for b in self.branches)


def _sort_key(branch: Branch) -> tuple[int, str]:
    return (0 if branch.is_head_office else 1, branch.code)


def get_head_office(db: Session) -> Branch | None:
    return db.scalar(select(Branch).where(Branch.is_head_office.is_(True)))


def default_branch_id(db: Session) -> uuid.UUID:
    """Head-office branch id: the branch of the hidden modules (shipments, manufacturing,
    disassembly), of company-wide system postings (depreciation run headers) and of legacy
    fixed assets without a branch."""
    ho_id = db.scalar(select(Branch.id).where(Branch.is_head_office.is_(True)))
    if ho_id is None:
        raise ValidationDomainError("No head office branch configured")
    return ho_id


def _single_branch_role(user: User) -> bool:
    return user.role.data_scope == RoleDataScope.SINGLE.value


def _can_view_all(user: User) -> bool:
    """``branches:all`` is the gate for all branches; a ``single`` data scope overrides it."""
    return has_permission(user, BRANCHES_ALL_PERMISSION) and not _single_branch_role(user)


def resolve_user_branch_access(db: Session, user: User) -> UserBranchAccess:
    """Compute the user's allowed active branches and effective default branch.

    Role data scope ``single`` narrows the allowed set to the effective default branch.
    """
    can_all = _can_view_all(user)
    assignments = db.execute(
        select(UserBranch, Branch)
        .join(Branch, Branch.id == UserBranch.branch_id)
        .where(UserBranch.user_id == user.id)
    ).all()

    if can_all:
        branches = list(db.scalars(select(Branch).where(Branch.is_active.is_(True))).all())
    else:
        branches = [branch for _ub, branch in assignments if branch.is_active]
    branches.sort(key=_sort_key)
    allowed = {b.id for b in branches}

    default_id = next(
        (ub.branch_id for ub, _b in assignments if ub.is_default and ub.branch_id in allowed),
        None,
    )
    if default_id is None and branches:
        # Fallback: head office when allowed (sorted first), else the first allowed branch.
        default_id = branches[0].id
    if _single_branch_role(user):
        branches = [b for b in branches if b.id == default_id]
    return UserBranchAccess(branches=branches, default_branch_id=default_id, can_view_all=can_all)


def list_branches(db: Session, user: User, *, include_inactive: bool = False) -> list[Branch]:
    """Branches the user may see: all for ``branches:all`` holders, else their assignments."""
    if _can_view_all(user):
        stmt = select(Branch)
        if not include_inactive:
            stmt = stmt.where(Branch.is_active.is_(True))
        rows = list(db.scalars(stmt).all())
        rows.sort(key=_sort_key)
        return rows
    return resolve_user_branch_access(db, user).branches


def get_branch(db: Session, user: User, branch_id: uuid.UUID) -> Branch:
    branch = db.get(Branch, branch_id)
    if branch is None or branch not in list_branches(db, user, include_inactive=True):
        raise NotFoundError("Branch not found")
    return branch


def _lock_branch_master(db: Session) -> None:
    """Serialize branch-master writes (code/prefix uniqueness checks, head-office takeover).

    Without this, two concurrent writers could both pass the uniqueness check or both try to
    become head office and fail on the unique index with an unhandled 500 instead of a 409.
    """
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_branch_master'))"))


def _ensure_unique(
    db: Session,
    *,
    code: str | None,
    invoice_prefix: str | None,
    exclude_id: uuid.UUID | None,
) -> None:
    if code is not None:
        stmt = select(Branch.id).where(func.upper(Branch.code) == code.upper())
        if exclude_id is not None:
            stmt = stmt.where(Branch.id != exclude_id)
        if db.scalar(stmt) is not None:
            raise ConflictError(f"Branch code '{code}' already exists")
    if invoice_prefix is not None:
        stmt = select(Branch.id).where(
            func.upper(Branch.invoice_prefix) == invoice_prefix.upper()
        )
        if exclude_id is not None:
            stmt = stmt.where(Branch.id != exclude_id)
        if db.scalar(stmt) is not None:
            raise ConflictError(f"Invoice prefix '{invoice_prefix}' is already used by a branch")


def _take_over_head_office(db: Session, branch: Branch) -> uuid.UUID | None:
    """Make ``branch`` the head office, unsetting the previous one first (partial unique)."""
    current = db.scalar(
        select(Branch).where(Branch.is_head_office.is_(True)).with_for_update()
    )
    previous_id: uuid.UUID | None = None
    if current is not None and current.id != branch.id:
        previous_id = current.id
        current.is_head_office = False
        db.flush()
    branch.is_head_office = True
    return previous_id


def _branch_holds_stock(db: Session, branch_id: uuid.UUID) -> bool:
    # Lock the branch's existing balance rows so a concurrent movement on them (which locks the
    # same rows in inventory_service.lock_or_create_balance) waits until this check commits.
    db.execute(
        select(InventoryBalance.id)
        .join(Location, Location.id == InventoryBalance.location_id)
        .where(Location.branch_id == branch_id)
        .with_for_update(of=InventoryBalance)
    ).all()
    hit = db.scalar(
        select(InventoryBalance.id)
        .join(Location, Location.id == InventoryBalance.location_id)
        .where(
            Location.branch_id == branch_id,
            or_(
                InventoryBalance.quantity_on_hand != 0,
                InventoryBalance.quantity_reserved != 0,
                InventoryBalance.quantity_quarantined != 0,
                InventoryBalance.quantity_in_transit != 0,
            ),
        )
        .limit(1)
    )
    return hit is not None


def create_branch(db: Session, payload: BranchCreateRequest, *, actor_id: uuid.UUID) -> Branch:
    _lock_branch_master(db)
    _ensure_unique(
        db, code=payload.code, invoice_prefix=payload.invoice_prefix, exclude_id=None
    )
    if payload.is_head_office and not payload.is_active:
        raise ValidationDomainError("The head office branch must be active")

    branch = Branch(
        code=payload.code,
        name=payload.name,
        name_bn=payload.name_bn,
        address=payload.address,
        phone=payload.phone,
        invoice_prefix=payload.invoice_prefix,
        vat_bin=payload.vat_bin,
        price_lock=payload.price_lock,
        is_head_office=False,
        is_active=payload.is_active,
    )
    db.add(branch)
    db.flush()
    details: dict[str, object] = {f: getattr(branch, f) for f in _AUDITED_FIELDS}
    if payload.is_head_office:
        previous = _take_over_head_office(db, branch)
        details["is_head_office"] = True
        details["previous_head_office_id"] = str(previous) if previous else None
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="branch.create",
        entity_type="branch",
        entity_id=str(branch.id),
        details=details,
    )
    db.commit()
    db.refresh(branch)
    return branch


def _branch_has_open_transfers(db: Session, branch_id: uuid.UUID) -> bool:
    """True while a dispatched transfer from/to the branch is not fully received/closed."""
    from app.domain.enums import StockTransferStatus
    from app.models.transfer import StockTransfer

    return (
        db.scalar(
            select(StockTransfer.id)
            .where(
                or_(
                    StockTransfer.source_branch_id == branch_id,
                    StockTransfer.dest_branch_id == branch_id,
                ),
                StockTransfer.status.in_(
                    [
                        StockTransferStatus.IN_TRANSIT.value,
                        StockTransferStatus.PARTIALLY_RECEIVED.value,
                    ]
                ),
            )
            .limit(1)
        )
        is not None
    )


def _branch_has_active_fixed_assets(db: Session, branch_id: uuid.UUID) -> bool:
    """True while the branch carries a fixed asset that is not disposed or voided."""
    from app.domain.enums import FixedAssetStatus
    from app.models.fixed_assets import FixedAsset

    return (
        db.scalar(
            select(FixedAsset.id)
            .where(
                FixedAsset.branch_id == branch_id,
                FixedAsset.status.notin_(
                    [FixedAssetStatus.DISPOSED.value, FixedAssetStatus.VOIDED.value]
                ),
            )
            .limit(1)
        )
        is not None
    )


def _branch_clearing_balance(db: Session, branch_id: uuid.UUID) -> Decimal:
    """Net (debit - credit) of the branch's posted lines on Inter-branch Clearing (1495)."""
    from app.domain.enums import JournalStatus
    from app.models.accounting import JournalEntry, JournalLine
    from app.services.settings_service import get_system_settings

    clearing_id = get_system_settings(db).default_interbranch_clearing_account_id
    if clearing_id is None:
        return Decimal("0")
    total = db.scalar(
        select(func.coalesce(func.sum(JournalLine.debit - JournalLine.credit), 0))
        .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
        .where(
            JournalLine.account_id == clearing_id,
            JournalLine.branch_id == branch_id,
            JournalEntry.status.in_(
                [JournalStatus.POSTED.value, JournalStatus.REVERSED.value]
            ),
        )
    )
    return Decimal(total or 0)


def update_branch(
    db: Session,
    branch_id: uuid.UUID,
    payload: BranchUpdateRequest,
    *,
    actor_id: uuid.UUID,
) -> Branch:
    _lock_branch_master(db)
    branch = db.scalar(select(Branch).where(Branch.id == branch_id).with_for_update())
    if branch is None:
        raise NotFoundError("Branch not found")

    fields = payload.model_fields_set
    before = {f: getattr(branch, f) for f in _AUDITED_FIELDS}

    new_code = payload.code if "code" in fields and payload.code is not None else None
    new_prefix = payload.invoice_prefix if "invoice_prefix" in fields else None
    _ensure_unique(db, code=new_code, invoice_prefix=new_prefix, exclude_id=branch.id)

    if new_code is not None:
        branch.code = new_code
    if "name" in fields and payload.name is not None:
        branch.name = payload.name
    for nullable_field in ("name_bn", "address", "phone", "invoice_prefix", "vat_bin"):
        if nullable_field in fields:
            setattr(branch, nullable_field, getattr(payload, nullable_field))
    if payload.price_lock is not None:
        branch.price_lock = payload.price_lock

    if payload.is_head_office is False and branch.is_head_office:
        raise ConflictError(
            "The head office cannot be unset; make another branch the head office instead"
        )
    if payload.is_active is False and branch.is_active:
        if branch.is_head_office or payload.is_head_office:
            raise ConflictError("The head office branch cannot be deactivated")
        if _branch_holds_stock(db, branch.id):
            raise ConflictError(
                "Branch cannot be deactivated while its locations hold stock"
            )
        open_count = open_count_in_branch(db, branch.id)
        if open_count is not None:
            raise ConflictError(
                f"Branch cannot be deactivated while stock take {open_count} is open; finish or "
                "cancel it first"
            )
        # Opening a drawer holds the branch row shared.
        open_counter = db.scalar(
            select(Counter.code)
            .join(DrawerSession, DrawerSession.counter_id == Counter.id)
            .where(
                DrawerSession.branch_id == branch.id,
                DrawerSession.status == DrawerSessionStatus.OPEN.value,
            )
            .limit(1)
        )
        if open_counter is not None:
            raise ConflictError(
                f"Branch cannot be deactivated while the cash drawer of counter {open_counter} "
                "is open; close it first"
            )
        if _branch_has_open_transfers(db, branch.id):
            raise ConflictError(
                "Branch cannot be deactivated while it is the source or destination of a "
                "transfer that is still in transit; receive it or close its shortfall first"
            )
        if _branch_has_active_fixed_assets(db, branch.id):
            raise ConflictError(
                "Branch cannot be deactivated while it carries fixed assets that are not "
                "disposed or voided"
            )
        clearing = _branch_clearing_balance(db, branch.id)
        if clearing != 0:
            raise ConflictError(
                "Branch cannot be deactivated while its Inter-branch Clearing (1495) "
                f"balance is not zero ({clearing}); settle it first"
            )
        branch.is_active = False
    elif payload.is_active is True:
        branch.is_active = True

    previous_head_office: uuid.UUID | None = None
    if payload.is_head_office is True and not branch.is_head_office:
        if not branch.is_active:
            raise ValidationDomainError("An inactive branch cannot become the head office")
        previous_head_office = _take_over_head_office(db, branch)

    db.flush()
    after = {f: getattr(branch, f) for f in _AUDITED_FIELDS}
    changes = {
        f: {"from": before[f], "to": after[f]} for f in _AUDITED_FIELDS if before[f] != after[f]
    }
    if previous_head_office is not None:
        changes["previous_head_office_id"] = {"from": str(previous_head_office), "to": None}
    record_audit(
        db,
        actor_id=actor_id,
        action="branch.update",
        entity_type="branch",
        entity_id=str(branch.id),
        details={"code": branch.code, "changes": changes},
    )
    db.commit()
    db.refresh(branch)
    return branch


def get_user_assignments(db: Session, user_id: uuid.UUID) -> list[tuple[UserBranch, Branch]]:
    if db.get(User, user_id) is None:
        raise NotFoundError("User not found")
    rows = db.execute(
        select(UserBranch, Branch)
        .join(Branch, Branch.id == UserBranch.branch_id)
        .where(UserBranch.user_id == user_id)
    ).all()
    result = [(ub, b) for ub, b in rows]
    result.sort(key=lambda pair: _sort_key(pair[1]))
    return result


def _write_assignments(
    db: Session,
    *,
    user_id: uuid.UUID,
    branch_ids: list[uuid.UUID],
    default_branch_id: uuid.UUID,
) -> None:
    db.execute(delete(UserBranch).where(UserBranch.user_id == user_id))
    db.flush()
    for bid in branch_ids:
        db.add(UserBranch(user_id=user_id, branch_id=bid, is_default=bid == default_branch_id))
    db.flush()


def set_user_branches(
    db: Session,
    *,
    user_id: uuid.UUID,
    branch_ids: list[uuid.UUID],
    default_branch_id: uuid.UUID,
    actor_id: uuid.UUID,
    actor: User | None = None,
) -> list[tuple[UserBranch, Branch]]:
    """Replace a user's branch assignments; the default must be one of them.

    With ``actor`` given, the actor must outrank the user (``assert_can_manage_user``).
    """
    from app.services.role_service import assert_can_manage_user

    user = db.scalar(
        select(User).where(User.id == user_id).with_for_update(key_share=True)
    )
    if user is None:
        raise NotFoundError("User not found")
    if actor is not None:
        assert_can_manage_user(actor, user)

    unique_ids = list(dict.fromkeys(branch_ids))
    if not unique_ids:
        raise ValidationDomainError("Assign at least one branch")
    if default_branch_id not in unique_ids:
        raise ValidationDomainError("The default branch must be one of the assigned branches")

    branches = {b.id: b for b in db.scalars(select(Branch).where(Branch.id.in_(unique_ids)))}
    missing = [str(bid) for bid in unique_ids if bid not in branches]
    if missing:
        raise NotFoundError(f"Branch not found: {', '.join(missing)}")
    inactive = [branches[bid].code for bid in unique_ids if not branches[bid].is_active]
    if inactive:
        raise ValidationDomainError(f"Inactive branches cannot be assigned: {', '.join(inactive)}")

    before = [
        {"branch_id": str(ub.branch_id), "is_default": ub.is_default}
        for ub in db.scalars(select(UserBranch).where(UserBranch.user_id == user_id))
    ]
    _write_assignments(
        db, user_id=user_id, branch_ids=unique_ids, default_branch_id=default_branch_id
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="branch.assign_users",
        entity_type="user",
        entity_id=str(user_id),
        details={
            "username": user.username,
            "before": before,
            "branch_ids": [str(bid) for bid in unique_ids],
            "branch_codes": [branches[bid].code for bid in unique_ids],
            "default_branch_id": str(default_branch_id),
        },
    )
    db.commit()
    return get_user_assignments(db, user_id)


def assign_initial_branches(
    db: Session,
    *,
    user_id: uuid.UUID,
    branch_ids: list[uuid.UUID] | None = None,
    default_branch_id: uuid.UUID | None = None,
) -> None:
    """Give a newly created user their branches (head office by default). Does not commit."""
    if branch_ids:
        unique_ids = list(dict.fromkeys(branch_ids))
        default_id = default_branch_id or unique_ids[0]
        if default_id not in unique_ids:
            raise ValidationDomainError(
                "The default branch must be one of the assigned branches"
            )
        found = set(
            db.scalars(
                select(Branch.id).where(Branch.id.in_(unique_ids), Branch.is_active.is_(True))
            )
        )
        if len(found) != len(unique_ids):
            raise NotFoundError("Branch not found or inactive")
        _write_assignments(db, user_id=user_id, branch_ids=unique_ids, default_branch_id=default_id)
        return

    head_office = get_head_office(db)
    if head_office is None:
        logger.warning("No head office branch exists; user %s has no branch assignment", user_id)
        return
    _write_assignments(
        db, user_id=user_id, branch_ids=[head_office.id], default_branch_id=head_office.id
    )
