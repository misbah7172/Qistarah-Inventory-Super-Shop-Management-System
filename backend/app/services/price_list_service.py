"""Reading and changing the price list: grid, bulk edit, CSV import, history, tiers, locks.

Every change of existing prices goes through ``_Changes``. Locks, in this order: one advisory lock
for the whole price list (so the first price of a key, and two bulk edits, cannot race), then a
key-share lock on the items (a base unit change, a unit deletion or a lock toggle waits, and is
seen when it came first), then a share lock on the branches (their price lock). Documents never
wait for a price edit.
"""

import csv
import io
import itertools
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import delete, func, insert, or_, select, text, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.pricing import PRICE_START, RETAIL_TIER_ID, business_today
from app.domain.text import clean_text
from app.models.auth import User
from app.models.branch import Branch
from app.models.catalogue import Category, InventoryItem, ItemUnit
from app.models.price import ItemPrice, PriceTier
from app.models.shipment import Recipient
from app.schemas.prices import (
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ROWS,
    PriceBulkRequest,
    PriceCellOut,
    PriceConflictOut,
    PriceHistoryOut,
    PriceImportChange,
    PriceImportError,
    PriceImportOut,
    PriceItemOut,
    PriceSaveOut,
    PriceTierCreateRequest,
    PriceTierUpdateRequest,
    ResolvedPriceOut,
)
from app.schemas.units import clean_unit_code
from app.services.audit_service import record_audit
from app.services.branch_guard import can_access_branch
from app.services.cost_redaction import can_see_costs, redact_costs
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import quantize_cost
from app.services.pricing_service import (
    DefaultPrices,
    Pack,
    PriceBook,
    PriceKey,
    PriceRow,
    ResolvedPrice,
    money_text,
    part_minimum,
    plain_number,
    round_up,
)
from app.services.unit_service import COLUMN_LIMIT, hold_items, lock_item

PRICES_WRITE = "prices:write"
PRICES_MANAGE = "prices:manage"
PREVIEW_ROWS = 200
CSV_COLUMNS = [
    "sku", "name", "unit", "unit_factor", "tier", "branch_code", "price", "min_price",
    "effective_from", "in_effect_since",
]
CSV_REQUIRED = ("sku", "price")
TOO_MANY_TO_EXPORT = "Too many rows. Filter by category."


