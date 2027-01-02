"""ERP Phase 5c: fixed asset register, monthly straight-line depreciation and disposal.

Conventions
-----------
* Straight line, full-month convention: an asset is depreciated starting with the month
  of its in-service date for ``useful_life_months`` months, down to its salvage value.
* Each month's charge is ``remaining depreciable / months left`` (quantised), and the
  final scheduled month takes the exact remainder, so the total always equals
  ``cost - salvage`` (also for imported assets with opening accumulated depreciation).
* Depreciation runs post one journal per month (Dr Depreciation Expense /
  Cr Accumulated Depreciation, one line pair per asset) through
  ``create_and_post_journal_entry``; months already depreciated are skipped (unique
  per asset+month), missed months are caught up in order, each in its own period.
* Disposal requires depreciation to be current up to the month before disposal, posts
  Dr Accumulated Depreciation + Dr proceeds / Cr Asset cost and books the difference
  to the gain/loss account.
"""

import calendar
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    AccountSubtype,
    AccountType,
    DepreciationRunStatus,
    FixedAssetAcquisitionMode,
    FixedAssetStatus,
    JournalSourceType,
    JournalStatus,
)
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.auth import User
from app.models.fixed_assets import DepreciationEntry, DepreciationRun, FixedAsset
from app.models.shipment import Recipient
from app.schemas.accounting import JournalLineInput
from app.schemas.fixed_assets import (
    DepreciationEntryOut,
    DepreciationPreviewLine,
    DepreciationPreviewOut,
    DepreciationRunOut,
    DepreciationRunReverseRequest,
    FixedAssetCreateRequest,
    FixedAssetDisposeRequest,
    FixedAssetOut,
    FixedAssetUpdateRequest,
    FixedAssetVoidRequest,
    ScheduleLineOut,
)
from app.services.accounting_service import (
    CONTROL_ACCOUNT_SUBTYPES,
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_location_in_scope,
    assert_record_in_scope,
    branch_codes,
)
from app.services.branch_service import default_branch_id
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.sequence_service import next_sequence_codes

ASSET_PREFIX = "QST-FA"
RUN_PREFIX = "QST-DEP"
DEFAULT_ASSET_ACCOUNT = "1500"
DEFAULT_ACCUM_ACCOUNT = "1550"
DEFAULT_EXPENSE_ACCOUNT = "6200"
DEFAULT_GAIN_LOSS_ACCOUNT = "4900"
DEPRECIABLE_STATUSES = (FixedAssetStatus.ACTIVE.value,)
LIVE_STATUSES = (FixedAssetStatus.ACTIVE.value, FixedAssetStatus.FULLY_DEPRECIATED.value)


# Branches (Phase 1 part 2d): a new asset belongs to the active write branch and its
# acquisition / disposal journals post there; ``fixed_assets.branch_id`` is nullable and a
# legacy NULL counts as the head office (visibility and postings). A depreciation run is a
# company-wide system action: it needs ``branches:all`` (any active branch header) plus
# ``fixed_assets:depreciate``; its journal header sits on the head office and every line on
# its asset's branch, so each branch's P&L carries its own depreciation. Run lists show only
# the entries of assets in scope (totals recomputed from those entries).


def _effective_branch_id(db: Session, a: FixedAsset) -> uuid.UUID:
    return a.branch_id or default_branch_id(db)


def _asset_branch_clause(db: Session, scope: BranchScope) -> Any:
    return scope.clause(func.coalesce(FixedAsset.branch_id, default_branch_id(db)))


def _assert_asset_in_scope(
    db: Session, scope: BranchScope, asset_id: uuid.UUID, *, for_write: bool
) -> None:
    row = db.execute(select(FixedAsset.branch_id).where(FixedAsset.id == asset_id)).first()
    branch_id = None if row is None else (row[0] or default_branch_id(db))
    assert_record_in_scope(scope, branch_id, for_write=for_write, message="Fixed asset not found")


def _require_company_wide(scope: BranchScope) -> None:
    if not scope.is_group:
        raise ForbiddenError(
            "Depreciation runs are company-wide; permission 'branches:all' is required"
        )


# ------------------------------------------------------------------- date helpers


