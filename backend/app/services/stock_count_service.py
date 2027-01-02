"""Stock take: start, enter, submit, decide.

Rules that hold everywhere here:

- The system quantity never reaches a counter. Messages name items and batches, not quantities,
  and only ``Open...`` schemas of a count that is not blind have a field for it; users who may
  not see stock elsewhere do not get those either.
- An item nobody counted stays as it is. Only an entered 0 makes it zero.
- Lock order: idempotency, the count (shared for entries, alone for everything else), its lines,
  the items' base unit, balances in item order, item rows. Entries read the clock only after the
  balances are locked, so every sale is completely before or completely after a count.
"""

import uuid
from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, and_, func, literal, or_, select, update
from sqlalchemy import insert as sa_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.batches import PLACEHOLDER_NO, ZERO, batch_key, plain
from app.domain.branch_scope import BranchScope
from app.domain.enums import SIMPLE_PRODUCT_TYPES, StockCountScope, StockCountStatus
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.pricing import BUSINESS_TIMEZONE, business_today
from app.domain.stock_counts import MAX_COUNTED, counting_period
from app.models.auth import User
from app.models.batch import BatchBalance, ItemBatch
from app.models.branch import Branch
from app.models.catalogue import Category, InventoryItem, Location
from app.models.inventory import InventoryBalance
from app.models.stock_adjustment import StockAdjustment, StockAdjustmentLine
from app.models.stock_count import StockCount, StockCountEntry, StockCountLine
from app.schemas.batches import BatchFields
from app.schemas.stock_counts import (
    CountApproveRequest,
    CountBatchOut,
    CountEntriesRequest,
    CountEntryOut,
    CountItemIn,
    CountItemOut,
    CountLineOut,
    CountPartIn,
    CountProblemOut,
    CountProgressOut,
    CountReviewOut,
    CountSavedOut,
    CountScanOut,
    CountSheetOut,
    CountSheetRowOut,
    CountStartRequest,
    CountUnitOut,
    LineFilter,
    OpenCountItemOut,
    OpenCountLineOut,
    ReviewFilter,
    ReviewLineOut,
    StockCountDetailOut,
    StockCountOut,
)
from app.services import batch_service, stock_count_review
from app.services.audit_service import record_audit
from app.services.barcode_service import find_scan
from app.services.batch_tracking_service import CORRECT_PERMISSION
from app.services.branch_guard import assert_location_in_scope, assert_record_in_scope
from app.services.branch_service import BRANCHES_ALL_PERMISSION
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import lock_item_costs, lock_or_create_balance
from app.services.sequence_service import next_sequence_codes
from app.services.sorting import sort_rows
from app.services.stock_adjustment_service import create_count_adjustment, other_checker_exists
from app.services.stock_count_guard import OPEN_COUNT, open_count_at
from app.services.stock_count_review import Evaluated
from app.services.unit_service import (
    LineEntry,
    hold_item,
    hold_items,
    quantity_out,
    resolve_quantity,
    units_of_items,
)

COUNT_PERMISSION = "stock:count"
APPROVE_PERMISSION = "stock:count_approve"
NUMBER_PREFIX = "QSH-CNT"
NOT_FOUND = "Stock take not found"
ENTITY = "stock_count"
# Batches without stock are still offered this long after their last movement here.
RECENT_BATCH_DAYS = 90
MAX_NAMED = 5
# Lines with their quantities in one audit row; the totals always cover all of them.
MAX_AUDITED_LINES = 200


def utcnow() -> datetime:
    return datetime.now(UTC)


def _names(skus: Iterable[str]) -> str:
    found = list(skus)
    more = f" and {len(found) - MAX_NAMED} more" if len(found) > MAX_NAMED else ""
    return ", ".join(found[:MAX_NAMED]) + more


# --------------------------------------------------------------------- loading and locks


def _visible(
    db: Session, scope: BranchScope, count_id: uuid.UUID, *, for_write: bool = False
) -> StockCount:
    """404 outside the scope. Runs before the idempotency guard, so a replayed key cannot return
    a count of another branch."""
    count = db.get(StockCount, count_id, populate_existing=True)
    assert_record_in_scope(
        scope, count.branch_id if count else None, for_write=for_write, message=NOT_FOUND
    )
    assert count is not None
    return count


def _lock_count(db: Session, count_id: uuid.UUID, *, shared: bool = False) -> StockCount:
    db.flush()
    count = db.scalar(
        select(StockCount)
        .where(StockCount.id == count_id)
        .with_for_update(read=shared, of=StockCount)
        .execution_options(populate_existing=True)
    )
    if count is None:
        raise NotFoundError(NOT_FOUND)
    return count


def _assert_status(count: StockCount, *allowed: StockCountStatus) -> None:
    if count.status in {s.value for s in allowed}:
        return
    what = {
        StockCountStatus.COUNTING.value: "is still being counted",
        StockCountStatus.SUBMITTED.value: "was submitted; ask the manager to send it back",
        StockCountStatus.POSTED.value: "is finished",
        StockCountStatus.CANCELLED.value: "was cancelled",
    }[count.status]
    raise ConflictError(f"{count.number} {what}", code="count_status")


def _require_key(key: str | None) -> None:
    if not (key or "").strip():
        raise ValidationDomainError("The Idempotency-Key header is required")


def _guard(
    db: Session, action: str, count_id: uuid.UUID, key: str | None, body: dict[str, Any]
) -> tuple[str, str, dict[str, Any] | None]:
    _require_key(key)
    scope = f"cnt_{action}:{count_id.hex}"
    req_hash = hash_request_payload(body)
    return scope, req_hash, acquire_idempotency_guard(
        db, scope=scope, key=key, request_hash=req_hash
    )


def _audit(
    db: Session, count: StockCount, actor_id: uuid.UUID, action: str, **details: Any
) -> None:
    record_audit(
        db,
        actor_id=actor_id,
        action=f"stock_count.{action}",
        entity_type=ENTITY,
        entity_id=str(count.id),
        details={"number": count.number, **details},
    )


# ------------------------------------------------------------------------------- start


def _countable() -> ColumnElement[bool]:
    """Items a count lists: goods in stock without serial numbers."""
    return and_(
        InventoryItem.item_type.in_(SIMPLE_PRODUCT_TYPES),
        ~InventoryItem.is_serialized,
        ~InventoryItem.is_archived,
    )


def _assert_countable(item: InventoryItem) -> None:
    if item.is_serialized:
        raise ValidationDomainError(
            f"'{item.sku}' has serial numbers and is not part of a stock take; use Stock "
            "Adjustments",
            code="serial_item",
        )
    if item.item_type not in SIMPLE_PRODUCT_TYPES:
        raise ValidationDomainError(f"'{item.sku}' is not a stock product and cannot be counted")
    if item.is_archived:
        raise ValidationDomainError(f"'{item.sku}' is archived; restore it first")