def lock_price_list(db: Session) -> None:
    """Serialize price changes. Take it before any item row lock."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_item_prices'))"))


# ---------------------------------------------------------------------------- changes


@dataclass(frozen=True)
class PriceChange:
    row: int
    item_id: uuid.UUID
    unit_code: str | None
    tier_id: uuid.UUID
    branch_id: uuid.UUID | None
    price: Decimal | None
    min_price: Decimal | None
    effective_from: date
    # (price, minimum) the user saw; None = not checked.
    expected: tuple[Decimal | None, Decimal | None] | None = None
    # Keep the stored minimum (item form, CSV without that column).
    keep_min_price: bool = False
    # Pack size the user saw (base unit: 1); None = not checked.
    expected_factor: Decimal | None = None


@dataclass(frozen=True)
class _Applied:
    change: PriceChange
    key: PriceKey
    unit_code: str
    old: PriceRow | None
    new: PriceRow
    replaces: bool  # a row with this start date exists


@dataclass(frozen=True)
class BranchInfo:
    code: str
    price_lock: bool


class PackSizeError(ConflictError):
    """The price was typed for another pack size than the unit has now."""

    def __init__(
        self, seen: Decimal | None, size: Decimal, unit_code: str, base_unit: str
    ) -> None:
        self.file_message = (
            f"The file says {_plain(seen)} {base_unit} per {unit_code}, but it is "
            f"{_plain(size)} now"
        )
        super().__init__(f"A {unit_code} now has {_plain(size)} {base_unit}; reload the list")


def _plain(value: Decimal | None) -> str | None:
    return None if value is None else plain_number(value)


# Those of the user's branches, and the number in other branches.
Conflicts = tuple[list[PriceConflictOut], int]


class _Changes:
    """Checks price changes one after the other against the price list as it will be."""

    def __init__(
        self,
        db: Session,
        changes: Sequence[PriceChange],
        *,
        actor_role: PermissionHolder | None,
        scope: BranchScope | None,
        lock: bool,
    ) -> None:
        self.db = db
        self.actor_role = actor_role
        self.scope = scope
        self.today = business_today()
        item_ids = {c.item_id for c in changes}
        branch_ids = {c.branch_id for c in changes if c.branch_id is not None}
        if lock:
            lock_price_list(db)
            db.flush()
            hold_items(db, item_ids)
            if branch_ids:
                db.execute(
                    select(Branch.id)
                    .where(Branch.id.in_(branch_ids))
                    .order_by(Branch.id)
                    .with_for_update(read=True)
                ).all()
        self.branches = {
            row.id: BranchInfo(row.code, row.price_lock)
            for row in db.execute(select(Branch.id, Branch.code, Branch.price_lock))
        }
        self.tiers = {
            row.id: (row.code, row.is_active)
            for row in db.execute(select(PriceTier.id, PriceTier.code, PriceTier.is_active))
        }
        self.book = PriceBook.load(db, item_ids)
        self.applied: list[_Applied] = []
        self.errors: list[tuple[PriceChange, AppError]] = []
        self.unchanged = 0
        # Head-office changes first, so branch prices are compared with the new minimum.
        seen: set[tuple[PriceKey, date]] = set()
        for change in sorted(
            changes, key=lambda c: (c.branch_id is not None, c.effective_from, c.row)
        ):
            try:
                self._check(change, seen)
            except AppError as exc:
                self.errors.append((change, exc))
        self.errors.sort(key=lambda e: e[0].row)

    def _check(self, change: PriceChange, seen: set[tuple[PriceKey, date]]) -> None:
        book = self.book
        item = book.items.get(change.item_id)
        if item is None:
            raise NotFoundError("Inventory item not found")
        if change.branch_id is not None and (
            change.branch_id not in self.branches
            or self.scope is None
            or not can_access_branch(self.scope, change.branch_id)
        ):
            raise NotFoundError("Branch not found")
        if change.tier_id not in self.tiers:
            raise NotFoundError("Price group not found")
        needed = PRICES_MANAGE if change.branch_id is None else PRICES_WRITE
        if not has_permission(self.actor_role, needed):
            raise ForbiddenError(
                "Only users with 'prices:manage' can change head-office prices"
                if change.branch_id is None
                else f"Permission '{PRICES_WRITE}' required"
            )

        pack: Pack | None = None
        unit_id: uuid.UUID | None = None
        unit_code = item.base_unit
        if change.unit_code is not None and change.unit_code != item.base_unit.lower():
            unit = book.units.get(change.item_id, {}).get(change.unit_code)
            if unit is None:
                raise ValidationDomainError(f"The item has no unit '{change.unit_code}'")
            # A price of a unit or group that is switched off can still be ended.
            if not unit.is_active and change.price is not None:
                raise ValidationDomainError(f"Unit '{unit.code}' is switched off")
            unit_id, unit_code, pack = unit.id, unit.code, Pack(unit.code, unit.factor)

        size = pack.factor if pack is not None else Decimal("1")
        if change.expected_factor not in (None, size):
            raise PackSizeError(change.expected_factor, size, unit_code, item.base_unit)

        key: PriceKey = (change.item_id, unit_id, change.tier_id, change.branch_id)
        if (key, change.effective_from) in seen:
            raise ValidationDomainError("This price is in the list twice")
        seen.add((key, change.effective_from))

        if change.branch_id is not None:
            if item.price_locked:
                raise ConflictError("Head office locked the prices of this item")
            if self.branches[change.branch_id].price_lock:
                raise ConflictError("Head office locked the prices of this branch")

        old = book.own(key, change.effective_from)
        old_price = old.price if old is not None else None
        old_min = old.min_price if old is not None else None
        if change.expected is not None and change.expected != (old_price, old_min):
            raise ConflictError("Somebody else changed this price; reload the list")
        price = change.price
        min_price = change.min_price
        if change.keep_min_price:
            min_price = old_min if price is not None else None
        if (price, min_price) == (old_price, old_min):
            self.unchanged += 1
            return

        if change.effective_from < self.today:
            raise ValidationDomainError(
                f"The start date {change.effective_from.isoformat()} is in the past; "
                "earlier prices cannot be changed"
            )
        if not self.tiers[change.tier_id][1] and price is not None:
            raise ValidationDomainError("This price group is switched off")
        if price is not None and price <= 0:
            raise ValidationDomainError("Enter a price above 0")
        if min_price is not None:
            if price is None:
                raise ValidationDomainError("A minimum price needs a price")
            if min_price > price:
                hidden = "" if not can_see_costs(self.actor_role) else (
                    f" ({money_text(min_price)})"
                )
                raise ValidationDomainError(f"The price is below its minimum price{hidden}")
        if change.branch_id is not None and price is not None:
            self._check_floor(change, pack, price, min_price)

        new = PriceRow(
            price, min_price, change.effective_from, pack.factor if pack is not None else None
        )
        replaces = old is not None and old.effective_from == change.effective_from
        book.put(key, new)
        self.applied.append(_Applied(change, key, unit_code, old, new, replaces))

    def _check_floor(
        self, change: PriceChange, pack: Pack | None, price: Decimal, min_price: Decimal | None
    ) -> None:
        floor = self.book.minimum(
            change.item_id, pack,
            tier_id=change.tier_id, branch_id=None, on_date=change.effective_from,
        )
        if floor is None:
            return
        amount = f" ({money_text(round_up(floor))})" if can_see_costs(self.actor_role) else ""
        if price < floor:
            raise ValidationDomainError(f"The price is below the head-office minimum{amount}")
        if min_price is not None and min_price < floor:
            raise ValidationDomainError(
                f"The minimum price is below the head-office minimum{amount}"
            )

    def describe(self, change: PriceChange) -> str:
        item = self.book.items.get(change.item_id)
        return item.sku if item is not None else f"row {change.row}"

    def save(self, *, actor_id: uuid.UUID, source: str) -> None:
        """Write what was checked. Call it only without errors and with the locks held."""
        assert not self.errors
        new_rows: list[dict[str, Any]] = []
        for a in self.applied:
            item_id, unit_id, tier_id, branch_id = a.key
            values = {
                "price": a.new.price, "min_price": a.new.min_price,
                "unit_factor": a.new.unit_factor, "created_by": actor_id,
            }
            if a.replaces:
                self.db.execute(
                    update(ItemPrice)
                    .where(
                        ItemPrice.item_id == item_id,
                        ItemPrice.item_unit_id.is_not_distinct_from(unit_id),
                        ItemPrice.tier_id == tier_id,
                        ItemPrice.branch_id.is_not_distinct_from(branch_id),
                        ItemPrice.effective_from == a.new.effective_from,
                    )
                    .values(**values)
                    .execution_options(synchronize_session=False)
                )
            else:
                new_rows.append(
                    {
                        "item_id": item_id, "item_unit_id": unit_id, "tier_id": tier_id,
                        "branch_id": branch_id, "effective_from": a.new.effective_from, **values,
                    }
                )
            record_audit(
                self.db,
                actor_id=actor_id,
                action="price.set",
                entity_type="inventory_item",
                entity_id=str(item_id),
                details={
                    "sku": self.book.items[item_id].sku,
                    "unit": a.unit_code,
                    "unit_factor": _plain(a.new.unit_factor),
                    "tier": self.tiers[tier_id][0],
                    "branch": self.branches[branch_id].code if branch_id is not None else None,
                    "effective_from": a.new.effective_from.isoformat(),
                    "before": _audited(a.old),
                    "after": _audited(a.new),
                    "source": source,
                },
            )
        if new_rows:
            self.db.execute(insert(ItemPrice), new_rows)
        forget_selling_prices(self.db, {a.key[0] for a in self.applied})

    def conflicts(self) -> Conflicts:
        """Branch prices that the head-office changes left below the minimum."""
        days: dict[uuid.UUID, set[date]] = {}
        for a in self.applied:
            if a.change.branch_id is None:
                days.setdefault(a.change.item_id, set()).add(a.change.effective_from)
        return _find_conflicts(self.db, self.book, days, self.scope)


def _find_conflicts(
    db: Session, book: PriceBook, days: Mapping[uuid.UUID, set[date]], scope: BranchScope | None
) -> Conflicts:
    """Branch prices below the head-office minimum, on ``days`` of an item or when they start
    after the first of them."""
    branches = dict(db.execute(select(Branch.id, Branch.code)).tuples().all())
    tiers = dict(db.execute(select(PriceTier.id, PriceTier.code)).tuples().all())
    found: dict[PriceKey, tuple[Decimal, Decimal, str]] = {}
    for key in book.rows:
        item_id, unit_id, tier_id, branch_id = key
        if item_id not in days or not book.branch_prices_count(item_id, branch_id):
            continue
        unit = next(
            (u for u in book.units.get(item_id, {}).values() if u.id == unit_id), None
        )
        # Also branch prices that start after the change.
        later = {r.effective_from for r in book.rows[key]}
        changed = days[item_id]
        for day in sorted(changed | {d for d in later if d > min(changed)}):
            own = book.own(key, day)
            pack = (
                Pack(unit.code, own.unit_factor)
                if unit is not None and own is not None and own.unit_factor
                else None
            )
            floor = book.minimum(
                item_id, pack, tier_id=tier_id, branch_id=None, on_date=day
            )
            if own is not None and own.price and floor is not None and own.price < floor:
                unit_code = unit.code if unit else book.items[item_id].base_unit
                found[key] = (own.price, floor, unit_code)
    shown: list[PriceConflictOut] = []
    hidden = 0
    for (item_id, _unit, tier_id, branch_id), (price, floor, unit_code) in found.items():
        assert branch_id is not None
        if scope is None or not can_access_branch(scope, branch_id):
            hidden += 1
            continue
        shown.append(
            PriceConflictOut(
                branch_code=branches[branch_id],
                sku=book.items[item_id].sku,
                unit_code=unit_code,
                tier_code=tiers[tier_id],
                price=price,
                central_min_price=round_up(floor),
            )
        )
    shown.sort(key=lambda c: (c.sku, c.branch_code, c.tier_code, c.unit_code))
    return shown, hidden


def _unlocked(db: Session, book: PriceBook, scope: BranchScope) -> Conflicts:
    """Conflicts from today on: locked branch prices were not compared with new minimums."""
    today = business_today()
    days = {item_id: {today} for item_id in book.items}
    for (item_id, *_key), rows in book.rows.items():
        days[item_id] |= {r.effective_from for r in rows if r.effective_from > today}
    return _find_conflicts(db, book, days, scope)


def item_unlock_conflicts(db: Session, item_id: uuid.UUID, scope: BranchScope) -> Conflicts:
    return _unlocked(db, PriceBook.load(db, [item_id]), scope)


def branch_unlock_conflicts(db: Session, branch_id: uuid.UUID, scope: BranchScope) -> Conflicts:
    items = db.scalars(select(ItemPrice.item_id).where(ItemPrice.branch_id == branch_id).distinct())
    return _unlocked(db, PriceBook.load(db, items, branch_ids=[branch_id]), scope)


def _audited(row: PriceRow | None) -> dict[str, str | None] | None:
    if row is None:
        return None
    return {
        "price": str(quantize_cost(row.price)) if row.price is not None else None,
        "min_price": str(quantize_cost(row.min_price)) if row.min_price is not None else None,
        "since": row.effective_from.isoformat(),
    }


def forget_selling_prices(db: Session, item_ids: Iterable[uuid.UUID]) -> None:
    """``InventoryItem.selling_price`` of loaded items is read again at the next use."""
    ids = set(item_ids)
    for obj in list(db.identity_map.values()):
        if isinstance(obj, InventoryItem) and obj.id in ids:
            db.expire(obj, ["_retail_price"])


def bulk_save_prices(
    db: Session,
    payload: PriceBulkRequest,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> PriceSaveOut:
    """Save all rows or none."""
    req_hash = hash_request_payload(
        {"actor_id": str(actor_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="prices_bulk", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return PriceSaveOut.model_validate(cached)
    today = business_today()
    changes = _Changes(
        db,
        [
            PriceChange(
                row=number,
                item_id=row.item_id,
                unit_code=row.unit_code,
                tier_id=row.tier_id,
                branch_id=row.branch_id,
                price=row.price,
                min_price=row.min_price,
                effective_from=row.effective_from or today,
                expected=(row.expected_price, row.expected_min_price),
                expected_factor=row.expected_unit_factor,
            )
            for number, row in enumerate(payload.rows, start=1)
        ],
        actor_role=actor_role,
        scope=scope,
        lock=True,
    )
    if changes.errors:
        change, error = changes.errors[0]
        error.message = f"{changes.describe(change)}: {error.message}"
        raise error
    changes.save(actor_id=actor_id, source="price_list")
    conflicts, other = changes.conflicts()
    out = PriceSaveOut(
        changed=len(changes.applied),
        unchanged=changes.unchanged,
        conflicts=conflicts,
        other_conflicts=other,
    )
    store_idempotency_result(
        db,
        scope="prices_bulk",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out


def set_central_retail_price(
    db: Session,
    item: InventoryItem,
    price: Decimal | None,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
) -> None:
    """Head-office retail price of the base unit from today on (item form). Keeps the minimum.
    The caller took ``lock_price_list`` before it locked the item, and commits."""
    changes = _Changes(
        db,
        [
            PriceChange(
                row=1, item_id=item.id, unit_code=None, tier_id=RETAIL_TIER_ID, branch_id=None,
                price=price, min_price=None, effective_from=business_today(), keep_min_price=True,
            )
        ],
        actor_role=actor_role,
        scope=None,
        lock=True,
    )
    if changes.errors:
        raise changes.errors[0][1]
    changes.save(actor_id=actor_id, source="item")


def add_first_prices(
    db: Session, prices: Mapping[uuid.UUID, Decimal | None], *, actor_id: uuid.UUID
) -> None:
    """Head-office retail prices of items created in this transaction (already flushed). Nobody
    else can see the items yet, so nothing is locked."""
    rows = [
        {
            "item_id": item_id, "tier_id": RETAIL_TIER_ID, "price": quantize_cost(price),
            "effective_from": PRICE_START, "created_by": actor_id,
        }
        for item_id, price in prices.items()
        if price  # 0 = no price
    ]
    if rows:
        db.execute(insert(ItemPrice), rows)
        forget_selling_prices(db, prices)


def copy_central_prices(
    db: Session, source: InventoryItem, copies: Sequence[InventoryItem], *, actor_id: uuid.UUID
) -> None:
    """Give new copies of ``source`` its price lock and its head-office prices, today's and coming
    ones: every tier and active pack unit, with the minimums."""
    today = business_today()
    book = PriceBook.load(db, [source.id], branch_ids=[])
    codes = {u.id: u.code for u in book.units.get(source.id, {}).values()}
    rows: list[dict[str, Any]] = []
    for copy in copies:
        copy.price_locked = source.price_locked
        units = {unit.unit_code: unit.id for unit in copy.units}
        for key, stored in book.rows.items():
            _item, unit_id, tier_id, _branch = key
            code = codes.get(unit_id) if unit_id is not None else None
            if code is not None and code not in units:
                continue
            current = book.own(key, today)
            wanted = [(PRICE_START, current)] if current is not None and current.price else []
            wanted += [(r.effective_from, r) for r in stored if r.effective_from > today]
            rows += [
                {
                    "item_id": copy.id, "tier_id": tier_id,
                    "item_unit_id": units[code] if code is not None else None,
                    "unit_factor": row.unit_factor, "price": row.price, "min_price": row.min_price,
                    "effective_from": start, "created_by": actor_id,
                }
                for start, row in wanted
            ]
    if rows:
        db.execute(insert(ItemPrice), rows)
    forget_selling_prices(db, [c.id for c in copies])


def set_price_lock(
    db: Session, item_id: uuid.UUID, price_locked: bool, *, actor_id: uuid.UUID
) -> InventoryItem:
    """Waits for price edits of the item: a branch price is either saved before the lock or
    refused."""
    item = lock_item(db, item_id)
    if item.price_locked != price_locked:
        item.price_locked = price_locked
        record_audit(
            db,
            actor_id=actor_id,
            action="price.lock" if price_locked else "price.unlock",
            entity_type="inventory_item",
            entity_id=str(item_id),
            details={"sku": item.sku},
        )
    db.commit()
    return item


def remove_item_prices(
    db: Session, item: InventoryItem, *, actor_role: PermissionHolder | None
) -> list[dict[str, str | None]]:
    """Delete the prices of an item that is being deleted (the caller locked it); returns them
    for the audit log. Whoever may create items may remove the price an item was created with;
    anything else on the price list is head office's."""
    rows = db.execute(
        select(ItemPrice, PriceTier.code, Branch.code, ItemUnit.unit_code)
        .join(PriceTier, PriceTier.id == ItemPrice.tier_id)
        .outerjoin(Branch, Branch.id == ItemPrice.branch_id)
        .outerjoin(ItemUnit, ItemUnit.id == ItemPrice.item_unit_id)
        .where(ItemPrice.item_id == item.id)
        .order_by(ItemPrice.effective_from, PriceTier.sort_order, Branch.code, ItemUnit.unit_code)
        .execution_options(populate_existing=True)
    ).tuples().all()
    only_first = all(
        price.effective_from == PRICE_START
        and price.min_price is None
        and price.tier_id == RETAIL_TIER_ID
        and price.branch_id is None
        and price.item_unit_id is None
        for price, *_codes in rows
    )
    if (item.price_locked or not only_first) and not has_permission(actor_role, PRICES_MANAGE):
        raise ForbiddenError(
            f"'{item.sku}' has prices set by head office: deleting it requires '{PRICES_MANAGE}'"
        )
    removed = [
        {
            "tier": tier,
            "branch": branch,
            "unit": unit or item.unit_of_measure,
            "unit_factor": _plain(price.unit_factor),
            "price": None if price.price is None else str(price.price),
            "min_price": None if price.min_price is None else str(price.min_price),
            "since": price.effective_from.isoformat(),
        }
        for price, tier, branch, unit in rows
    ]
    db.execute(delete(ItemPrice).where(ItemPrice.item_id == item.id))
    return removed