def month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def _add_months_end(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    return month_end(date(d.year + y, m + 1, 1))


def _months_inclusive(start_end: date, stop_end: date) -> int:
    return (stop_end.year - start_end.year) * 12 + stop_end.month - start_end.month + 1


def first_period(a: FixedAsset) -> date:
    return month_end(a.in_service_date)


def final_period(a: FixedAsset) -> date:
    return _add_months_end(a.in_service_date, a.useful_life_months - 1)


def _next_period(a: FixedAsset) -> date:
    if a.depreciated_through is None:
        return first_period(a)
    return max(month_end(a.depreciated_through + timedelta(days=1)), first_period(a))


def _remaining(a: FixedAsset) -> Decimal:
    return quantize_money(a.cost - a.salvage_value - a.accumulated_depreciation)


def pending_depreciation(a: FixedAsset, through: date) -> list[tuple[date, Decimal]]:
    """Unposted (period_end, amount) pairs for ``a`` up to the month containing ``through``."""
    if a.status not in DEPRECIABLE_STATUSES:
        return []
    target = month_end(through)
    remaining = _remaining(a)
    period = _next_period(a)
    final = final_period(a)
    out: list[tuple[date, Decimal]] = []
    while remaining > Decimal("0") and period <= target:
        months_left = _months_inclusive(period, final) if period <= final else 1
        amount = remaining
        if months_left > 1:
            amount = min(remaining, quantize_money(remaining / months_left))
        if amount > Decimal("0"):
            out.append((period, amount))
            remaining -= amount
        period = _add_months_end(period, 1)
    return out


# ---------------------------------------------------------------- account helpers


def _account_by_code(db: Session, code: str) -> Account:
    acc = db.scalar(select(Account).where(Account.code == code))
    if acc is None:
        raise ValidationDomainError(f"Default GL account {code} is not configured")
    return acc


def _get_account(db: Session, account_id: uuid.UUID | None, default_code: str) -> Account:
    if account_id is None:
        return _account_by_code(db, default_code)
    acc = db.get(Account, account_id)
    if acc is None:
        raise NotFoundError(f"GL account {account_id} not found")
    return acc


def _require(acc: Account, *, subtypes: set[str] | None = None, types: set[str] | None = None,
             label: str) -> Account:
    if not acc.is_active:
        raise ConflictError(f"{label} '{acc.code} - {acc.name}' is inactive")
    if subtypes is not None and acc.account_subtype not in subtypes:
        raise ValidationDomainError(
            f"{label} '{acc.code} - {acc.name}' must be of subtype {', '.join(sorted(subtypes))}"
        )
    if types is not None and acc.account_type not in types:
        raise ValidationDomainError(
            f"{label} '{acc.code} - {acc.name}' must be an {' / '.join(sorted(types))} account"
        )
    return acc


def _require_offset(acc: Account, label: str, *, allow_opening_equity: bool = False) -> Account:
    if not acc.is_active:
        raise ConflictError(f"{label} '{acc.code} - {acc.name}' is inactive")
    if acc.account_subtype in {
        AccountSubtype.FIXED_ASSET.value,
        AccountSubtype.ACCUMULATED_DEPRECIATION.value,
    }:
        raise ValidationDomainError(f"{label} cannot be a fixed asset / depreciation account")
    allowed_control = (
        {AccountSubtype.OPENING_BALANCE_EQUITY.value} if allow_opening_equity else set()
    )
    if acc.account_subtype in CONTROL_ACCOUNT_SUBTYPES - allowed_control:
        raise ValidationDomainError(
            f"Control account '{acc.code} - {acc.name}' cannot be used here"
            + (
                "; record purchases on credit as a vendor bill to the fixed asset account "
                "and use 'already recorded'"
                if acc.account_subtype == AccountSubtype.ACCOUNTS_PAYABLE.value
                else ""
            )
        )
    return acc


# ------------------------------------------------------------------------ output


def _usernames(db: Session) -> dict[uuid.UUID, str]:
    return {u.id: u.username for u in db.scalars(select(User)).all()}


def _entry_out(e: DepreciationEntry) -> DepreciationEntryOut:
    return DepreciationEntryOut(
        id=e.id,
        run_id=e.run_id,
        run_number=e.run.run_number,
        asset_id=e.asset_id,
        asset_number=e.asset.asset_number,
        asset_name=e.asset.name,
        period_end=e.period_end,
        amount=e.amount,
        is_reversed=e.is_reversed,
    )


def _asset_out(
    db: Session,
    a: FixedAsset,
    *,
    with_entries: bool = False,
    codes: dict[uuid.UUID, str] | None = None,
    head_office_id: uuid.UUID | None = None,
) -> FixedAssetOut:
    """A list passes the branch codes and the head office, so they are read once."""
    entries: list[DepreciationEntryOut] = []
    if with_entries:
        entries = [
            _entry_out(e)
            for e in db.scalars(
                select(DepreciationEntry)
                .options(
                    selectinload(DepreciationEntry.run), selectinload(DepreciationEntry.asset)
                )
                .where(DepreciationEntry.asset_id == a.id)
                .order_by(DepreciationEntry.period_end.desc())
            ).all()
        ]
    def label(acc: Account) -> str:
        return f"{acc.code} - {acc.name}"

    branch_id = a.branch_id or head_office_id or default_branch_id(db)
    return FixedAssetOut(
        id=a.id,
        branch_id=branch_id,
        branch_code=(codes if codes is not None else branch_codes(db)).get(branch_id, ""),
        asset_number=a.asset_number,
        name=a.name,
        description=a.description,
        category=a.category,
        tag_number=a.tag_number,
        location_id=a.location_id,
        location_name=a.location.name if a.location else None,
        vendor_id=a.vendor_id,
        vendor_name=a.vendor.name if a.vendor else None,
        asset_account_id=a.asset_account_id,
        asset_account_name=label(a.asset_account),
        accumulated_depreciation_account_id=a.accumulated_depreciation_account_id,
        accumulated_depreciation_account_name=label(a.accumulated_depreciation_account),
        depreciation_expense_account_id=a.depreciation_expense_account_id,
        depreciation_expense_account_name=label(a.depreciation_expense_account),
        acquisition_date=a.acquisition_date,
        in_service_date=a.in_service_date,
        cost=a.cost,
        salvage_value=a.salvage_value,
        useful_life_months=a.useful_life_months,
        method=a.method,
        monthly_depreciation=quantize_money((a.cost - a.salvage_value) / a.useful_life_months),
        opening_accumulated_depreciation=a.opening_accumulated_depreciation,
        opening_depreciated_through=a.opening_depreciated_through,
        accumulated_depreciation=a.accumulated_depreciation,
        book_value=quantize_money(a.cost - a.accumulated_depreciation),
        depreciated_through=a.depreciated_through,
        status=a.status,
        acquisition_mode=a.acquisition_mode,
        acquisition_journal_entry_id=a.acquisition_journal_entry_id,
        disposal_date=a.disposal_date,
        disposal_proceeds=a.disposal_proceeds,
        disposal_gain_loss=a.disposal_gain_loss,
        disposal_journal_entry_id=a.disposal_journal_entry_id,
        disposal_notes=a.disposal_notes,
        void_reason=a.void_reason,
        created_at=a.created_at,
        entries=entries,
    )


def _runs_out(
    db: Session,
    runs: Sequence[DepreciationRun],
    users: dict[uuid.UUID, str],
    scope: BranchScope | None = None,
) -> list[DepreciationRunOut]:
    """Runs; with a non-'all' scope only the entries of assets in scope (and their sum)."""
    stmt = (
        select(DepreciationEntry)
        .options(selectinload(DepreciationEntry.run), selectinload(DepreciationEntry.asset))
        .where(DepreciationEntry.run_id.in_([r.id for r in runs]))
    )
    if scope is not None and not scope.is_all:
        stmt = stmt.join(FixedAsset, FixedAsset.id == DepreciationEntry.asset_id).where(
            _asset_branch_clause(db, scope)
        )
    entries: dict[uuid.UUID, list[DepreciationEntry]] = {}
    for entry in db.scalars(stmt):
        entries.setdefault(entry.run_id, []).append(entry)
    return [_run_out(r, entries.get(r.id, []), users, scope) for r in runs]


def _run_out(
    r: DepreciationRun,
    entries: list[DepreciationEntry],
    users: dict[uuid.UUID, str],
    scope: BranchScope | None,
) -> DepreciationRunOut:
    partial = scope is not None and not scope.is_all
    return DepreciationRunOut(
        id=r.id,
        run_number=r.run_number,
        period_end=r.period_end,
        total_amount=(
            quantize_money(sum((e.amount for e in entries), Decimal("0")))
            if partial
            else r.total_amount
        ),
        asset_count=len(entries) if partial else r.asset_count,
        status=r.status,
        journal_entry_id=r.journal_entry_id,
        reversal_journal_entry_id=r.reversal_journal_entry_id,
        reversal_reason=r.reversal_reason,
        created_by_username=users.get(r.created_by),
        created_at=r.created_at,
        entries=[_entry_out(e) for e in entries],
    )


def _load_asset(db: Session, asset_id: uuid.UUID, *, for_update: bool = False) -> FixedAsset:
    stmt = select(FixedAsset).where(FixedAsset.id == asset_id)
    if for_update:
        stmt = stmt.with_for_update()
    a = db.scalar(stmt)
    if a is None:
        raise NotFoundError("Fixed asset not found")
    return a


def list_assets(
    db: Session, *, status_filter: str | None = None, scope: BranchScope
) -> list[FixedAssetOut]:
    stmt = (
        select(FixedAsset)
        .options(
            selectinload(FixedAsset.location),
            selectinload(FixedAsset.vendor),
            selectinload(FixedAsset.asset_account),
            selectinload(FixedAsset.accumulated_depreciation_account),
            selectinload(FixedAsset.depreciation_expense_account),
        )
        .where(_asset_branch_clause(db, scope))
        .order_by(FixedAsset.asset_number)
    )
    if status_filter:
        stmt = stmt.where(FixedAsset.status == status_filter)
    codes = branch_codes(db)
    head_office_id = default_branch_id(db)
    return [
        _asset_out(db, a, codes=codes, head_office_id=head_office_id)
        for a in db.scalars(stmt).all()
    ]


def get_asset(
    db: Session, asset_id: uuid.UUID, *, scope: BranchScope | None = None
) -> FixedAssetOut:
    """One asset; with a scope (API reads) an asset of another branch is 404."""
    if scope is not None:
        _assert_asset_in_scope(db, scope, asset_id, for_write=False)
    return _asset_out(db, _load_asset(db, asset_id), with_entries=True)


def get_schedule(
    db: Session, asset_id: uuid.UUID, *, scope: BranchScope
) -> list[ScheduleLineOut]:
    _assert_asset_in_scope(db, scope, asset_id, for_write=False)
    a = _load_asset(db, asset_id)
    lines: list[ScheduleLineOut] = []
    accumulated = Decimal("0")
    if a.opening_accumulated_depreciation > Decimal("0"):
        accumulated = a.opening_accumulated_depreciation
        lines.append(
            ScheduleLineOut(
                period_end=a.opening_depreciated_through or first_period(a),
                amount=a.opening_accumulated_depreciation,
                accumulated=accumulated,
                book_value=quantize_money(a.cost - accumulated),
                status="opening",
            )
        )
    for e in db.scalars(
        select(DepreciationEntry)
        .where(DepreciationEntry.asset_id == a.id, DepreciationEntry.is_reversed.is_(False))
        .order_by(DepreciationEntry.period_end)
    ).all():
        accumulated += e.amount
        lines.append(
            ScheduleLineOut(
                period_end=e.period_end,
                amount=e.amount,
                accumulated=quantize_money(accumulated),
                book_value=quantize_money(a.cost - accumulated),
                status="posted",
            )
        )
    for period, amount in pending_depreciation(a, final_period(a)):
        accumulated += amount
        lines.append(
            ScheduleLineOut(
                period_end=period,
                amount=amount,
                accumulated=quantize_money(accumulated),
                book_value=quantize_money(a.cost - accumulated),
                status="projected",
            )
        )
    return lines


# -------------------------------------------------------------------------- CRUD


def create_asset(
    db: Session,
    payload: FixedAssetCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> FixedAssetOut:
    """Register an asset on the active write branch (its location must be in that branch)."""
    doc_branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(doc_branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="fixed_asset_create", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return FixedAssetOut.model_validate(cached)

    bootstrap_accounting_defaults(db)
    asset_acc = _require(
        _get_account(db, payload.asset_account_id, DEFAULT_ASSET_ACCOUNT),
        subtypes={AccountSubtype.FIXED_ASSET.value},
        label="Asset account",
    )
    accum_acc = _require(
        _get_account(db, payload.accumulated_depreciation_account_id, DEFAULT_ACCUM_ACCOUNT),
        subtypes={AccountSubtype.ACCUMULATED_DEPRECIATION.value},
        label="Accumulated depreciation account",
    )
    exp_acc = _require(
        _get_account(db, payload.depreciation_expense_account_id, DEFAULT_EXPENSE_ACCOUNT),
        types={AccountType.EXPENSE.value},
        label="Depreciation expense account",
    )

    cost = quantize_money(payload.cost)
    salvage = quantize_money(payload.salvage_value)
    opening = quantize_money(payload.opening_accumulated_depreciation)
    if salvage >= cost:
        raise ValidationDomainError("Salvage value must be less than cost")
    if opening > cost - salvage:
        raise ValidationDomainError(
            "Opening accumulated depreciation cannot exceed cost minus salvage value"
        )
    in_service = payload.in_service_date or payload.acquisition_date
    if in_service < payload.acquisition_date:
        raise ValidationDomainError("In-service date cannot be before the acquisition date")
    opening_through = (
        month_end(payload.opening_depreciated_through)
        if payload.opening_depreciated_through
        else None
    )
    if opening > Decimal("0") and opening_through is None:
        raise ValidationDomainError(
            "opening_depreciated_through is required with opening accumulated depreciation"
        )
    if opening_through is not None and opening_through < month_end(in_service):
        raise ValidationDomainError("Opening depreciation cannot end before the in-service month")

    if payload.location_id is not None:
        assert_location_in_scope(db, scope, payload.location_id, for_write=True)
    if payload.vendor_id is not None and db.get(Recipient, payload.vendor_id) is None:
        raise NotFoundError("Vendor not found")

    asset_id = uuid.uuid4()
    number = next_sequence_codes(db, prefix=ASSET_PREFIX, count=1)[0]
    a = FixedAsset(
        branch_id=doc_branch_id,
        id=asset_id,
        asset_number=number,
        name=payload.name.strip(),
        description=payload.description,
        category=(payload.category or "").strip() or None,
        tag_number=(payload.tag_number or "").strip() or None,
        location_id=payload.location_id,
        vendor_id=payload.vendor_id,
        asset_account_id=asset_acc.id,
        accumulated_depreciation_account_id=accum_acc.id,
        depreciation_expense_account_id=exp_acc.id,
        acquisition_date=payload.acquisition_date,
        in_service_date=in_service,
        cost=cost,
        salvage_value=salvage,
        useful_life_months=payload.useful_life_months,
        opening_accumulated_depreciation=opening,
        opening_depreciated_through=opening_through,
        accumulated_depreciation=opening,
        depreciated_through=opening_through,
        status=(
            FixedAssetStatus.FULLY_DEPRECIATED.value
            if opening == cost - salvage
            else FixedAssetStatus.ACTIVE.value
        ),
        acquisition_mode=payload.acquisition_mode.value,
        created_by=actor_id,
    )

    if payload.acquisition_mode == FixedAssetAcquisitionMode.POST_JOURNAL:
        if payload.acquisition_offset_account_id is None:
            raise ValidationDomainError(
                "acquisition_offset_account_id is required (bank / cash, or opening balance "
                "equity for assets owned before go-live)"
            )
        offset = _require_offset(
            _get_account(db, payload.acquisition_offset_account_id, ""),
            "Acquisition offset account",
            allow_opening_equity=True,
        )
        lines = [
            JournalLineInput(
                account_id=asset_acc.id, debit=cost, credit=Decimal("0"),
                description=f"Acquire {number} {a.name}",
            )
        ]
        if opening > Decimal("0"):
            lines.append(
                JournalLineInput(
                    account_id=accum_acc.id, debit=Decimal("0"), credit=opening,
                    description=f"Opening accumulated depreciation {number}",
                )
            )
        lines.append(
            JournalLineInput(
                account_id=offset.id, debit=Decimal("0"), credit=quantize_money(cost - opening),
                recipient_id=payload.vendor_id,
                description=f"Acquire {number} {a.name}",
            )
        )
        je = create_and_post_journal_entry(
            db,
            entry_date=payload.acquisition_date,
            memo=f"Fixed asset acquisition {number} — {a.name}",
            lines=lines,
            source_type=JournalSourceType.FIXED_ASSET,
            source_id=str(asset_id),
            source_reference=number,
            actor_id=actor_id,
            branch_id=doc_branch_id,
            commit=False,
        )
        a.acquisition_offset_account_id = offset.id
        a.acquisition_journal_entry_id = je.id

    db.add(a)
    record_audit(
        db,
        actor_id=actor_id,
        action="fixed_asset.create",
        entity_type="fixed_asset",
        entity_id=str(asset_id),
        details={
            "asset_number": number,
            "cost": str(cost),
            "useful_life_months": payload.useful_life_months,
            "acquisition_mode": payload.acquisition_mode.value,
            "branch_id": str(doc_branch_id),
        },
    )
    db.flush()
    out = get_asset(db, asset_id)
    if idempotency_key:
        store_idempotency_result(
            db,
            scope="fixed_asset_create",
            key=idempotency_key,
            request_hash=req_hash,
            status_code=201,
            response_body=out.model_dump(mode="json"),
            actor_id=actor_id,
        )
    db.commit()
    return out


def update_asset(
    db: Session,
    asset_id: uuid.UUID,
    payload: FixedAssetUpdateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> FixedAssetOut:
    _assert_asset_in_scope(db, scope, asset_id, for_write=True)
    a = _load_asset(db, asset_id, for_update=True)
    changes = payload.model_dump(exclude_unset=True)
    if "location_id" in changes and payload.location_id is not None:
        # The active branch is the asset's branch (checked above).
        assert_location_in_scope(db, scope, payload.location_id, for_write=True)
    for field in ("name", "description", "category", "tag_number", "location_id"):
        if field in changes:
            value = changes[field]
            setattr(a, field, value.strip() if isinstance(value, str) else value)
    record_audit(
        db,
        actor_id=actor_id,
        action="fixed_asset.update",
        entity_type="fixed_asset",
        entity_id=str(a.id),
        details={"changes": sorted(changes)},
    )
    db.commit()
    return get_asset(db, a.id)


def _reverse_journal(
    db: Session, je_id: uuid.UUID, *, entry_date: date, memo: str, source_id: str,
    reference: str, actor_id: uuid.UUID,
) -> JournalEntry:
    orig_lines = db.scalars(
        select(JournalLine)
        .where(JournalLine.journal_entry_id == je_id)
        .order_by(JournalLine.line_no)
    ).all()
    orig_branch_id = db.scalar(select(JournalEntry.branch_id).where(JournalEntry.id == je_id))
    if orig_branch_id is None:
        raise NotFoundError("Journal entry being reversed was not found")
    rev = create_and_post_journal_entry(
        db,
        entry_date=entry_date,
        memo=memo,
        lines=[
            JournalLineInput(
                account_id=ln.account_id,
                debit=ln.credit,
                credit=ln.debit,
                recipient_id=ln.recipient_id,
                branch_id=ln.branch_id,
                description=f"Reversal: {ln.description or ''}".strip(),
            )
            for ln in orig_lines
        ],
        source_type=JournalSourceType.REVERSAL,
        source_id=source_id,
        source_reference=reference,
        reversed_entry_id=je_id,
        actor_id=actor_id,
        branch_id=orig_branch_id,
        commit=False,
    )
    orig = db.get(JournalEntry, je_id)
    if orig is not None:
        orig.status = JournalStatus.REVERSED.value
    return rev


def void_asset(
    db: Session,
    asset_id: uuid.UUID,
    payload: FixedAssetVoidRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> FixedAssetOut:
    """Cancel an asset entered by mistake (no depreciation posted yet)."""
    _assert_asset_in_scope(db, scope, asset_id, for_write=True)
    a = _load_asset(db, asset_id, for_update=True)
    if a.status not in LIVE_STATUSES:
        raise ConflictError(f"Asset with status '{a.status}' cannot be voided")
    if db.scalar(
        select(DepreciationEntry.id)
        .where(DepreciationEntry.asset_id == a.id, DepreciationEntry.is_reversed.is_(False))
        .limit(1)
    ):
        raise ConflictError("Asset has posted depreciation; reverse those runs or dispose of it")
    if a.acquisition_journal_entry_id is not None:
        rev = _reverse_journal(
            db,
            a.acquisition_journal_entry_id,
            entry_date=date.today(),
            memo=f"Void fixed asset {a.asset_number}: {payload.reason.strip()}",
            source_id=str(a.id),
            reference=a.asset_number,
            actor_id=actor_id,
        )
        a.void_journal_entry_id = rev.id
    a.status = FixedAssetStatus.VOIDED.value
    a.void_reason = payload.reason.strip()
    record_audit(
        db,
        actor_id=actor_id,
        action="fixed_asset.void",
        entity_type="fixed_asset",
        entity_id=str(a.id),
        details={"asset_number": a.asset_number, "reason": a.void_reason},
    )
    db.commit()
    return get_asset(db, a.id)


# ------------------------------------------------------------------ depreciation


def preview_depreciation(
    db: Session, through: date, *, scope: BranchScope
) -> DepreciationPreviewOut:
    """Pending depreciation of the assets in scope ('All branches' = what a run posts)."""
    lines: list[DepreciationPreviewLine] = []
    for a in db.scalars(
        select(FixedAsset)
        .where(FixedAsset.status.in_(DEPRECIABLE_STATUSES), _asset_branch_clause(db, scope))
        .order_by(FixedAsset.asset_number)
    ).all():
        for period, amount in pending_depreciation(a, through):
            lines.append(
                DepreciationPreviewLine(
                    asset_id=a.id, asset_number=a.asset_number, asset_name=a.name,
                    period_end=period, amount=amount,
                )
            )
    lines.sort(key=lambda ln: (ln.period_end, ln.asset_number))
    return DepreciationPreviewOut(
        period_end=month_end(through),
        total_amount=quantize_money(sum((ln.amount for ln in lines), Decimal("0"))),
        lines=lines,
    )


def run_depreciation(
    db: Session, through: date, *, actor_id: uuid.UUID, scope: BranchScope
) -> list[DepreciationRunOut]:
    """Post all pending monthly depreciation up to ``through`` (one journal per month).

    Company-wide: needs ``branches:all``; header on the head office, lines on each asset's
    branch (legacy assets without a branch: head office)."""
    _require_company_wide(scope)
    head_office_id = default_branch_id(db)
    assets = list(
        db.scalars(
            select(FixedAsset)
            .where(FixedAsset.status.in_(DEPRECIABLE_STATUSES))
            .order_by(FixedAsset.id)
            .with_for_update()
        ).all()
    )
    by_period: dict[date, list[tuple[FixedAsset, Decimal]]] = defaultdict(list)
    for a in assets:
        for period, amount in pending_depreciation(a, through):
            by_period[period].append((a, amount))
    if not by_period:
        raise ValidationDomainError(
            f"Nothing to depreciate through {month_end(through).isoformat()}"
        )

    run_ids: list[uuid.UUID] = []
    for period in sorted(by_period):
        items = sorted(by_period[period], key=lambda x: x[0].asset_number)
        run_id = uuid.uuid4()
        run_number = next_sequence_codes(db, prefix=RUN_PREFIX, count=1)[0]
        je_lines: list[JournalLineInput] = []
        total = Decimal("0")
        for a, amount in items:
            je_lines.append(
                JournalLineInput(
                    account_id=a.depreciation_expense_account_id, debit=amount,
                    credit=Decimal("0"), location_id=a.location_id,
                    branch_id=a.branch_id or head_office_id,
                    description=f"Depreciation {a.asset_number} {a.name}",
                )
            )
            je_lines.append(
                JournalLineInput(
                    account_id=a.accumulated_depreciation_account_id, debit=Decimal("0"),
                    credit=amount, location_id=a.location_id,
                    branch_id=a.branch_id or head_office_id,
                    description=f"Depreciation {a.asset_number} {a.name}",
                )
            )
            total += amount
        je = create_and_post_journal_entry(
            db,
            entry_date=period,
            memo=f"Depreciation {run_number} for {period.strftime('%B %Y')}",
            lines=je_lines,
            source_type=JournalSourceType.DEPRECIATION,
            source_id=str(run_id),
            source_reference=run_number,
            actor_id=actor_id,
            # Company-wide system run: header on the head office, lines per asset branch.
            branch_id=head_office_id,
            commit=False,
        )
        run = DepreciationRun(
            id=run_id,
            run_number=run_number,
            period_end=period,
            total_amount=quantize_money(total),
            asset_count=len(items),
            status=DepreciationRunStatus.POSTED.value,
            journal_entry_id=je.id,
            created_by=actor_id,
        )
        db.add(run)
        for a, amount in items:
            db.add(
                DepreciationEntry(run_id=run_id, asset_id=a.id, period_end=period, amount=amount)
            )
            a.accumulated_depreciation = quantize_money(a.accumulated_depreciation + amount)
            a.depreciated_through = period
            if _remaining(a) <= Decimal("0"):
                a.status = FixedAssetStatus.FULLY_DEPRECIATED.value
        db.flush()
        record_audit(
            db,
            actor_id=actor_id,
            action="depreciation.run",
            entity_type="depreciation_run",
            entity_id=str(run_id),
            details={
                "run_number": run_number,
                "period_end": period.isoformat(),
                "total": str(run.total_amount),
                "assets": len(items),
            },
        )
        run_ids.append(run_id)
    db.commit()
    users = _usernames(db)
    runs = db.scalars(
        select(DepreciationRun)
        .where(DepreciationRun.id.in_(run_ids))
        .order_by(DepreciationRun.period_end)
    ).all()
    return _runs_out(db, runs, users)


def list_runs(db: Session, *, limit: int = 100, scope: BranchScope) -> list[DepreciationRunOut]:
    """Runs with at least one entry of an asset in scope ('All branches': every run)."""
    users = _usernames(db)
    stmt = select(DepreciationRun).order_by(
        DepreciationRun.period_end.desc(), DepreciationRun.created_at.desc()
    )
    if not scope.is_all:
        visible_runs = (
            select(DepreciationEntry.run_id)
            .join(FixedAsset, FixedAsset.id == DepreciationEntry.asset_id)
            .where(_asset_branch_clause(db, scope))
        )
        stmt = stmt.where(DepreciationRun.id.in_(visible_runs))
    return _runs_out(db, db.scalars(stmt.limit(limit)).all(), users, scope)


def reverse_run(
    db: Session,
    run_id: uuid.UUID,
    payload: DepreciationRunReverseRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> DepreciationRunOut:
    _require_company_wide(scope)
    run = db.scalar(select(DepreciationRun).where(DepreciationRun.id == run_id).with_for_update())
    if run is None:
        raise NotFoundError("Depreciation run not found")
    if run.status != DepreciationRunStatus.POSTED.value:
        raise ConflictError("Depreciation run is already reversed")
    entries = list(
        db.scalars(select(DepreciationEntry).where(DepreciationEntry.run_id == run.id)).all()
    )
    assets = {
        a.id: a
        for a in db.scalars(
            select(FixedAsset)
            .where(FixedAsset.id.in_([e.asset_id for e in entries]))
            .order_by(FixedAsset.id)
            .with_for_update()
        ).all()
    }
    for e in entries:
        a = assets[e.asset_id]
        if a.status not in LIVE_STATUSES:
            raise ConflictError(f"Asset {a.asset_number} is {a.status}; its depreciation is final")
        later = db.scalar(
            select(DepreciationEntry.id).where(
                DepreciationEntry.asset_id == a.id,
                DepreciationEntry.is_reversed.is_(False),
                DepreciationEntry.period_end > e.period_end,
            ).limit(1)
        )
        if later is not None:
            raise ConflictError(
                f"Asset {a.asset_number} has later depreciation; reverse the latest month first"
            )

    rev = _reverse_journal(
        db,
        run.journal_entry_id,
        entry_date=run.period_end,
        memo=f"Reverse depreciation {run.run_number}: {payload.reason.strip()}",
        source_id=str(run.id),
        reference=run.run_number,
        actor_id=actor_id,
    )
    for e in entries:
        e.is_reversed = True
        a = assets[e.asset_id]
        a.accumulated_depreciation = quantize_money(a.accumulated_depreciation - e.amount)
        db.flush()
        prev = db.scalar(
            select(DepreciationEntry.period_end)
            .where(
                DepreciationEntry.asset_id == a.id,
                DepreciationEntry.is_reversed.is_(False),
            )
            .order_by(DepreciationEntry.period_end.desc())
            .limit(1)
        )
        a.depreciated_through = prev or a.opening_depreciated_through
        a.status = FixedAssetStatus.ACTIVE.value
    run.status = DepreciationRunStatus.REVERSED.value
    run.reversal_journal_entry_id = rev.id
    run.reversed_by = actor_id
    run.reversed_at = datetime.now(UTC)
    run.reversal_reason = payload.reason.strip()
    record_audit(
        db,
        actor_id=actor_id,
        action="depreciation.reverse",
        entity_type="depreciation_run",
        entity_id=str(run.id),
        details={"run_number": run.run_number, "reason": run.reversal_reason},
    )
    db.commit()
    return _runs_out(db, [run], _usernames(db))[0]


# ---------------------------------------------------------------------- disposal


def dispose_asset(
    db: Session,
    asset_id: uuid.UUID,
    payload: FixedAssetDisposeRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> FixedAssetOut:
    _assert_asset_in_scope(db, scope, asset_id, for_write=True)
    a = _load_asset(db, asset_id, for_update=True)
    if a.status not in LIVE_STATUSES:
        raise ConflictError(f"Asset with status '{a.status}' cannot be disposed")
    if payload.disposal_date < a.acquisition_date:
        raise ValidationDomainError("Disposal date cannot be before the acquisition date")
    disposal_month = month_end(payload.disposal_date)
    prev_month_end = month_end(disposal_month.replace(day=1) - timedelta(days=1))
    behind = pending_depreciation(a, prev_month_end) if prev_month_end >= first_period(a) else []
    if behind:
        raise ConflictError(
            f"Run depreciation through {prev_month_end.isoformat()} before disposing "
            f"({len(behind)} month(s) pending)"
        )
    if a.depreciated_through is not None and a.depreciated_through > disposal_month:
        raise ConflictError(
            "Depreciation is posted after the disposal month; reverse those runs first"
        )

    proceeds = quantize_money(payload.proceeds)
    proceeds_acc: Account | None = None
    if proceeds > Decimal("0"):
        if payload.proceeds_account_id is None:
            raise ValidationDomainError("proceeds_account_id is required when there are proceeds")
        proceeds_acc = _require_offset(
            _get_account(db, payload.proceeds_account_id, ""), "Proceeds account"
        )
    gl_acc = _require_offset(
        _get_account(db, payload.gain_loss_account_id, DEFAULT_GAIN_LOSS_ACCOUNT),
        "Gain / loss account",
    )

    accum = quantize_money(a.accumulated_depreciation)
    gain = quantize_money(proceeds + accum - a.cost)
    lines: list[JournalLineInput] = []
    desc = f"Dispose {a.asset_number} {a.name}"
    if accum > Decimal("0"):
        lines.append(JournalLineInput(
            account_id=a.accumulated_depreciation_account_id, debit=accum, credit=Decimal("0"),
            description=desc,
        ))
    if proceeds_acc is not None:
        lines.append(JournalLineInput(
            account_id=proceeds_acc.id, debit=proceeds, credit=Decimal("0"), description=desc,
        ))
    if gain < Decimal("0"):
        lines.append(JournalLineInput(
            account_id=gl_acc.id, debit=-gain, credit=Decimal("0"),
            description=f"Loss on disposal {a.asset_number}",
        ))
    lines.append(JournalLineInput(
        account_id=a.asset_account_id, debit=Decimal("0"), credit=a.cost, description=desc,
    ))
    if gain > Decimal("0"):
        lines.append(JournalLineInput(
            account_id=gl_acc.id, debit=Decimal("0"), credit=gain,
            description=f"Gain on disposal {a.asset_number}",
        ))
    je = create_and_post_journal_entry(
        db,
        entry_date=payload.disposal_date,
        memo=f"Fixed asset disposal {a.asset_number} — {a.name}",
        lines=lines,
        source_type=JournalSourceType.FIXED_ASSET,
        source_id=str(a.id),
        source_reference=a.asset_number,
        actor_id=actor_id,
        branch_id=_effective_branch_id(db, a),
        commit=False,
    )
    a.status = FixedAssetStatus.DISPOSED.value
    a.disposal_date = payload.disposal_date
    a.disposal_proceeds = proceeds
    a.disposal_proceeds_account_id = proceeds_acc.id if proceeds_acc else None
    a.disposal_gain_loss_account_id = gl_acc.id
    a.disposal_gain_loss = gain
    a.disposal_journal_entry_id = je.id
    a.disposal_notes = payload.notes
    a.disposed_by = actor_id
    record_audit(
        db,
        actor_id=actor_id,
        action="fixed_asset.dispose",
        entity_type="fixed_asset",
        entity_id=str(a.id),
        details={
            "asset_number": a.asset_number,
            "proceeds": str(proceeds),
            "gain_loss": str(gain),
            "disposal_date": payload.disposal_date.isoformat(),
        },
    )
    db.commit()
    return get_asset(db, a.id)


def undo_disposal(
    db: Session,
    asset_id: uuid.UUID,
    payload: FixedAssetVoidRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> FixedAssetOut:
    _assert_asset_in_scope(db, scope, asset_id, for_write=True)
    a = _load_asset(db, asset_id, for_update=True)
    if a.status != FixedAssetStatus.DISPOSED.value or a.disposal_journal_entry_id is None:
        raise ConflictError("Asset is not disposed")
    assert a.disposal_date is not None
    _reverse_journal(
        db,
        a.disposal_journal_entry_id,
        entry_date=a.disposal_date,
        memo=f"Undo disposal of {a.asset_number}: {payload.reason.strip()}",
        source_id=str(a.id),
        reference=a.asset_number,
        actor_id=actor_id,
    )
    a.status = (
        FixedAssetStatus.FULLY_DEPRECIATED.value
        if _remaining(a) <= Decimal("0")
        else FixedAssetStatus.ACTIVE.value
    )
    a.disposal_date = None
    a.disposal_proceeds = None
    a.disposal_proceeds_account_id = None
    a.disposal_gain_loss_account_id = None
    a.disposal_gain_loss = None
    a.disposal_journal_entry_id = None
    a.disposal_notes = None
    a.disposed_by = None
    record_audit(
        db,
        actor_id=actor_id,
        action="fixed_asset.undo_disposal",
        entity_type="fixed_asset",
        entity_id=str(a.id),
        details={"asset_number": a.asset_number, "reason": payload.reason.strip()},
    )
    db.commit()
    return get_asset(db, a.id)
