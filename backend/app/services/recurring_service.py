"""ERP Phase 5b: recurring transaction templates (QuickBooks "Recurring transactions").

Per PM decision, recurring templates never post: each due occurrence creates a DRAFT
journal entry, vendor bill or sales invoice through that module's own create service,
which a user with the posting permission then reviews and posts (approves).

Generation is idempotent per (template, scheduled date): the draft is created with the
Idempotency-Key ``recurring:<template>:<date>`` and recorded in ``recurring_runs``
(unique), so re-running the scheduler, retries and concurrent runs cannot duplicate drafts.
Run due templates from the UI ("Generate due drafts") or on a schedule via
``python -m app.cli run-recurring``.
"""

import calendar
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import RecurringFrequency, RecurringTemplateStatus, RecurringTemplateType
from app.domain.permissions import PermissionHolder, has_permission
from app.models.accounting import JournalEntry
from app.models.auth import User
from app.models.payables import VendorBill
from app.models.recurring import RecurringRun, RecurringTemplate
from app.models.sales import SalesInvoice
from app.schemas.accounting import JournalEntryCreateRequest
from app.schemas.payables import VendorBillCreateRequest
from app.schemas.recurring import (
    RecurringRunDueResult,
    RecurringRunError,
    RecurringRunOut,
    RecurringTemplateCreateRequest,
    RecurringTemplateOut,
    RecurringTemplateUpdateRequest,
)
from app.schemas.sales import SalesInvoiceCreateRequest
from app.services.audit_service import record_audit
from app.services.branch_guard import assert_record_in_scope, branch_codes
from app.services.branch_service import resolve_user_branch_access
from app.services.unit_service import hold_items

# Permission needed to create each kind of draft (checked when saving a template and
# when an interactive user triggers generation).
DOC_WRITE_PERMISSION: dict[str, str] = {
    RecurringTemplateType.JOURNAL_ENTRY.value: "accounting:write",
    RecurringTemplateType.VENDOR_BILL.value: "payables:write",
    RecurringTemplateType.SALES_INVOICE.value: "sales:write",
}
# Keys the scheduler controls; stripped from stored payloads.
SCHEDULER_KEYS = {
    "entry_date",
    "bill_date",
    "invoice_date",
    "due_date",
    "post_immediately",
    "is_opening",
    "allow_discrepancy_override",
    "discrepancy_override_reason",
    "allow_credit_limit_override",
    "credit_limit_override_reason",
    "allow_min_price_override",
    "min_price_override_reason",
}
MAX_CATCH_UP_PER_RUN = 36
MAX_OCCURRENCE_SCAN = 50000


# ------------------------------------------------------------------ schedule maths


def _add_months(anchor: date, months: int) -> date:
    y, m = divmod(anchor.month - 1 + months, 12)
    year, month = anchor.year + y, m + 1
    return date(year, month, min(anchor.day, calendar.monthrange(year, month)[1]))


def occurrence_date(start: date, frequency: str, interval: int, k: int) -> date:
    """k-th occurrence (0-based) anchored on ``start`` (month-end safe, no drift)."""
    step = k * interval
    if frequency == RecurringFrequency.DAILY.value:
        return start + timedelta(days=step)
    if frequency == RecurringFrequency.WEEKLY.value:
        return start + timedelta(weeks=step)
    if frequency == RecurringFrequency.MONTHLY.value:
        return _add_months(start, step)
    if frequency == RecurringFrequency.QUARTERLY.value:
        return _add_months(start, 3 * step)
    if frequency == RecurringFrequency.YEARLY.value:
        return _add_months(start, 12 * step)
    raise ValidationDomainError(f"Unsupported frequency '{frequency}'")


def _next_occurrence(t: RecurringTemplate, after: date | None) -> date | None:
    if t.max_occurrences is not None and t.occurrences_generated >= t.max_occurrences:
        return None
    for k in range(MAX_OCCURRENCE_SCAN):
        d = occurrence_date(t.start_date, t.frequency, t.interval_count, k)
        if t.end_date is not None and d > t.end_date:
            return None
        if after is None or d > after:
            return d
    return None