def start_count(
    db: Session,
    payload: CountStartRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder,
    scope: BranchScope,
    idempotency_key: str | None,
) -> StockCountDetailOut:
    """Open a count with every item that has a balance row here, also those with no stock: being
    on the list says nothing about the stock."""
    branch_id = scope.require_write_branch()
    if not payload.is_blind and not has_permission(actor_role, APPROVE_PERMISSION):
        raise ForbiddenError(
            f"Permission '{APPROVE_PERMISSION}' required to show the system quantity in a count"
        )
    _require_key(idempotency_key)
    location = assert_location_in_scope(
        db, scope, payload.location_id, for_write=True, message="Storage location not found"
    )
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    guard = f"cnt_start:{actor_id.hex}"
    cached = acquire_idempotency_guard(
        db, scope=guard, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return StockCountDetailOut.model_validate(cached)

    # Neither can be switched off while the count is being opened.
    branch_active = db.scalar(
        select(Branch.is_active).where(Branch.id == branch_id).with_for_update(read=True)
    )
    location_active = db.scalar(
        select(Location.is_active).where(Location.id == location.id).with_for_update(read=True)
    )
    if not branch_active or not location_active:
        raise ConflictError(f"Location '{location.code}' is not active")
    categories = _assert_categories(db, payload.category_ids)

    count_id = uuid.uuid4()
    created = db.scalar(
        pg_insert(StockCount)
        .values(
            id=count_id,
            number=next_sequence_codes(db, prefix=NUMBER_PREFIX, count=1, width=5)[0],
            branch_id=branch_id,
            location_id=location.id,
            scope_kind=payload.scope_kind.value,
            category_ids=[str(c) for c in payload.category_ids] or None,
            is_blind=payload.is_blind,
            status=StockCountStatus.COUNTING.value,
            notes=(payload.notes or "").strip() or None,
            created_by=actor_id,
        )
        .on_conflict_do_nothing(
            index_elements=[StockCount.location_id],
            index_where=StockCount.status.in_([literal(s, literal_execute=True)
                                               for s in OPEN_COUNT]),
        )
        .returning(StockCount.id)
    )
    if created is None:
        number = open_count_at(db, location_id=location.id)
        raise ConflictError(
            f"{number or 'Another stock take'} is still open at {location.code}. Finish or "
            "cancel it first; several people can count in it together",
            code="count_open",
        )
    if payload.scope_kind is not StockCountScope.CHOSEN:
        listed = (
            select(
                func.gen_random_uuid(),
                literal(count_id),
                InventoryItem.id,
                InventoryItem.track_batch,
                InventoryItem.track_expiry,
            )
            .join(InventoryBalance, InventoryBalance.item_id == InventoryItem.id)
            .where(InventoryBalance.location_id == location.id, _countable())
        )
        if payload.scope_kind is StockCountScope.CATEGORIES:
            listed = listed.outerjoin(Category, Category.id == InventoryItem.category_id).where(
                or_(Category.id.in_(categories), Category.parent_id.in_(categories))
            )
        db.execute(
            sa_insert(StockCountLine).from_select(
                ["id", "count_id", "item_id", "track_batch", "track_expiry"],
                listed,
                include_defaults=False,
            )
        )
    count = _lock_count(db, count_id)
    result = _detail(db, count, actor_id)
    _audit(
        db, count, actor_id, "start",
        location=location.code,
        scope_kind=count.scope_kind,
        categories=result.category_names,
        is_blind=count.is_blind,
        listed=result.progress.listed,
    )
    store_idempotency_result(
        db,
        scope=guard,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def _assert_categories(db: Session, ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    wanted = set(ids)
    if wanted and len(
        db.scalars(select(Category.id).where(Category.id.in_(wanted))).all()
    ) != len(wanted):
        raise NotFoundError("Category not found")
    return wanted


# ---------------------------------------------------------------------- list and header


def _progress(
    db: Session, count_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, CountProgressOut]:
    line = StockCountLine
    counted = and_(line.counted_qty.is_not(None), ~line.left_out)
    return {
        r.count_id: CountProgressOut(
            listed=r.listed,
            counted=r.counted,
            not_counted=r.listed - r.counted - r.left_out,
            recount=r.recount,
            left_out=r.left_out,
        )
        for r in db.execute(
            select(
                line.count_id,
                func.count().label("listed"),
                func.count().filter(counted).label("counted"),
                func.count().filter(line.needs_recount).label("recount"),
                func.count().filter(line.left_out).label("left_out"),
            )
            .where(line.count_id.in_(count_ids))
            .group_by(line.count_id)
        )
    }


def _headers(db: Session, counts: Sequence[StockCount]) -> list[dict[str, Any]]:
    """Header fields of the outputs, without the ones of the detail."""
    if not counts:
        return []
    progress = _progress(db, {c.id for c in counts})
    user_ids = {
        u
        for c in counts
        for u in (c.created_by, c.submitted_by, c.approved_by, c.cancelled_by)
        if u is not None
    }
    names: dict[uuid.UUID | None, str] = {
        i: n for i, n in db.execute(select(User.id, User.username).where(User.id.in_(user_ids)))
    }
    places = {
        r.id: r
        for r in db.execute(
            select(Location.id, Location.code, Location.name, Branch.code.label("branch_code"))
            .join(Branch, Branch.id == Location.branch_id)
            .where(Location.id.in_({c.location_id for c in counts}))
        )
    }
    adjustments = {
        r.id: r
        for r in db.execute(
            select(
                StockAdjustment.id, StockAdjustment.reference_code, StockAdjustment.status
            ).where(StockAdjustment.id.in_({c.stock_adjustment_id for c in counts} - {None}))
        )
    }
    out = []
    for c in counts:
        place = places[c.location_id]
        adjustment = adjustments.get(c.stock_adjustment_id)
        out.append(
            {
                **{
                    name: getattr(c, name)
                    for name in (
                        "id", "number", "status", "branch_id", "location_id", "scope_kind",
                        "is_blind", "notes", "revision", "created_by", "created_at",
                        "submitted_at", "approved_at", "cancelled_at", "cancel_reason",
                        "decision_notes", "stock_adjustment_id",
                    )
                },
                "branch_code": place.branch_code,
                "location_code": place.code,
                "location_name": place.name,
                "created_by_username": names[c.created_by],
                "submitted_by_username": names.get(c.submitted_by),
                "approved_by_username": names.get(c.approved_by),
                "cancelled_by_username": names.get(c.cancelled_by),
                "adjustment_code": adjustment.reference_code if adjustment else None,
                "adjustment_status": adjustment.status if adjustment else None,
                "progress": progress.get(c.id, CountProgressOut()),
            }
        )
    return out


def list_counts(
    db: Session,
    *,
    scope: BranchScope,
    status: StockCountStatus | None = None,
    page: int = 1,
    page_size: int = 25,
) -> tuple[list[StockCountOut], int]:
    stmt = scope.filter(select(StockCount), StockCount.branch_id)
    if status is not None:
        stmt = stmt.where(StockCount.status == status.value)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    counts = db.scalars(
        stmt.order_by(StockCount.created_at.desc(), StockCount.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .execution_options(populate_existing=True)
    ).all()
    return [StockCountOut(**h) for h in _headers(db, counts)], total


def _worked_on(db: Session, count: StockCount, user_id: uuid.UUID) -> bool:
    """Submitted it or entered something. Taking the own entry back, or replacing it, does not
    make anybody neutral; an entry that somebody else replaced or sent back no longer counts."""
    if count.submitted_by == user_id:
        return True
    return (
        db.scalar(
            select(StockCountEntry.id)
            .join(StockCountLine, StockCountLine.id == StockCountEntry.line_id)
            .where(
                StockCountLine.count_id == count.id,
                StockCountEntry.counted_by == user_id,
                or_(
                    StockCountEntry.voided_at.is_(None), StockCountEntry.voided_by == user_id
                ),
            )
            .limit(1)
        )
        is not None
    )


def _detail(db: Session, count: StockCount, user_id: uuid.UUID) -> StockCountDetailOut:
    category_ids = [uuid.UUID(c) for c in count.category_ids or []]
    return StockCountDetailOut(
        **_headers(db, [count])[0],
        category_names=list(
            db.scalars(
                select(Category.name).where(Category.id.in_(category_ids)).order_by(Category.name)
            )
        ),
        serial_items=db.scalar(
            select(func.count())
            .select_from(InventoryItem)
            .join(InventoryBalance, InventoryBalance.item_id == InventoryItem.id)
            .where(
                InventoryBalance.location_id == count.location_id,
                InventoryItem.is_serialized,
                ~InventoryItem.is_archived,
            )
        )
        or 0,
        worked_on=_worked_on(db, count, user_id),
    )


def get_count(
    db: Session, count_id: uuid.UUID, *, user_id: uuid.UUID, scope: BranchScope
) -> StockCountDetailOut:
    return _detail(db, _visible(db, scope, count_id), user_id)


# --------------------------------------------------------------------- lines and items


def _shows_stock(count: StockCount, user: PermissionHolder) -> bool:
    return not count.is_blind and (
        has_permission(user, "inventory:read") or has_permission(user, APPROVE_PERMISSION)
    )


def _line_select(count: StockCount, *, with_stock: bool = False) -> Any:
    """Columns of ``CountLineOut``; ``with_stock`` adds the one of ``OpenCountLineOut``."""
    line, item = StockCountLine, InventoryItem
    columns: list[Any] = [
        item.id.label("item_id"),
        item.sku,
        item.name,
        item.name_bn,
        Category.name.label("category_name"),
        item.unit_of_measure,
        item.whole_units_only,
        item.track_batch,
        item.track_expiry,
        line.id.label("line_id"),
        func.coalesce(line.is_found, False).label("is_found"),
        line.counted_qty,
        line.counted_at,
        func.coalesce(line.needs_recount, False).label("needs_recount"),
        func.coalesce(line.left_out, False).label("left_out"),
    ]
    stmt = (
        select(*columns)
        .select_from(item)
        .outerjoin(line, and_(line.item_id == item.id, line.count_id == count.id))
        .outerjoin(Category, Category.id == item.category_id)
    )
    if with_stock:
        stmt = stmt.add_columns(
            func.coalesce(InventoryBalance.quantity_on_hand, 0).label("on_hand")
        ).outerjoin(
            InventoryBalance,
            and_(
                InventoryBalance.item_id == item.id,
                InventoryBalance.location_id == count.location_id,
            ),
        )
    return stmt


def _line_values(row: Any) -> dict[str, Any]:
    return {k: v for k, v in row._mapping.items() if k != "line_id"}


def list_lines(
    db: Session,
    count_id: uuid.UUID,
    *,
    viewer: PermissionHolder,
    scope: BranchScope,
    wanted: LineFilter = "all",
    search: str | None = None,
    category_id: uuid.UUID | None = None,
    page: int = 1,
    page_size: int = 100,
) -> tuple[list[CountLineOut] | list[OpenCountLineOut], int, bool]:
    """Lines of a count; the last value says whether they have the system quantity."""
    count = _visible(db, scope, count_id)
    with_stock = _shows_stock(count, viewer)
    line = StockCountLine
    stmt = _line_select(count, with_stock=with_stock).where(line.id.is_not(None))
    if wanted == "open":
        stmt = stmt.where(line.counted_qty.is_(None), ~line.left_out)
    elif wanted == "counted":
        stmt = stmt.where(line.counted_qty.is_not(None))
    elif wanted == "recount":
        stmt = stmt.where(line.needs_recount)
    if category_id is not None:
        stmt = stmt.where(or_(Category.id == category_id, Category.parent_id == category_id))
    term = (search or "").replace("\x00", "").strip()
    if term:
        stmt = stmt.where(
            or_(
                *(
                    column.icontains(term, autoescape=True)
                    for column in (InventoryItem.sku, InventoryItem.name, InventoryItem.name_bn)
                )
            )
        )
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(
        stmt.order_by(line.needs_recount.desc(), InventoryItem.sku)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    if with_stock:
        return [OpenCountLineOut(**_line_values(r)) for r in rows], total, True
    return [CountLineOut(**_line_values(r)) for r in rows], total, False


def _known_batches(
    db: Session, location_id: uuid.UUID, item_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[CountBatchOut]]:
    """Batches to choose from, by date; without quantities. Some of them have no stock."""
    out: dict[uuid.UUID, list[CountBatchOut]] = {}
    if not item_ids:
        return out
    recent = utcnow() - timedelta(days=RECENT_BATCH_DAYS)
    for b in db.scalars(
        select(ItemBatch)
        .join(BatchBalance, BatchBalance.batch_id == ItemBatch.id)
        .where(
            BatchBalance.location_id == location_id,
            BatchBalance.item_id.in_(item_ids),
            or_(BatchBalance.quantity > 0, BatchBalance.updated_at > recent),
        )
        .order_by(
            ItemBatch.is_placeholder.desc(),
            ItemBatch.expiry_date.asc().nulls_last(),
            ItemBatch.batch_no,
        )
    ):
        out.setdefault(b.item_id, []).append(_batch_out(b))
    return out


def _batch_out(b: ItemBatch) -> CountBatchOut:
    return CountBatchOut(
        batch_id=b.id,
        batch_no=b.batch_no,
        mfg_date=b.mfg_date,
        expiry_date=b.expiry_date,
        is_placeholder=b.is_placeholder,
    )


def _entries_out(
    db: Session, line_id: uuid.UUID | None, user_id: uuid.UUID
) -> list[CountEntryOut]:
    if line_id is None:
        return []
    out = []
    for e, batch, username in db.execute(
        select(StockCountEntry, ItemBatch, User.username)
        .join(User, User.id == StockCountEntry.counted_by)
        .outerjoin(ItemBatch, ItemBatch.id == StockCountEntry.batch_id)
        .where(StockCountEntry.line_id == line_id)
        .order_by(StockCountEntry.saved_at.desc(), StockCountEntry.id)
        .limit(200)
        .execution_options(populate_existing=True)
    ):
        typed = (
            CountBatchOut(
                batch_id=None, batch_no=e.batch_no, mfg_date=e.mfg_date, expiry_date=e.expiry_date
            )
            if e.batch_no is not None
            else None
        )
        out.append(
            CountEntryOut(
                id=e.id,
                quantity=e.quantity,
                entry=quantity_out(e),
                batch=_batch_out(batch) if batch is not None else typed,
                source=e.source,
                started_at=e.started_at,
                counted_at=e.counted_at,
                counted_by_username=username,
                is_mine=e.counted_by == user_id,
                voided_at=e.voided_at,
                void_reason=e.void_reason,
            )
        )
    return out


def _item_out(
    db: Session, count: StockCount, item_id: uuid.UUID, user: User
) -> CountItemOut | OpenCountItemOut | None:
    with_stock = _shows_stock(count, user)
    row = db.execute(
        _line_select(count, with_stock=with_stock).where(InventoryItem.id == item_id)
    ).one_or_none()
    if row is None:
        return None
    values = {
        **_line_values(row),
        "on_list": row.line_id is not None,
        "units": [
            CountUnitOut(unit_code=u.unit_code, unit_factor=u.factor_to_base)
            for u in units_of_items(db, [item_id])
            if u.is_active
        ],
        "batches": (
            _known_batches(db, count.location_id, [item_id]).get(item_id, [])
            if row.track_batch or row.track_expiry
            else []
        ),
        "entries": _entries_out(db, row.line_id, user.id),
    }
    return OpenCountItemOut(**values) if with_stock else CountItemOut(**values)


def get_count_item(
    db: Session,
    count_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    user: User,
    scope: BranchScope,
) -> CountItemOut | OpenCountItemOut:
    """An item of the count with its entries. Items that are not in the count are found by
    scanning them."""
    count = _visible(db, scope, count_id)
    found = _item_out(db, count, item_id, user)
    if found is None or not found.on_list:
        raise NotFoundError("This item is not in the stock take")
    return found


def scan_for_count(
    db: Session, count_id: uuid.UUID, code: str, *, user: User, scope: BranchScope
) -> CountScanOut:
    """What a scanned code means in this count. Like every other answer to a counter it has no
    system quantity in a blind count."""
    count = _visible(db, scope, count_id, for_write=True)
    _assert_status(count, StockCountStatus.COUNTING)
    match = find_scan(db, code, scope)
    if match.item_id is None or match.kind not in ("item", "serial_unit"):
        message = (
            match.message
            if match.status == "invalid"
            else "Unknown code. Put the goods aside and create the product first"
        )
        return CountScanOut(status="unknown", message=message)

    def refused(message: str) -> CountScanOut:
        return CountScanOut(status="refused", message=message)

    item = db.get(InventoryItem, match.item_id, populate_existing=True)
    assert item is not None
    try:
        _assert_countable(item)
    except ValidationDomainError as exc:
        return refused(exc.message)
    if match.label_total is not None:
        return refused(
            f"This label of '{item.sku}' shows a price, not a weight, and prices change. Weigh "
            "the goods and enter the weight"
        )
    if not match.unit_is_active:
        return refused(match.message or f"This unit of '{item.sku}' is switched off")
    return CountScanOut(
        status="matched",
        unit_code=match.unit_code,
        unit_factor=match.unit_factor,
        quantity=match.quantity,
        item=_item_out(db, count, item.id, user),
    )


def count_sheet(
    db: Session,
    count_id: uuid.UUID,
    *,
    scope: BranchScope,
    only_open: bool = False,
    category_id: uuid.UUID | None = None,
) -> CountSheetOut:
    """Rows of the printed sheet by category. It never has a system quantity, blind or not."""
    count = _visible(db, scope, count_id)
    line, item = StockCountLine, InventoryItem
    stmt = (
        select(
            item.id,
            item.sku,
            item.name,
            item.name_bn,
            item.unit_of_measure,
            item.track_batch,
            item.track_expiry,
            Category.name.label("category_name"),
        )
        .join(line, line.item_id == item.id)
        .outerjoin(Category, Category.id == item.category_id)
        .where(line.count_id == count.id, ~line.left_out)
        .order_by(Category.name.asc().nulls_last(), item.sku)
    )
    if only_open:
        stmt = stmt.where(line.counted_qty.is_(None))
    if category_id is not None:
        stmt = stmt.where(or_(Category.id == category_id, Category.parent_id == category_id))
    rows = db.execute(stmt).all()
    batches = _known_batches(
        db, count.location_id, [r.id for r in rows if r.track_batch or r.track_expiry]
    )
    place = db.get(Location, count.location_id)
    assert place is not None
    return CountSheetOut(
        number=count.number,
        location_code=place.code,
        location_name=place.name,
        rows=[
            CountSheetRowOut(
                sku=r.sku,
                name=r.name,
                name_bn=r.name_bn,
                category_name=r.category_name,
                unit_of_measure=r.unit_of_measure,
                tracks_batches=r.track_batch or r.track_expiry,
                batches=batches.get(r.id, []),
            )
            for r in rows
        ],
    )


# ----------------------------------------------------------------------------- entries


def _dhaka(value: datetime) -> datetime:
    """A typed time; without a zone it is the clock on the wall of the shop."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo(BUSINESS_TIMEZONE))
    return value.astimezone(UTC)


def _paper_period(
    payload: CountEntriesRequest, count: StockCount, now: datetime
) -> tuple[datetime, datetime]:
    """Times on paper have no seconds. The whole first and last minute belong to the period, so a
    sale in one of them asks for a new count instead of a guess."""
    assert payload.started_at is not None and payload.finished_at is not None
    minute = {"second": 0, "microsecond": 0}
    started = _dhaka(payload.started_at).replace(**minute)  # type: ignore[arg-type]
    finished = _dhaka(payload.finished_at).replace(**minute)  # type: ignore[arg-type]
    if finished < started:
        raise ValidationDomainError("The finish time is before the start time")
    if finished > now:
        raise ValidationDomainError("The finish time is in the future")
    if started < count.created_at.astimezone(UTC).replace(**minute):  # type: ignore[arg-type]
        raise ValidationDomainError("The start time is before the stock take was started")
    return started, min(finished + timedelta(minutes=1, microseconds=-1), now)


def _lock_lines(
    db: Session, count: StockCount, items: dict[uuid.UUID, InventoryItem]
) -> dict[uuid.UUID, StockCountLine]:
    """Lines of the items in item order; an item that is not in the list is added."""
    ids = sorted(items, key=str)
    db.execute(
        pg_insert(StockCountLine)
        .values(
            [
                {
                    "id": uuid.uuid4(),
                    "count_id": count.id,
                    "item_id": i,
                    "is_found": count.scope_kind != StockCountScope.CHOSEN.value,
                }
                for i in ids
            ]
        )
        .on_conflict_do_nothing(constraint="uq_stock_count_lines_count_item")
    )
    return {
        ln.item_id: ln
        for ln in db.scalars(
            select(StockCountLine)
            .where(StockCountLine.count_id == count.id, StockCountLine.item_id.in_(ids))
            .order_by(StockCountLine.item_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }


def _lock_balances(
    db: Session, location_id: uuid.UUID, item_ids: Collection[uuid.UUID]
) -> None:
    """``lock_or_create_balance`` for many items, strictly one after the other in item order.

    A new row is locked by its insert, so it must not be made before the earlier items are locked:
    a receipt that holds one of them may be waiting for the new row. Rows that exist are locked
    together up to the next missing one.
    """
    ids = sorted(set(item_ids), key=str)
    if not ids:
        return
    db.flush()
    known = set(
        db.scalars(
            select(InventoryBalance.item_id).where(
                InventoryBalance.location_id == location_id, InventoryBalance.item_id.in_(ids)
            )
        )
    )
    run: list[uuid.UUID] = []
    for item_id in ids:
        if item_id in known:
            run.append(item_id)
            continue
        _lock_known_balances(db, location_id, run)
        run = []
        lock_or_create_balance(db, item_id=item_id, location_id=location_id)
    _lock_known_balances(db, location_id, run)


def _lock_known_balances(
    db: Session, location_id: uuid.UUID, item_ids: Sequence[uuid.UUID]
) -> None:
    if item_ids:
        db.scalars(
            select(InventoryBalance)
            .where(
                InventoryBalance.location_id == location_id,
                InventoryBalance.item_id.in_(item_ids),
            )
            .order_by(InventoryBalance.item_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()


def _reload_items(
    db: Session, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, InventoryItem]:
    return {
        i.id: i
        for i in db.scalars(
            select(InventoryItem)
            .where(InventoryItem.id.in_(ids))
            .execution_options(populate_existing=True)
        )
    }


def _valid_entries(
    db: Session, line_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[StockCountEntry, str]]]:
    out: dict[uuid.UUID, list[tuple[StockCountEntry, str]]] = {}
    for e, username in db.execute(
        select(StockCountEntry, User.username)
        .join(User, User.id == StockCountEntry.counted_by)
        .where(StockCountEntry.line_id.in_(line_ids), StockCountEntry.voided_at.is_(None))
        .order_by(StockCountEntry.saved_at)
        .execution_options(populate_existing=True)
    ):
        out.setdefault(e.line_id, []).append((e, username))
    return out


def _resolve_part(db: Session, item: InventoryItem, part: CountPartIn) -> LineEntry:
    if part.quantity is not None and part.quantity == ZERO:
        hold_item(db, item)
        return LineEntry(ZERO, ZERO, ZERO)
    return resolve_quantity(db, item, quantity=part.quantity, entry=part.entry)


def _batch_columns(
    db: Session, item: InventoryItem, typed: BatchFields | None
) -> dict[str, Any]:
    if not item.tracks_batches:
        if typed is not None:
            raise ValidationDomainError(
                f"'{item.sku}' does not track batches; leave the batch out"
            )
        return {}
    if typed is None:
        raise ValidationDomainError(
            f"Choose the batch of '{item.sku}', or '{PLACEHOLDER_NO}'", code="batch_required"
        )
    batch, number = batch_service.find_or_check_batch(db, item, typed)
    if batch is not None:
        return {"batch_id": batch.id}
    return {
        "batch_no": number,
        "batch_key": batch_key(number),
        "mfg_date": typed.mfg_date,
        "expiry_date": typed.expiry_date,
    }


def _assert_same_new_batch(
    item: InventoryItem, columns: dict[str, Any], others: Iterable[Any]
) -> None:
    """Two people type the same new number: it must be the same batch."""
    for other in others:
        if other["batch_key"] != columns.get("batch_key") or other["batch_key"] is None:
            continue
        for name, label in (("expiry_date", "expiry"), ("mfg_date", "manufacturing")):
            old, new = other[name], columns[name]
            if old != new and (name == "expiry_date" or None not in (old, new)):
                raise ConflictError(
                    f"Batch {columns['batch_no']} of '{item.sku}' was counted with the {label} "
                    f"date {old or '(none)'}, not {new or '(none)'}. Check the label",
                    code="batch_date_differs",
                )


def save_entries(
    db: Session,
    count_id: uuid.UUID,
    payload: CountEntriesRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None,
) -> CountSavedOut:
    """Store what was counted. Several people can save at once; only the same item waits."""
    _visible(db, scope, count_id, for_write=True)
    # The age grows while the device tries again, so it is not part of the comparison.
    body = payload.model_dump(mode="json", exclude={"items": {"__all__": {"age_seconds"}}})
    guard, req_hash, cached = _guard(
        db, "entries", count_id, idempotency_key, {"actor_id": str(actor_id), **body}
    )
    if cached is not None:
        return CountSavedOut.model_validate(cached)
    count = _lock_count(db, count_id, shared=True)
    _assert_status(count, StockCountStatus.COUNTING)

    wanted = {i.item_id: i for i in payload.items}
    items = _reload_items(db, wanted)
    if len(items) != len(wanted):
        raise NotFoundError("Inventory item not found")
    for item in items.values():
        _assert_countable(item)
    lines = _lock_lines(db, count, items)
    earlier = _valid_entries(db, [ln.id for ln in lines.values()])
    _assert_modes(items, lines, wanted, earlier)

    hold_items(db, wanted)
    parts = {
        item_id: [_resolve_part(db, items[item_id], p) for p in wanted[item_id].parts]
        for item_id in sorted(wanted, key=str)
    }
    _lock_balances(db, count.location_id, wanted)
    # The tracking flags cannot change any more: the switch needs the balances too.
    items = _reload_items(db, wanted)
    now = utcnow()
    paper = _paper_period(payload, count, now) if payload.source == "paper" else None
    for item_id, typed in wanted.items():
        item, line = items[item_id], lines[item_id]
        _assert_countable(item)
        if paper is not None:
            period = paper
        else:
            assert typed.age_seconds is not None
            period = now - timedelta(seconds=float(typed.age_seconds)), now
        named = earlier.get(line.id, [])
        old = [e for e, _name in named]
        if typed.mode == "replace":
            if others := [(e, name) for e, name in named if e.counted_by != actor_id]:
                _audit(
                    db, count, actor_id, "replace",
                    sku=item.sku, entries=_audit_entries(db, others),
                )
            _void(old, actor_id=actor_id, reason="Counted again", now=now)
            old = []
        _write(db, line, item, typed, parts[item_id], old, period, payload.source, actor_id, now)
    db.flush()
    rows = db.execute(
        _line_select(count).where(InventoryItem.id.in_(wanted)).order_by(InventoryItem.sku)
    ).all()
    result = CountSavedOut(
        lines=[CountLineOut(**_line_values(r)) for r in rows]
    )
    store_idempotency_result(
        db,
        scope=guard,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def _assert_modes(
    items: dict[uuid.UUID, InventoryItem],
    lines: dict[uuid.UUID, StockCountLine],
    wanted: dict[uuid.UUID, CountItemIn],
    earlier: dict[uuid.UUID, list[tuple[StockCountEntry, str]]],
) -> None:
    """Nobody counts a shelf twice by accident: a second entry says what it is."""
    clash = [
        item_id
        for item_id, typed in wanted.items()
        if earlier.get(lines[item_id].id)
        and (typed.mode is None or (typed.mode == "add" and lines[item_id].left_out))
    ]
    if not clash:
        return
    first = min(clash, key=lambda i: items[i].sku)
    if lines[first].left_out and wanted[first].mode == "add":
        raise ConflictError(
            f"'{items[first].sku}' was left out of this stock take; choose 'Count again'",
            code="already_counted",
        )
    people = _names(sorted({name for _e, name in earlier[lines[first].id]}))
    others = f" ({_names(sorted(items[i].sku for i in clash))})" if len(clash) > 1 else ""
    raise ConflictError(
        f"'{items[first].sku}' was already counted by {people}{others}. Choose 'Add' for another "
        "place, or 'Count again' to replace it",
        code="already_counted",
    )


def _audit_entries(
    db: Session, entries: Sequence[tuple[StockCountEntry, str]]
) -> list[dict[str, Any]]:
    ids = {e.batch_id for e, _name in entries if e.batch_id is not None}
    numbers: dict[uuid.UUID | None, str] = {
        i: n
        for i, n in db.execute(
            select(ItemBatch.id, ItemBatch.batch_no).where(ItemBatch.id.in_(ids))
        )
    }
    return [
        {
            "quantity": plain(e.quantity),
            "batch": numbers.get(e.batch_id, e.batch_no),
            "counted_by": name,
        }
        for e, name in entries
    ]


def _void(
    entries: Iterable[StockCountEntry], *, actor_id: uuid.UUID, reason: str, now: datetime
) -> None:
    for e in entries:
        e.voided_at, e.voided_by, e.void_reason = now, actor_id, reason


def _write(
    db: Session,
    line: StockCountLine,
    item: InventoryItem,
    typed: CountItemIn,
    parts: Sequence[LineEntry],
    old: Sequence[StockCountEntry],
    period: tuple[datetime, datetime],
    source: Literal["live", "paper"],
    actor_id: uuid.UUID,
    now: datetime,
) -> None:
    new_batches: list[Any] = [
        {n: getattr(e, n) for n in ("batch_key", "expiry_date", "mfg_date")} for e in old
    ]
    entries = list(old)
    for part, sent in zip(parts, typed.parts, strict=True):
        columns = _batch_columns(db, item, sent.batch)
        if "batch_key" in columns:
            _assert_same_new_batch(item, columns, new_batches)
            new_batches.append(columns)
        entry = StockCountEntry(
            line_id=line.id,
            item_id=item.id,
            quantity=part.quantity,
            source=source,
            started_at=period[0],
            counted_at=period[1],
            saved_at=now,
            counted_by=actor_id,
            **part.columns(),
            **columns,
        )
        db.add(entry)
        entries.append(entry)
    if not old:
        line.track_batch, line.track_expiry = item.track_batch, item.track_expiry
    line.needs_recount, line.left_out, line.left_out_reason = False, False, None
    _add_up(line, entries, item.sku)


def _add_up(line: StockCountLine, entries: Sequence[StockCountEntry], sku: str) -> None:
    """Sum and period of the valid entries; no entries = not counted."""
    if not entries:
        line.counted_qty = line.started_at = line.counted_at = None
        return
    counted = sum((e.quantity for e in entries), ZERO)
    if counted > MAX_COUNTED:
        raise ValidationDomainError(
            f"The counted quantity of '{sku}' is more than {MAX_COUNTED:,}; check what was typed"
        )
    line.counted_qty = counted
    line.started_at, line.counted_at = counting_period(
        (e.started_at, e.counted_at) for e in entries
    )


def void_entry(
    db: Session,
    count_id: uuid.UUID,
    entry_id: uuid.UUID,
    *,
    reason: str,
    actor: User,
    scope: BranchScope,
) -> CountItemOut | OpenCountItemOut:
    """Take back an own entry; it stays in the history of the count."""
    _visible(db, scope, count_id, for_write=True)
    count = _lock_count(db, count_id, shared=True)
    _assert_status(count, StockCountStatus.COUNTING)
    place = db.execute(
        select(StockCountLine.item_id, InventoryItem.sku)
        .join(StockCountEntry, StockCountEntry.line_id == StockCountLine.id)
        .join(InventoryItem, InventoryItem.id == StockCountLine.item_id)
        .where(StockCountEntry.id == entry_id, StockCountLine.count_id == count.id)
    ).one_or_none()
    if place is None:
        raise NotFoundError("Entry not found")
    item_id, sku = place
    line = db.scalar(
        select(StockCountLine)
        .where(StockCountLine.count_id == count.id, StockCountLine.item_id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert line is not None
    valid = _valid_entries(db, [line.id]).get(line.id, [])
    found = next(((e, name) for e, name in valid if e.id == entry_id), None)
    if found is None:
        raise ConflictError("This entry was already taken back")
    entry = found[0]
    if entry.counted_by != actor.id:
        raise ForbiddenError(
            "Only the person who entered it can take it back. Choose 'Count again' instead"
        )
    _void([entry], actor_id=actor.id, reason=reason, now=utcnow())
    _add_up(line, [e for e, _name in valid if e is not entry], sku)
    _audit(
        db, count, actor.id, "void", sku=sku, reason=reason, entries=_audit_entries(db, [found])
    )
    db.commit()
    result = _item_out(db, count, item_id, actor)
    assert result is not None
    return result


# ---------------------------------------------------------------------- submit, decide


def count_problems(
    db: Session, count_id: uuid.UUID, *, scope: BranchScope
) -> list[CountProblemOut]:
    """What the counters still have to do before they can submit."""
    count = _visible(db, scope, count_id)
    if count.status != StockCountStatus.COUNTING.value:
        return []  # from here on it is about the difference: that is in the review
    return stock_count_review.problems_out(
        stock_count_review.evaluate(db, count), stage="count"
    )


def submit_count(
    db: Session,
    count_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None,
) -> StockCountDetailOut:
    _visible(db, scope, count_id, for_write=True)
    guard, req_hash, cached = _guard(
        db, "submit", count_id, idempotency_key, {"actor_id": str(actor_id)}
    )
    if cached is not None:
        return StockCountDetailOut.model_validate(cached)
    count = _lock_count(db, count_id)
    _assert_status(count, StockCountStatus.COUNTING)
    results = stock_count_review.evaluate(db, count)
    if not results:
        raise ValidationDomainError("Nothing is counted yet")
    open_items = sorted({e.sku for e in results if any(p.stage == "count" for p in e.problems)})
    if open_items:
        raise ConflictError(
            f"Solve the open problems first: {_names(open_items)}", code="count_problems"
        )
    stock_count_review.store_results(db, results)
    count.status = StockCountStatus.SUBMITTED.value
    count.submitted_by, count.submitted_at = actor_id, utcnow()
    count.revision += 1
    db.flush()
    result = _detail(db, count, actor_id)
    _audit(
        db, count, actor_id, "submit",
        revision=count.revision,
        counted=result.progress.counted,
        not_counted=result.progress.not_counted,
    )
    _finish(db, guard, idempotency_key, req_hash, result, actor_id)
    return result


def _finish(
    db: Session,
    guard: str,
    key: str | None,
    req_hash: str,
    result: StockCountDetailOut,
    actor_id: uuid.UUID,
) -> None:
    store_idempotency_result(
        db,
        scope=guard,
        key=key,
        request_hash=req_hash,
        status_code=200,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()


def _chosen_lines(
    db: Session, count: StockCount, item_ids: Collection[uuid.UUID]
) -> list[tuple[StockCountLine, str]]:
    wanted = set(item_ids)
    rows = db.execute(
        select(StockCountLine, InventoryItem.sku)
        .join(InventoryItem, InventoryItem.id == StockCountLine.item_id)
        .where(StockCountLine.count_id == count.id, StockCountLine.item_id.in_(wanted))
        .order_by(StockCountLine.item_id)
        .with_for_update(of=StockCountLine)
        .execution_options(populate_existing=True)
    ).all()
    if len(rows) != len(wanted):
        raise NotFoundError("An item is not in this stock take")
    return [(ln, sku) for ln, sku in rows]


def send_back(
    db: Session,
    count_id: uuid.UUID,
    *,
    item_ids: Collection[uuid.UUID],
    reason: str,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> StockCountDetailOut:
    """Have some items counted again; everything else stays as it was entered."""
    _visible(db, scope, count_id, for_write=True)
    count = _lock_count(db, count_id)
    _assert_status(count, StockCountStatus.SUBMITTED)
    chosen = _chosen_lines(db, count, item_ids)
    found = [
        {
            "sku": sku,
            "expected": None if ln.expected_qty is None else plain(ln.expected_qty),
            "counted": None if ln.counted_qty is None else plain(ln.counted_qty),
        }
        for ln, sku in chosen
    ]
    found.sort(key=lambda row: str(row["sku"]))
    differences = _audit_differences(db, count)  # before the results are cleared
    now = utcnow()
    db.execute(
        update(StockCountEntry)
        .where(
            StockCountEntry.line_id.in_([ln.id for ln, _sku in chosen]),
            StockCountEntry.voided_at.is_(None),
        )
        .values(voided_at=now, voided_by=actor_id, void_reason=f"Sent back: {reason}")
        .execution_options(synchronize_session=False)
    )
    # The other differences are worked out again with the next submit.
    db.execute(
        update(StockCountLine)
        .where(StockCountLine.count_id == count.id)
        .values(expected_qty=None, difference_qty=None, batch_result=None)
        .execution_options(synchronize_session=False)
    )
    db.execute(
        update(StockCountLine)
        .where(StockCountLine.id.in_([ln.id for ln, _sku in chosen]))
        .values(
            counted_qty=None, started_at=None, counted_at=None,
            needs_recount=True, left_out=False, left_out_reason=None,
        )
        .execution_options(synchronize_session=False)
    )
    count.status = StockCountStatus.COUNTING.value
    submitted_by = count.submitted_by
    count.submitted_by = count.submitted_at = None
    db.flush()
    _audit(
        db, count, actor_id, "send_back",
        items=found[:MAX_AUDITED_LINES],
        items_not_listed=max(0, len(found) - MAX_AUDITED_LINES),
        reason=reason,
        submitted_by=str(submitted_by),
        **differences,
    )
    db.commit()
    return _detail(db, count, actor_id)


def leave_out(
    db: Session,
    count_id: uuid.UUID,
    *,
    item_ids: Collection[uuid.UUID],
    reason: str,
    actor_id: uuid.UUID,
    scope: BranchScope,
) -> StockCountDetailOut:
    """Leave the stock of some items as it is. What was counted stays readable."""
    _visible(db, scope, count_id, for_write=True)
    count = _lock_count(db, count_id)
    _assert_status(count, StockCountStatus.SUBMITTED)
    chosen = _chosen_lines(db, count, item_ids)
    for ln, _sku in chosen:
        ln.left_out, ln.left_out_reason, ln.needs_recount = True, reason, False
    count.revision += 1
    db.flush()
    _audit(
        db, count, actor_id, "leave_out",
        items=sorted(sku for _ln, sku in chosen),
        reason=reason,
        revision=count.revision,
    )
    db.commit()
    return _detail(db, count, actor_id)


def cancel_count(
    db: Session,
    count_id: uuid.UUID,
    *,
    reason: str,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder,
    scope: BranchScope,
) -> StockCountDetailOut:
    _visible(db, scope, count_id, for_write=True)
    count = _lock_count(db, count_id)
    _assert_status(count, StockCountStatus.COUNTING, StockCountStatus.SUBMITTED)
    own = count.created_by == actor_id and count.status == StockCountStatus.COUNTING.value
    if not own and not has_permission(actor_role, APPROVE_PERMISSION):
        raise ForbiddenError(
            "Only a manager can cancel this stock take; the person who started it can do so "
            "until it is submitted"
        )
    details: dict[str, Any] = {"was": count.status}
    if count.status == StockCountStatus.SUBMITTED.value:
        details |= _audit_differences(db, count)
    count.status = StockCountStatus.CANCELLED.value
    count.cancelled_by, count.cancelled_at, count.cancel_reason = actor_id, utcnow(), reason
    db.flush()
    _audit(db, count, actor_id, "cancel", reason=reason, **details)
    db.commit()
    return _detail(db, count, actor_id)


def _audit_differences(db: Session, count: StockCount) -> dict[str, Any]:
    """What the count had found, so that a loss does not disappear when it is cancelled or its
    results are cleared. The totals are those of the review; items left out are only listed."""
    rows = stock_count_review.review_lines(db, count)
    totals = stock_count_review.review_totals(rows)

    def quantity(wanted: ReviewFilter) -> str:
        chosen = stock_count_review.filter_review(rows, wanted)
        return plain(abs(sum((r.difference or ZERO for r in chosen), ZERO)))

    def listed(r: ReviewLineOut) -> dict[str, Any]:
        out: dict[str, Any] = {
            "sku": r.sku,
            "expected": None if r.expected is None else plain(r.expected),
            "counted": None if r.counted is None else plain(r.counted),
        }
        if r.moves:
            out["moves"] = [
                {"from": m.from_batch_no, "to": m.to_batch_no, "quantity": plain(m.quantity)}
                for m in r.moves
            ]
        if r.left_out:
            out["left_out"] = True
        return out

    different = [r for r in rows if r.difference or r.moves]
    different.sort(
        key=lambda r: (
            -abs((r.difference or ZERO) * (r.unit_cost or ZERO)), -abs(r.difference or ZERO), r.sku
        )
    )
    return {
        "differences": totals.differences,
        "loss_quantity": quantity("loss"),
        "gain_quantity": quantity("gain"),
        "loss_value": str(totals.loss_value),
        "gain_value": str(totals.gain_value),
        "lines": [listed(r) for r in different[:MAX_AUDITED_LINES]],
        "lines_not_listed": max(0, len(different) - MAX_AUDITED_LINES),
    }


# ----------------------------------------------------------------------------- approve


def approve_count(
    db: Session,
    count_id: uuid.UUID,
    payload: CountApproveRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder,
    scope: BranchScope,
    idempotency_key: str | None,
) -> StockCountDetailOut:
    """Correct the stock: one adjustment with one journal for the differences, and moves between
    batches. All of it or nothing."""
    _visible(db, scope, count_id, for_write=True)
    guard, req_hash, cached = _guard(
        db, "approve", count_id, idempotency_key,
        {"actor_id": str(actor_id), **payload.model_dump(mode="json")},
    )
    if cached is not None:
        return StockCountDetailOut.model_validate(cached)
    count = _lock_count(db, count_id)
    _assert_status(count, StockCountStatus.SUBMITTED)
    if count.revision != payload.revision:
        raise ConflictError(
            f"{count.number} has changed since you opened it; look at it again",
            code="count_changed",
        )
    worked_on = _worked_on(db, count, actor_id)
    if worked_on and other_checker_exists(
        db, actor_id, APPROVE_PERMISSION, branch_id=count.branch_id
    ):
        raise ForbiddenError(
            "You counted or submitted this stock take yourself; another manager must approve it"
        )
    elsewhere = worked_on and other_checker_exists(db, actor_id, APPROVE_PERMISSION)
    location = db.get(Location, count.location_id, populate_existing=True)
    if location is None or not location.is_active:
        raise ConflictError("The location of this stock take is no longer active")

    stored = {
        r.id: r
        for r in db.execute(
            select(
                StockCountLine.id,
                StockCountLine.item_id,
                StockCountLine.expected_qty,
                StockCountLine.difference_qty,
                StockCountLine.batch_result,
            ).where(
                StockCountLine.count_id == count.id,
                StockCountLine.counted_qty.is_not(None),
                ~StockCountLine.left_out,
            )
        )
    }
    touched = {
        r.item_id
        for r in stored.values()
        if r.difference_qty != ZERO or (r.batch_result and r.batch_result["moves"])
    }
    _lock_balances(db, location.id, touched)
    lock_item_costs(db, touched)
    items = _reload_items(db, touched)  # kept, so that no line reads its item again
    results = stock_count_review.evaluate(db, count)
    _assert_still_right(results, stored)
    corrections = [e for e in results if e.has_correction]
    later = [e.sku for e in corrections if stock_count_review.later_dates(e.batch_result)]
    if later and not (
        has_permission(actor_role, CORRECT_PERMISSION)
        and has_permission(actor_role, BRANCHES_ALL_PERMISSION)
    ):
        raise ForbiddenError(
            f"{_names(later)}: goods may get a later expiry date, or none. Only the owner can "
            "approve that; or have them counted again, or leave them out"
        )

    adjustment = _post_differences(db, count, location, corrections, payload, actor_id)
    moves = _post_batch_moves(db, count, location, items, corrections, actor_id)
    stock_count_review.store_results(db, corrections)
    count.status = StockCountStatus.POSTED.value
    count.approved_by, count.approved_at = actor_id, utcnow()
    count.decision_notes = (payload.decision_notes or "").strip() or None
    count.stock_adjustment_id = adjustment.id if adjustment is not None else None
    db.flush()
    _audit(
        db, count, actor_id, "approve",
        revision=count.revision,
        adjustment=adjustment.reference_code if adjustment is not None else None,
        differences=sum(1 for e in corrections if e.difference != ZERO),
        batch_moves=moves,
        total_cost_impact=(
            str(adjustment.total_cost_impact) if adjustment is not None else "0"
        ),
        self_approved_sole_admin=worked_on,
        # Nobody else can approve in this branch, but in others somebody could.
        approvers_in_other_branches=elsewhere,
    )
    result = _detail(db, count, actor_id)
    _finish(db, guard, idempotency_key, req_hash, result, actor_id)
    return result


def _assert_still_right(results: Sequence[Evaluated], stored: dict[uuid.UUID, Any]) -> None:
    changed = [
        e.sku
        for e in results
        if not stock_count_review.same_result(e, stored[e.line_id])
    ]
    if changed:
        raise ConflictError(
            f"The stock history of {_names(changed)} changed since the stock take was submitted; "
            "send these items back or leave them out",
            code="count_changed",
        )
    blocked = [(e.sku, p.message) for e in results for p in e.problems]
    if blocked:
        sku, message = blocked[0]
        others = sorted({s for s, _m in blocked} - {sku})
        more = f" (also: {_names(others)})" if others else ""
        raise ConflictError(
            f"'{sku}': {message}{more}. Or leave the item out", code="count_problems"
        )


def _stored_batch(row: dict[str, Any]) -> dict[str, Any]:
    """A batch of the result as an adjustment line stores it."""
    names = ("batch_id",) if row["batch_id"] else ("batch_no", "mfg_date", "expiry_date")
    return {n: row[n] for n in names if row[n] is not None}


def _post_differences(
    db: Session,
    count: StockCount,
    location: Location,
    corrections: Sequence[Evaluated],
    payload: CountApproveRequest,
    actor_id: uuid.UUID,
) -> StockAdjustment | None:
    lines = []
    for e in sorted(corrections, key=lambda e: str(e.item_id)):
        if e.difference == ZERO:
            continue
        lines.append(
            StockAdjustmentLine(
                item_id=e.item_id,
                system_qty_snapshot=e.expected,
                counted_qty=e.counted,
                direction="increase" if e.difference > ZERO else "decrease",
                quantity=abs(e.difference),
                serial_numbers=[],
                batches=(
                    [
                        {
                            **_stored_batch(e.batch_result["batches"][c["batch"]]),
                            "quantity": plain(abs(Decimal(c["quantity"]))),
                        }
                        for c in e.batch_result["changes"]
                    ]
                    if e.batch_result is not None
                    else None
                ),
            )
        )
    if not lines:
        return None
    assert count.submitted_by is not None and count.submitted_at is not None
    return create_count_adjustment(
        db,
        lines,
        count_id=count.id,
        count_number=count.number,
        location=location,
        requested_by=count.submitted_by,
        requested_at=count.submitted_at,
        entry_date=business_today(),
        actor_id=actor_id,
        decision_notes=payload.decision_notes,
    )


def _post_batch_moves(
    db: Session,
    count: StockCount,
    location: Location,
    items: dict[uuid.UUID, InventoryItem],
    corrections: Sequence[Evaluated],
    actor_id: uuid.UUID,
) -> int:
    reason = f"Stock take {count.number}"
    done = 0
    for e in corrections:
        result = e.batch_result
        if result is None:
            continue
        item = items[e.item_id]
        for move in result["moves"]:
            source, target = result["batches"][move["from"]], result["batches"][move["to"]]
            to_batch = batch_service.get_or_create_batch(
                db,
                item,
                BatchFields.model_validate(_stored_batch(target)),
                actor_id=actor_id,
                allow_expired=True,
            )
            batch_service.write_move(
                db,
                item=item,
                location_id=location.id,
                branch_id=location.branch_id,
                from_batch_id=uuid.UUID(source["batch_id"]),
                to_batch_id=to_batch.id,
                quantity=Decimal(move["quantity"]),
                actor_id=actor_id,
                reason=reason,
            )
            record_audit(
                db,
                actor_id=actor_id,
                action="batch.move",
                entity_type="item_batch",
                entity_id=source["batch_id"],
                details={
                    "sku": item.sku,
                    "location": location.code,
                    "from": {k: source[k] for k in ("batch_no", "mfg_date", "expiry_date")},
                    "to": {k: target[k] for k in ("batch_no", "mfg_date", "expiry_date")},
                    "quantity": move["quantity"],
                    "reason": reason,
                    **({"later_expiry": True} if move["later"] else {}),
                },
            )
            done += 1
    return done


# ------------------------------------------------------------------------------ review


def _reviewed(db: Session, scope: BranchScope, count_id: uuid.UUID) -> StockCount:
    """Submitted, posted, or cancelled after it was submitted."""
    count = _visible(db, scope, count_id)
    if count.status == StockCountStatus.COUNTING.value or count.submitted_at is None:
        raise ConflictError(
            f"{count.number} can be reviewed after it is submitted", code="count_status"
        )
    return count


def review_count(
    db: Session,
    count_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    scope: BranchScope,
    wanted: ReviewFilter = "all",
    search: str | None = None,
    sort: str | None = None,
    can_see_costs: bool = True,
    page: int = 1,
    page_size: int = 100,
) -> CountReviewOut:
    count = _reviewed(db, scope, count_id)
    rows = stock_count_review.review_lines(db, count)
    shown = stock_count_review.filter_review(rows, wanted)
    term = (search or "").strip().casefold()
    if term:
        shown = [
            r
            for r in shown
            if any(term in (text or "").casefold() for text in (r.sku, r.name, r.name_bn))
        ]
    shown = sort_rows(
        shown,
        sort,
        {
            "product": lambda r: r.name.casefold(),
            "expected": lambda r: r.expected,
            "counted": lambda r: r.counted,
            "difference": lambda r: r.difference,
            "cost_value": lambda r: r.cost_value,
        },
        cost_keys=frozenset({"cost_value"}),
        can_see_costs=can_see_costs,
    )
    page_rows = shown[(page - 1) * page_size : page * page_size]
    stock_count_review.add_movements(db, count, page_rows)
    stock_count_review.add_voided(db, count, page_rows)
    return CountReviewOut(
        count=_detail(db, count, user_id),
        totals=stock_count_review.review_totals(rows),
        archived=stock_count_review.archived_with_stock(db, count),
        needs_batch_correct=stock_count_review.needs_batch_correct(rows),
        items=page_rows,
        total=len(shown),
        page=page,
        page_size=page_size,
    )


def review_rows(
    db: Session, count_id: uuid.UUID, *, scope: BranchScope
) -> tuple[str, list[dict[str, Any]]]:
    """Number of the count and the rows of its CSV file."""
    count = _reviewed(db, scope, count_id)
    rows = stock_count_review.review_lines(db, count)
    return count.number, stock_count_review.csv_rows(
        rows, booked=count.status == StockCountStatus.POSTED.value
    )