# ---------------------------------------------------------------------------- reading


def _readable_branch(db: Session, scope: BranchScope, branch_id: uuid.UUID | None) -> None:
    """A price is not a document: the branch is chosen in the request, among the user's own."""
    if branch_id is not None and (
        not can_access_branch(scope, branch_id) or db.get(Branch, branch_id) is None
    ):
        raise NotFoundError("Branch not found")


def list_prices(
    db: Session,
    *,
    scope: BranchScope,
    tier_id: uuid.UUID | None = None,
    branch_id: uuid.UUID | None = None,
    category_id: uuid.UUID | None = None,
    search: str | None = None,
    on_date: date | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[PriceItemOut], int]:
    """Items with the prices of one tier and one branch (None = head office) on one day."""
    _readable_branch(db, scope, branch_id)
    tier_id = tier_id or RETAIL_TIER_ID
    if db.get(PriceTier, tier_id) is None:
        raise NotFoundError("Price group not found")
    day = on_date or business_today()

    filters: list[ColumnElement[bool]] = [InventoryItem.is_archived.is_(False)]
    if category_id is not None:
        filters.append(
            InventoryItem.category_id.in_(
                select(Category.id).where(
                    or_(Category.id == category_id, Category.parent_id == category_id)
                )
            )
        )
    search = (search or "").replace("\x00", "")
    if search.strip():
        filters.append(
            or_(
                *(
                    column.icontains(term, autoescape=True)
                    for term in sorted({search.strip(), clean_text(search)})
                    for column in (InventoryItem.sku, InventoryItem.name, InventoryItem.name_bn)
                )
            )
        )
    total = int(db.scalar(select(func.count()).select_from(InventoryItem).where(*filters)) or 0)
    items = db.execute(
        select(InventoryItem.id, InventoryItem.name, InventoryItem.name_bn)
        .where(*filters)
        .order_by(InventoryItem.name, InventoryItem.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    ids = [row.id for row in items]
    book = PriceBook.load(
        db, ids, tier_ids={tier_id},
        branch_ids=[] if branch_id is None else [branch_id], on_date=day,
    )
    upcoming = _next_prices(db, ids, tier_id=tier_id, branch_id=branch_id, after=day)

    out: list[PriceItemOut] = []
    for row in items:
        info = book.items[row.id]
        cells = [
            _cell(
                book, (row.id, None, tier_id, branch_id), info.base_unit, None, True, day, upcoming
            )
        ]
        for unit in book.units.get(row.id, {}).values():
            key = (row.id, unit.id, tier_id, branch_id)
            pack = Pack(unit.code, unit.factor)
            cells.append(_cell(book, key, unit.code, pack, unit.is_active, day, upcoming))
        out.append(
            PriceItemOut(
                item_id=row.id,
                sku=info.sku,
                name=row.name,
                name_bn=row.name_bn,
                unit_of_measure=info.base_unit,
                price_locked=info.price_locked,
                branch_prices_locked=(
                    branch_id is not None and not book.branch_prices_count(row.id, branch_id)
                ),
                units=cells,
            )
        )
    return out, total


def _next_prices(
    db: Session,
    item_ids: Sequence[uuid.UUID],
    *,
    tier_id: uuid.UUID,
    branch_id: uuid.UUID | None,
    after: date,
) -> dict[tuple[uuid.UUID, uuid.UUID | None], tuple[Decimal | None, date]]:
    rows = db.execute(
        select(
            ItemPrice.item_id, ItemPrice.item_unit_id, ItemPrice.price, ItemPrice.effective_from
        )
        .where(
            ItemPrice.item_id.in_(item_ids),
            ItemPrice.tier_id == tier_id,
            ItemPrice.branch_id.is_not_distinct_from(branch_id),
            ItemPrice.effective_from > after,
        )
        .distinct(ItemPrice.item_id, ItemPrice.item_unit_id)
        .order_by(ItemPrice.item_id, ItemPrice.item_unit_id, ItemPrice.effective_from)
    )
    return {(item, unit): (price, start) for item, unit, price, start in rows}


def _cell(
    book: PriceBook,
    key: PriceKey,
    unit_code: str,
    pack: Pack | None,
    is_active: bool,
    day: date,
    upcoming: dict[tuple[uuid.UUID, uuid.UUID | None], tuple[Decimal | None, date]],
) -> PriceCellOut:
    item_id, unit_id, tier_id, branch_id = key
    own = book.own(key, day)
    if pack is not None and own is not None and own.price is not None and own.unit_factor:
        pack = Pack(pack.code, own.unit_factor)  # an older day: the size of that price
    found = book.resolve(item_id, pack, tier_id=tier_id, branch_id=branch_id, on_date=day)
    central = book.resolve(item_id, pack, tier_id=tier_id, branch_id=None, on_date=day)
    minimum = book.minimum(item_id, pack, tier_id=tier_id, branch_id=branch_id, on_date=day)
    next_price, next_from = upcoming.get((item_id, unit_id), (None, None))
    return PriceCellOut(
        unit_code=unit_code,
        is_base_unit=pack is None,
        unit_factor=pack.factor if pack is not None else Decimal("1"),
        is_active=is_active,
        own_price=own.price if own is not None else None,
        min_price=own.min_price if own is not None else None,
        effective_from=own.effective_from if own is not None else None,
        next_price=next_price,
        next_from=next_from,
        price=found.price if found is not None else None,
        calculated=found is not None and found.calculated,
        source=_source(found),
        source_tier_id=found.tier_id if found is not None else None,
        central_price=central.price if central is not None else None,
        effective_min_price=round_up(minimum) if minimum is not None else None,
    )


def _source(found: ResolvedPrice | None) -> Any:
    if found is None:
        return None
    return "head_office" if found.branch_id is None else "branch"


def price_history(
    db: Session, item_id: uuid.UUID, *, scope: BranchScope
) -> list[PriceHistoryOut]:
    """All dated prices of an item: head office and the user's branches, newest first."""
    base_unit = db.scalar(select(InventoryItem.unit_of_measure).where(InventoryItem.id == item_id))
    if base_unit is None:
        raise NotFoundError("Inventory item not found")
    stmt = (
        select(ItemPrice, PriceTier.name, Branch.code, ItemUnit.unit_code, User.username)
        .join(PriceTier, PriceTier.id == ItemPrice.tier_id)
        .outerjoin(Branch, Branch.id == ItemPrice.branch_id)
        .outerjoin(ItemUnit, ItemUnit.id == ItemPrice.item_unit_id)
        .outerjoin(User, User.id == ItemPrice.created_by)
        .where(ItemPrice.item_id == item_id)
        .order_by(
            ItemPrice.effective_from.desc(), PriceTier.sort_order, Branch.code, ItemUnit.unit_code
        )
        .execution_options(populate_existing=True)
    )
    if not scope.is_group:
        stmt = stmt.where(
            or_(ItemPrice.branch_id.is_(None), ItemPrice.branch_id.in_(scope.allowed_ids))
        )
    return [
        PriceHistoryOut(
            id=row.id,
            unit_code=unit_code or base_unit,
            unit_factor=row.unit_factor,
            tier_id=row.tier_id,
            tier_name=tier_name,
            branch_id=row.branch_id,
            branch_code=branch_code,
            price=row.price,
            min_price=row.min_price,
            effective_from=row.effective_from,
            created_by_username=username,
            updated_at=row.updated_at,
        )
        for row, tier_name, branch_code, unit_code, username in db.execute(stmt).tuples()
    ]


def resolve_prices(
    db: Session,
    item_ids: Sequence[uuid.UUID],
    *,
    scope: BranchScope,
    customer_id: uuid.UUID | None,
    on_date: date | None,
) -> list[ResolvedPriceOut]:
    """Prices of every active unit of the items for a sales form, in the active branch
    ("All branches": head-office prices)."""
    ids = list(dict.fromkeys(item_ids))
    today = business_today()
    branch_id = scope.active_branch_id
    prices = DefaultPrices.load(
        db, ids, customer_id=customer_id, branch_id=branch_id, on_date=on_date
    )
    tier_id, book = prices.tier_id, prices.book
    # The minimum is always today's.
    current = book if prices.on_date == today else PriceBook.load(
        db, ids, tier_ids={tier_id}, branch_ids=[] if branch_id is None else [branch_id],
        on_date=today,
    )
    out: list[ResolvedPriceOut] = []
    for item_id in ids:
        info = book.items.get(item_id)
        if info is None:
            raise NotFoundError("Inventory item not found")
        units: list[tuple[str, Pack | None]] = [(info.base_unit, None)]
        piece = current.minimum(
            item_id, None, tier_id=tier_id, branch_id=branch_id, on_date=today
        ) or Decimal("0")
        units += [
            (u.code, Pack(u.code, u.factor))
            for u in book.units.get(item_id, {}).values()
            if u.is_active
        ]
        for unit_code, pack in units:
            found = prices.find(item_id, pack)
            minimum = current.minimum(
                item_id, pack, tier_id=tier_id, branch_id=branch_id, on_date=today
            )
            part = None
            if pack is not None:
                part = part_minimum(minimum or Decimal("0"), piece, pack.factor, pack.factor)
            out.append(
                ResolvedPriceOut(
                    item_id=item_id,
                    unit_code=unit_code,
                    is_base_unit=pack is None,
                    unit_factor=pack.factor if pack is not None else Decimal("1"),
                    price=found.price if found is not None else None,
                    calculated=found is not None and found.calculated,
                    source=_source(found),
                    min_price=round_up(minimum) if minimum is not None else None,
                    min_price_part=round_up(part) if part else None,
                )
            )
    return out


# -------------------------------------------------------------------------------- CSV


def price_export_rows(
    db: Session,
    *,
    user: User,
    scope: BranchScope,
    tier_id: uuid.UUID | None,
    branch_id: uuid.UUID | None,
    category_id: uuid.UUID | None,
    search: str | None,
) -> list[dict[str, Any]]:
    """The list as rows of an import file; an empty ``effective_from`` means the import day."""
    items, total = list_prices(
        db, scope=scope, tier_id=tier_id, branch_id=branch_id, category_id=category_id,
        search=search, page=1, page_size=MAX_IMPORT_ROWS,
    )
    tier_code = db.scalar(
        select(PriceTier.code).where(PriceTier.id == (tier_id or RETAIL_TIER_ID))
    )
    branch_code = (
        db.scalar(select(Branch.code).where(Branch.id == branch_id)) if branch_id else None
    )
    rows: list[dict[str, Any]] = [
        {
            "sku": item.sku,
            "name": item.name,
            "unit": cell.unit_code,
            "unit_factor": plain_number(cell.unit_factor),
            "tier": tier_code,
            "branch_code": branch_code,
            "price": cell.own_price,
            "min_price": cell.min_price,
            "effective_from": None,
            "in_effect_since": cell.effective_from,
        }
        for item in items
        for cell in item.units
        if cell.is_active
    ]
    if total > MAX_IMPORT_ROWS or len(rows) > MAX_IMPORT_ROWS:
        raise ValidationDomainError(TOO_MANY_TO_EXPORT)
    return redact_costs(rows, user)


def _read_csv(content: str) -> tuple[list[tuple[int, dict[str, str]]], set[str]]:
    if len(content.encode("utf-8", errors="surrogatepass")) > MAX_IMPORT_BYTES:
        raise ValidationDomainError(
            f"The file is too large (at most {MAX_IMPORT_BYTES // 1_000_000} MB)"
        )
    reader = csv.reader(io.StringIO(content.removeprefix("\ufeff"), newline=""))
    rows: list[tuple[int, dict[str, str]]] = []
    header: list[str] | None = None
    try:
        for cells in reader:
            values = [cell.strip() for cell in cells]
            if not any(values):
                continue
            if header is None:
                header = [value.lower().replace(" ", "_") for value in values]
                missing = [name for name in CSV_REQUIRED if name not in header]
                if missing:
                    raise ValidationDomainError(f"Column missing: {', '.join(missing)}")
                doubles = sorted({n for n in header if n and header.count(n) > 1})
                if doubles:
                    raise ValidationDomainError(f"Column twice: {', '.join(doubles)}")
                continue
            if len(rows) == MAX_IMPORT_ROWS:
                raise ValidationDomainError(f"Too many rows (at most {MAX_IMPORT_ROWS:,})")
            # A short row has empty cells at the end.
            row = dict(itertools.zip_longest(header, values[: len(header)], fillvalue=""))
            if any(values[len(header) :]):
                row["_extra"] = "yes"
            rows.append((reader.line_num, row))
    except csv.Error as exc:
        raise ValidationDomainError(f"The CSV file cannot be read: {exc}") from exc
    if not rows or header is None:
        raise ValidationDomainError("The CSV file has no data rows")
    return rows, set(header)


def _csv_money(raw: str, column: str) -> Decimal | None:
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite():
        raise ValidationDomainError(f"'{column}' is not a number (write it like 1250.00)")
    if value < 0:
        raise ValidationDomainError(f"'{column}' cannot be negative")
    if value >= COLUMN_LIMIT or quantize_cost(value) >= COLUMN_LIMIT:
        raise ValidationDomainError(f"'{column}' is too large")
    return quantize_cost(value)


def _csv_text(raw: str) -> str:
    """Exports put an apostrophe before texts a spreadsheet would run as a formula."""
    return raw[1:] if raw[:1] == "'" and raw[1:2] in ("=", "+", "-", "@") else raw


class _Import:
    """A CSV file turned into price changes, with the errors of every row."""

    def __init__(
        self,
        db: Session,
        content: str,
        *,
        actor_role: PermissionHolder | None,
        scope: BranchScope,
        lock: bool,
    ) -> None:
        rows, header = _read_csv(content)
        self.count = len(rows)
        self.errors: list[PriceImportError] = []
        if lock:
            lock_price_list(db)
        skus = {_csv_text(row["sku"]).lower() for _line, row in rows if "\x00" not in row["sku"]}
        self.items = {
            sku.lower(): item_id
            for item_id, sku in db.execute(
                select(InventoryItem.id, InventoryItem.sku).where(
                    func.lower(InventoryItem.sku).in_(skus)
                )
            ).tuples()
        }
        self.tiers = {c: i for c, i in db.execute(select(PriceTier.code, PriceTier.id)).tuples()}
        self.branches = {
            code.lower(): branch_id
            for code, branch_id in db.execute(select(Branch.code, Branch.id)).tuples()
            if can_access_branch(scope, branch_id)
        }
        self.today = business_today()
        self.skus: dict[int, str] = {}
        parsed: list[PriceChange] = []
        for line, row in rows:
            self.skus[line] = _csv_text(row["sku"])
            try:
                parsed.append(self._change(line, row, has_minimum="min_price" in header))
            except AppError as exc:
                self._error(line, exc.message)
        self.changes = _Changes(db, parsed, actor_role=actor_role, scope=scope, lock=lock)
        for change, error in self.changes.errors:
            self._error(
                change.row,
                error.file_message if isinstance(error, PackSizeError) else error.message,
            )
        self.errors.sort(key=lambda e: e.row)

    def _error(self, line: int, message: str) -> None:
        self.errors.append(
            PriceImportError(row=line, sku=self.skus[line][:64], message=message)
        )

    def _change(self, line: int, row: dict[str, str], *, has_minimum: bool) -> PriceChange:
        if "_extra" in row:
            raise ValidationDomainError(
                "More cells than columns; a price like 1,250.00 must be written 1250.00"
            )
        sku = _csv_text(row["sku"])
        if not sku:
            raise ValidationDomainError("'sku' is empty")
        item_id = self.items.get(sku.lower())
        if item_id is None:
            raise NotFoundError("Item not found")
        unit_code: str | None = None
        if raw_unit := _csv_text(row.get("unit", "")):
            try:
                unit_code = clean_unit_code(raw_unit)
            except ValueError as exc:
                raise ValidationDomainError(f"'unit': {exc}") from exc
        tier_id = self.tiers.get(row.get("tier", "").lower() or "retail")
        if tier_id is None:
            raise NotFoundError(f"Price group '{row['tier'][:40]}' not found")
        branch_id: uuid.UUID | None = None
        if raw_branch := _csv_text(row.get("branch_code", "")):
            branch_id = self.branches.get(raw_branch.lower())
            if branch_id is None:
                raise NotFoundError(f"Branch '{raw_branch[:40]}' not found")
        start = self.today
        if raw_date := row.get("effective_from", ""):
            try:
                start = date.fromisoformat(raw_date)
            except ValueError as exc:
                raise ValidationDomainError("'effective_from' must look like 2027-01-31") from exc
        size: Decimal | None = None
        if raw_size := row.get("unit_factor", ""):
            try:
                size = Decimal(raw_size)
            except InvalidOperation:
                size = Decimal("NaN")
            if not size.is_finite():
                raise ValidationDomainError("'unit_factor' is not a number")
        price = _csv_money(row.get("price", ""), "price")
        min_price = _csv_money(row.get("min_price", ""), "min_price")
        return PriceChange(
            row=line, item_id=item_id, unit_code=unit_code, tier_id=tier_id, branch_id=branch_id,
            price=price, min_price=min_price, effective_from=start,
            keep_min_price=not has_minimum, expected_factor=size,
        )

    def refuse_empty_prices(self) -> None:
        """An empty cell must not end a price by accident."""
        for a in self.changes.applied:
            if a.new.price is None:
                self._error(
                    a.change.row, "'price' is empty; end a price on the price list page instead"
                )
        self.errors.sort(key=lambda e: e.row)

    def result(self) -> PriceImportOut:
        conflicts, other = self.changes.conflicts()
        branch_codes = {i: b.code for i, b in self.changes.branches.items()}
        return PriceImportOut(
            rows=self.count,
            changed=len(self.changes.applied),
            unchanged=self.changes.unchanged,
            errors=self.errors,
            conflicts=conflicts,
            other_conflicts=other,
            changes=[
                PriceImportChange(
                    row=a.change.row,
                    sku=self.skus[a.change.row],
                    unit_code=a.unit_code,
                    unit_factor=a.new.unit_factor,
                    base_unit=self.changes.book.items[a.key[0]].base_unit,
                    tier_code=self.changes.tiers[a.key[2]][0],
                    branch_code=branch_codes[a.key[3]] if a.key[3] is not None else None,
                    effective_from=a.new.effective_from,
                    old_price=a.old.price if a.old is not None else None,
                    price=a.new.price,
                    old_min_price=a.old.min_price if a.old is not None else None,
                    min_price=a.new.min_price,
                )
                for a in sorted(self.changes.applied, key=lambda a: a.change.row)[:PREVIEW_ROWS]
            ],
        )


def validate_price_import(
    db: Session, content: str, *, actor_role: PermissionHolder | None, scope: BranchScope
) -> PriceImportOut:
    """Every row error and the coming changes; saves nothing."""
    parsed = _Import(db, content, actor_role=actor_role, scope=scope, lock=False)
    parsed.refuse_empty_prices()
    return parsed.result()


def import_prices(
    db: Session,
    content: str,
    *,
    file_name: str | None,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> PriceImportOut:
    """Check the file again under the locks and save all rows or none."""
    req_hash = hash_request_payload({"actor_id": str(actor_id), "csv_content": content})
    cached = acquire_idempotency_guard(
        db, scope="prices_import", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return PriceImportOut.model_validate(cached)
    parsed = _Import(db, content, actor_role=actor_role, scope=scope, lock=True)
    parsed.refuse_empty_prices()
    if parsed.errors:
        first = parsed.errors[0]
        count = len({e.row for e in parsed.errors})
        raise ValidationDomainError(
            f"Nothing was saved: {count} {'row has' if count == 1 else 'rows have'} errors. "
            f"Row {first.row} ({first.sku}): {first.message}"
        )
    parsed.changes.save(actor_id=actor_id, source="import")
    out = parsed.result()
    record_audit(
        db,
        actor_id=actor_id,
        action="price.import",
        entity_type="price_list",
        entity_id="import",
        details={"file_name": file_name, "rows": out.rows, "changed": out.changed},
    )
    store_idempotency_result(
        db,
        scope="prices_import",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=200,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out


# ------------------------------------------------------------------------------ tiers


def list_price_tiers(db: Session, *, include_inactive: bool = False) -> list[PriceTier]:
    stmt = select(PriceTier).order_by(PriceTier.sort_order, PriceTier.name)
    if not include_inactive:
        stmt = stmt.where(PriceTier.is_active.is_(True))
    return list(db.scalars(stmt).all())


def create_price_tier(
    db: Session, payload: PriceTierCreateRequest, *, actor_id: uuid.UUID
) -> PriceTier:
    lock_price_list(db)
    if db.scalar(select(PriceTier.id).where(PriceTier.code == payload.code)) is not None:
        raise ConflictError(f"Price group '{payload.code}' already exists")
    tier = PriceTier(**payload.model_dump())
    db.add(tier)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="price_tier.create",
        entity_type="price_tier",
        entity_id=str(tier.id),
        details={"code": tier.code, "name": tier.name},
    )
    db.commit()
    db.refresh(tier)
    return tier


def update_price_tier(
    db: Session, tier_id: uuid.UUID, payload: PriceTierUpdateRequest, *, actor_id: uuid.UUID
) -> PriceTier:
    tier = db.scalar(
        select(PriceTier)
        .where(PriceTier.id == tier_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if tier is None:
        raise NotFoundError("Price group not found")
    fields = ("name", "name_bn", "sort_order", "is_active")
    before = {name: getattr(tier, name) for name in fields}
    if payload.is_active is False and tier.is_active:
        if tier.id == RETAIL_TIER_ID:
            raise ConflictError("Retail cannot be switched off: every customer falls back to it")
        # Recipients take a share lock on the tier they get, so this count is complete.
        customers = db.scalar(
            select(func.count()).select_from(Recipient).where(Recipient.price_tier_id == tier.id)
        )
        if customers:
            raise ConflictError(
                f"{customers} customers are in this price group; move them to another one first"
            )
    for name in payload.model_fields_set:
        value = getattr(payload, name)
        if value is not None or name == "name_bn":
            setattr(tier, name, value)
    record_audit(
        db,
        actor_id=actor_id,
        action="price_tier.update",
        entity_type="price_tier",
        entity_id=str(tier.id),
        details={
            "code": tier.code,
            "before": before,
            "after": {name: getattr(tier, name) for name in fields},
        },
    )
    db.commit()
    db.refresh(tier)
    return tier


def assert_tier_for_customer(db: Session, tier_id: uuid.UUID) -> None:
    active = db.scalar(
        select(PriceTier.is_active).where(PriceTier.id == tier_id).with_for_update(read=True)
    )
    if active is None:
        raise NotFoundError("Price group not found")
    if not active:
        raise ValidationDomainError("This price group is switched off")