def _last_scheduled(db: Session, template_id: uuid.UUID) -> date | None:
    return db.scalar(
        select(RecurringRun.scheduled_date)
        .where(RecurringRun.template_id == template_id)
        .order_by(RecurringRun.scheduled_date.desc())
        .limit(1)
    )


def _reschedule(db: Session, t: RecurringTemplate) -> None:
    nxt = _next_occurrence(t, _last_scheduled(db, t.id))
    t.next_run_date = nxt
    if nxt is None:
        t.status = RecurringTemplateStatus.ENDED.value
    elif t.status == RecurringTemplateStatus.ENDED.value:
        t.status = RecurringTemplateStatus.ACTIVE.value


# ------------------------------------------------------------- payload handling


def _build_request(
    template_type: str, payload: dict[str, Any], scheduled: date, due_in_days: int | None
) -> BaseModel:
    body = {k: v for k, v in payload.items() if k not in SCHEDULER_KEYS}
    due = (scheduled + timedelta(days=due_in_days)).isoformat() if due_in_days is not None else None
    try:
        if template_type == RecurringTemplateType.JOURNAL_ENTRY.value:
            return JournalEntryCreateRequest.model_validate(
                {**body, "entry_date": scheduled.isoformat(), "post_immediately": False}
            )
        if template_type == RecurringTemplateType.VENDOR_BILL.value:
            req = VendorBillCreateRequest.model_validate(
                {
                    **body,
                    "bill_date": scheduled.isoformat(),
                    "due_date": due,
                    "post_immediately": False,
                }
            )
            if req.purchase_order_id is not None or any(
                ln.po_receipt_line_id or ln.po_item_id for ln in req.lines
            ):
                raise ValidationDomainError(
                    "Recurring bills cannot reference purchase orders or receipts; "
                    "use GL account or item lines"
                )
            return req
        if template_type == RecurringTemplateType.SALES_INVOICE.value:
            return SalesInvoiceCreateRequest.model_validate(
                {
                    **body,
                    "invoice_date": scheduled.isoformat(),
                    "due_date": due,
                    "post_immediately": False,
                }
            )
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(p) for p in first.get("loc", ()))
        raise ValidationDomainError(f"Invalid template payload: {loc} {first.get('msg')}") from exc
    raise ValidationDomainError(f"Unsupported template type '{template_type}'")


def _normalise_payload(
    db: Session, template_type: str, payload: dict[str, Any], start: date
) -> dict[str, Any]:
    req = _build_request(template_type, payload, start, None)
    dumped = req.model_dump(mode="json", exclude_none=True)
    # The payload is JSON without foreign keys: this lock makes a base unit change wait for it.
    hold_items(
        db, (uuid.UUID(ln["item_id"]) for ln in dumped.get("lines", []) if ln.get("item_id"))
    )
    for line in dumped.get("lines", []):
        if "entry" in line:
            # Each run uses the unit's factor of that day (the draft is reviewed before posting).
            line["entry"].pop("unit_factor", None)
    return {k: v for k, v in dumped.items() if k not in SCHEDULER_KEYS}


def _require_doc_permission(role: PermissionHolder | None, template_type: str) -> None:
    perm = DOC_WRITE_PERMISSION[template_type]
    if role is not None and not has_permission(role, perm):
        raise ForbiddenError(f"Creating {template_type.replace('_', ' ')} drafts requires {perm}")


# ------------------------------------------------------------------------ output


def _document_statuses(db: Session, runs: list[RecurringRun]) -> dict[uuid.UUID, str]:
    by_type: dict[str, list[uuid.UUID]] = {}
    for r in runs:
        by_type.setdefault(r.document_type, []).append(r.document_id)
    out: dict[uuid.UUID, str] = {}
    je_ids = by_type.get(RecurringTemplateType.JOURNAL_ENTRY.value, [])
    if je_ids:
        for doc_id, status in db.execute(
            select(JournalEntry.id, JournalEntry.status).where(JournalEntry.id.in_(je_ids))
        ).tuples():
            out[doc_id] = status
    bill_ids = by_type.get(RecurringTemplateType.VENDOR_BILL.value, [])
    if bill_ids:
        for doc_id, status in db.execute(
            select(VendorBill.id, VendorBill.status).where(VendorBill.id.in_(bill_ids))
        ).tuples():
            out[doc_id] = status
    inv_ids = by_type.get(RecurringTemplateType.SALES_INVOICE.value, [])
    if inv_ids:
        for doc_id, status in db.execute(
            select(SalesInvoice.id, SalesInvoice.status).where(SalesInvoice.id.in_(inv_ids))
        ).tuples():
            out[doc_id] = status
    return out


def _run_out(
    r: RecurringRun, names: dict[uuid.UUID, str], users: dict[uuid.UUID, str],
    statuses: dict[uuid.UUID, str],
    branches: dict[uuid.UUID, uuid.UUID] | None = None,
    codes: dict[uuid.UUID, str] | None = None,
) -> RecurringRunOut:
    branch_id = (branches or {}).get(r.template_id)
    return RecurringRunOut(
        id=r.id,
        branch_id=branch_id,
        branch_code=(codes or {}).get(branch_id, "") if branch_id else "",
        template_id=r.template_id,
        template_name=names.get(r.template_id, ""),
        scheduled_date=r.scheduled_date,
        document_type=r.document_type,
        document_id=r.document_id,
        document_number=r.document_number,
        document_status=statuses.get(r.document_id),
        created_by_username=users.get(r.created_by),
        created_at=r.created_at,
    )


def _users(db: Session) -> dict[uuid.UUID, str]:
    return {u.id: u.username for u in db.scalars(select(User)).all()}


def _template_out(db: Session, t: RecurringTemplate) -> RecurringTemplateOut:
    return _templates_out(db, [t], with_runs=True)[0]


def _templates_out(
    db: Session, templates: Sequence[RecurringTemplate], *, with_runs: bool = False
) -> list[RecurringTemplateOut]:
    users = _users(db)
    codes = branch_codes(db)
    return [_one_template_out(db, t, users, codes, with_runs=with_runs) for t in templates]


def _one_template_out(
    db: Session,
    t: RecurringTemplate,
    users: dict[uuid.UUID, str],
    codes: dict[uuid.UUID, str],
    *,
    with_runs: bool,
) -> RecurringTemplateOut:
    runs_out: list[RecurringRunOut] = []
    if with_runs:
        runs = list(
            db.scalars(
                select(RecurringRun)
                .where(RecurringRun.template_id == t.id)
                .order_by(RecurringRun.scheduled_date.desc())
                .limit(50)
            ).all()
        )
        statuses = _document_statuses(db, runs)
        runs_out = [
            _run_out(
                r, {t.id: t.name}, users, statuses, {t.id: t.branch_id}, codes
            )
            for r in runs
        ]
    return RecurringTemplateOut(
        id=t.id,
        branch_id=t.branch_id,
        branch_code=codes.get(t.branch_id, ""),
        name=t.name,
        template_type=t.template_type,
        frequency=t.frequency,
        interval_count=t.interval_count,
        start_date=t.start_date,
        end_date=t.end_date,
        max_occurrences=t.max_occurrences,
        due_in_days=t.due_in_days,
        next_run_date=t.next_run_date,
        occurrences_generated=t.occurrences_generated,
        status=t.status,
        payload=t.payload,
        notes=t.notes,
        last_run_at=t.last_run_at,
        last_error=t.last_error,
        created_by_username=users.get(t.created_by),
        created_at=t.created_at,
        runs=runs_out,
    )


# ------------------------------------------------------------------------- CRUD


def _assert_template_in_scope(
    db: Session, scope: BranchScope, template_id: uuid.UUID, *, for_write: bool
) -> None:
    branch_id = db.scalar(
        select(RecurringTemplate.branch_id).where(RecurringTemplate.id == template_id)
    )
    assert_record_in_scope(
        scope, branch_id, for_write=for_write, message="Recurring template not found"
    )


def list_templates(db: Session, *, scope: BranchScope) -> list[RecurringTemplateOut]:
    stmt = scope.filter(
        select(RecurringTemplate).order_by(RecurringTemplate.name), RecurringTemplate.branch_id
    )
    return _templates_out(db, db.scalars(stmt).all())


def get_template(
    db: Session, template_id: uuid.UUID, *, scope: BranchScope | None = None
) -> RecurringTemplateOut:
    """One template; with a scope (API reads) a template of another branch is 404."""
    if scope is not None:
        _assert_template_in_scope(db, scope, template_id, for_write=False)
    t = db.get(RecurringTemplate, template_id)
    if t is None:
        raise NotFoundError("Recurring template not found")
    return _template_out(db, t)


def list_runs(db: Session, *, limit: int = 100, scope: BranchScope) -> list[RecurringRunOut]:
    """Runs of the scope's templates (a run lives in its template's branch)."""
    stmt = scope.filter(
        select(RecurringRun)
        .join(RecurringTemplate, RecurringTemplate.id == RecurringRun.template_id)
        .order_by(RecurringRun.created_at.desc()),
        RecurringTemplate.branch_id,
    )
    runs = list(db.scalars(stmt.limit(limit)).all())
    templates = list(db.scalars(select(RecurringTemplate)).all())
    names = {t.id: t.name for t in templates}
    branches = {t.id: t.branch_id for t in templates}
    return [
        _run_out(r, names, _users(db), _document_statuses(db, runs), branches, branch_codes(db))
        for r in runs
    ]


def create_template(
    db: Session,
    payload: RecurringTemplateCreateRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
    scope: BranchScope,
) -> RecurringTemplateOut:
    """Template on the active write branch; its runs generate drafts in that branch."""
    branch_id = scope.require_write_branch()
    ttype = payload.template_type.value
    _require_doc_permission(actor_role, ttype)
    if payload.end_date is not None and payload.end_date < payload.start_date:
        raise ValidationDomainError("End date cannot be before start date")
    name = payload.name.strip()
    if db.scalar(select(RecurringTemplate.id).where(RecurringTemplate.name == name)):
        raise ConflictError(f"A recurring template named '{name}' already exists")
    t = RecurringTemplate(
        branch_id=branch_id,
        name=name,
        template_type=ttype,
        frequency=payload.frequency.value,
        interval_count=payload.interval_count,
        start_date=payload.start_date,
        end_date=payload.end_date,
        max_occurrences=payload.max_occurrences,
        due_in_days=payload.due_in_days,
        occurrences_generated=0,
        status=RecurringTemplateStatus.ACTIVE.value,
        payload=_normalise_payload(db, ttype, payload.payload, payload.start_date),
        notes=payload.notes,
        created_by=actor_id,
    )
    db.add(t)
    db.flush()
    _reschedule(db, t)
    record_audit(
        db,
        actor_id=actor_id,
        action="recurring_template.create",
        entity_type="recurring_template",
        entity_id=str(t.id),
        details={
            "name": name,
            "type": ttype,
            "frequency": t.frequency,
            "branch_id": str(branch_id),
        },
    )
    db.commit()
    return _template_out(db, t)


def update_template(
    db: Session,
    template_id: uuid.UUID,
    payload: RecurringTemplateUpdateRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
    scope: BranchScope,
) -> RecurringTemplateOut:
    _assert_template_in_scope(db, scope, template_id, for_write=True)
    t = db.scalar(
        select(RecurringTemplate).where(RecurringTemplate.id == template_id).with_for_update()
    )
    if t is None:
        raise NotFoundError("Recurring template not found")
    _require_doc_permission(actor_role, t.template_type)
    changes = payload.model_dump(exclude_unset=True, mode="json")
    if payload.name is not None and payload.name.strip() != t.name:
        name = payload.name.strip()
        if db.scalar(select(RecurringTemplate.id).where(RecurringTemplate.name == name)):
            raise ConflictError(f"A recurring template named '{name}' already exists")
        t.name = name
    if payload.frequency is not None:
        t.frequency = payload.frequency.value
    if payload.interval_count is not None:
        t.interval_count = payload.interval_count
    if "end_date" in changes:
        if payload.end_date is not None and payload.end_date < t.start_date:
            raise ValidationDomainError("End date cannot be before start date")
        t.end_date = payload.end_date
    if "max_occurrences" in changes:
        t.max_occurrences = payload.max_occurrences
    if "due_in_days" in changes:
        t.due_in_days = payload.due_in_days
    if "notes" in changes:
        t.notes = payload.notes
    if payload.payload is not None:
        t.payload = _normalise_payload(db, t.template_type, payload.payload, t.start_date)
    schedule_changed = any(
        k in changes for k in ("frequency", "interval_count", "end_date", "max_occurrences")
    )
    if payload.status == RecurringTemplateStatus.ENDED:
        t.status = RecurringTemplateStatus.ENDED.value
        t.next_run_date = None
    elif payload.status is not None or schedule_changed:
        if payload.status is not None:
            t.status = payload.status.value
        paused = t.status == RecurringTemplateStatus.PAUSED.value
        _reschedule(db, t)  # re-opens an ENDED template if the new schedule has dates left
        if paused and t.status != RecurringTemplateStatus.ENDED.value:
            t.status = RecurringTemplateStatus.PAUSED.value
    t.last_error = None
    record_audit(
        db,
        actor_id=actor_id,
        action="recurring_template.update",
        entity_type="recurring_template",
        entity_id=str(t.id),
        details={"changes": sorted(changes)},
    )
    db.commit()
    return _template_out(db, t)


def delete_template(
    db: Session, template_id: uuid.UUID, *, actor_id: uuid.UUID, scope: BranchScope
) -> None:
    _assert_template_in_scope(db, scope, template_id, for_write=True)
    t = db.scalar(
        select(RecurringTemplate).where(RecurringTemplate.id == template_id).with_for_update()
    )
    if t is None:
        raise NotFoundError("Recurring template not found")
    if db.scalar(select(RecurringRun.id).where(RecurringRun.template_id == t.id).limit(1)):
        raise ConflictError("Template has generated drafts; end it instead of deleting")
    record_audit(
        db,
        actor_id=actor_id,
        action="recurring_template.delete",
        entity_type="recurring_template",
        entity_id=str(t.id),
        details={"name": t.name},
    )
    db.delete(t)
    db.commit()


# ------------------------------------------------------------------- generation


def _create_draft(
    db: Session,
    t: RecurringTemplate,
    scheduled: date,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
) -> tuple[uuid.UUID, str]:
    from app.services.accounting_service import create_manual_journal_entry
    from app.services.payables_service import create_vendor_bill
    from app.services.sales_service import create_sales_invoice

    req = _build_request(t.template_type, t.payload, scheduled, t.due_in_days)
    key = f"recurring:{t.id}:{scheduled.isoformat()}"
    if isinstance(req, JournalEntryCreateRequest):
        je = create_manual_journal_entry(
            db,
            req,
            actor_id=actor_id,
            scope=BranchScope.single(t.branch_id),
            idempotency_key=key,
        )
        return je.id, je.entry_number
    if isinstance(req, VendorBillCreateRequest):
        bill = create_vendor_bill(
            db,
            req,
            actor_id=actor_id,
            actor_role=actor_role,
            scope=BranchScope.single(t.branch_id),
            idempotency_key=key,
        )
        return bill.id, bill.bill_number
    assert isinstance(req, SalesInvoiceCreateRequest)
    inv = create_sales_invoice(
        db,
        req,
        actor_id=actor_id,
        actor_role=actor_role,
        scope=BranchScope.single(t.branch_id),
        idempotency_key=key,
        flag_low_prices=True,
    )
    return inv.id, inv.invoice_number


def _lock_template(db: Session, template_id: uuid.UUID) -> RecurringTemplate | None:
    return db.scalar(
        select(RecurringTemplate)
        .where(RecurringTemplate.id == template_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def run_due_templates(
    db: Session,
    *,
    as_of: date | None = None,
    template_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None,
    actor_role: PermissionHolder | None,
    scope: BranchScope | None = None,
) -> RecurringRunDueResult:
    """Create drafts for every active template occurrence scheduled on or before ``as_of``.

    ``actor_id=None`` (CLI / scheduled job) creates drafts as each template's creator and
    processes every branch (``scope=None``); the API passes the request scope so a user only
    runs the templates of the branches in scope. Drafts always land in the template's branch.
    """
    as_of = as_of or date.today()
    if scope is not None and template_id is not None:
        _assert_template_in_scope(db, scope, template_id, for_write=False)
    stmt = select(RecurringTemplate.id).where(
        RecurringTemplate.status == RecurringTemplateStatus.ACTIVE.value,
        RecurringTemplate.next_run_date.is_not(None),
        RecurringTemplate.next_run_date <= as_of,
    )
    if scope is not None:
        stmt = scope.filter(stmt, RecurringTemplate.branch_id)
    if template_id is not None:
        stmt = stmt.where(RecurringTemplate.id == template_id)
    ids = list(db.scalars(stmt.order_by(RecurringTemplate.next_run_date)).all())
    db.commit()

    created_run_ids: list[uuid.UUID] = []
    errors: list[RecurringRunError] = []
    for tid in ids:
        for _ in range(MAX_CATCH_UP_PER_RUN):
            t = _lock_template(db, tid)
            if (
                t is None
                or t.status != RecurringTemplateStatus.ACTIVE.value
                or t.next_run_date is None
                or t.next_run_date > as_of
            ):
                db.rollback()
                break
            scheduled = t.next_run_date
            name = t.name
            run_actor = actor_id or t.created_by
            run_role = actor_role
            try:
                if actor_id is None:
                    # Scheduled (CLI) run: act as the template owner, but only while that
                    # user is still active and still allowed to create this document type.
                    owner = db.get(User, t.created_by)
                    if owner is None or not owner.is_active:
                        raise ForbiddenError(
                            "Template owner is inactive; recreate the template under an active user"
                        )
                    run_role = owner.role
                    access = resolve_user_branch_access(db, owner)
                    if not access.can_view_all and t.branch_id not in access.allowed_ids:
                        raise ForbiddenError(
                            "Template owner no longer has access to the template's branch"
                        )
                _require_doc_permission(run_role, t.template_type)
                existing = db.scalar(
                    select(RecurringRun).where(
                        RecurringRun.template_id == tid,
                        RecurringRun.scheduled_date == scheduled,
                    )
                )
                if existing is None:
                    doc_id, doc_number = _create_draft(
                        db, t, scheduled, actor_id=run_actor, actor_role=run_role
                    )  # commits the draft (releases the template lock)
                    t = _lock_template(db, tid)
                    if t is None:
                        raise ConflictError(
                            f"The template was deleted while draft {doc_number} was being "
                            "created; the draft was kept"
                        )
                    run = RecurringRun(
                        template_id=tid,
                        scheduled_date=scheduled,
                        document_type=t.template_type,
                        document_id=doc_id,
                        document_number=doc_number,
                        created_by=run_actor,
                    )
                    db.add(run)
                    t.occurrences_generated += 1
                    db.flush()
                    created_run_ids.append(run.id)
                t.last_run_at = datetime.now(UTC)
                t.last_error = None
                _reschedule(db, t)
                record_audit(
                    db,
                    actor_id=run_actor,
                    action="recurring_template.generate",
                    entity_type="recurring_template",
                    entity_id=str(tid),
                    details={"scheduled_date": scheduled.isoformat()},
                )
                db.commit()
            except IntegrityError:
                # A concurrent run recorded this occurrence first; the idempotent draft
                # creation returned the same document, so nothing is duplicated.
                db.rollback()
                continue
            except AppError as exc:
                db.rollback()
                message = str(exc)
                errors.append(
                    RecurringRunError(
                        template_id=tid, template_name=name, scheduled_date=scheduled,
                        error=message,
                    )
                )
                t_err = _lock_template(db, tid)
                if t_err is not None:
                    t_err.last_error = f"{scheduled.isoformat()}: {message}"[:2000]
                    db.commit()
                break

    runs = list(db.scalars(select(RecurringRun).where(RecurringRun.id.in_(created_run_ids))))
    templates = list(db.scalars(select(RecurringTemplate)).all())
    names = {t.id: t.name for t in templates}
    branches = {t.id: t.branch_id for t in templates}
    codes = branch_codes(db)
    statuses = _document_statuses(db, runs)
    users = _users(db)
    return RecurringRunDueResult(
        as_of=as_of,
        generated=[
            _run_out(r, names, users, statuses, branches, codes)
            for r in sorted(runs, key=lambda r: (r.scheduled_date, r.created_at))
        ],
        errors=errors,
    )
