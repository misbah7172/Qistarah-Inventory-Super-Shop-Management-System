"""Which price a sales line gets, and the minimum it may not go below.

Prices are dated and VAT-inclusive (``item_prices``). For the customer's tier, then for retail:

1. the branch price of the exact unit (skipped when head office locked the item or the branch)
2. the head-office price of the exact unit
3. the branch price of the base unit x factor
4. the head-office price of the base unit x factor (3 and 4 are "calculated")

A price of 0 counts as "not set": giving goods away takes a typed price. There is no fallback to
the cost.

The minimum is stored next to a price. Left blank, it is taken from the next price in the order
above, but never above the price itself, so the list price is always allowed; 0 means "no minimum".
What counts is the higher of head office's and the branch's. A pack minimum is for whole packs; the
pieces that are left need the minimum per piece (``line_minimum``). It is always today's, so an
older document date does not get around it.
``enforce_minimum`` runs when a draft is saved and again, with the final say, when an invoice is
posted.
"""

import uuid
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, NotFoundError, ValidationDomainError
from app.domain.permissions import PermissionHolder, has_permission
from app.domain.pricing import RETAIL_TIER_ID, business_today
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, ItemUnit
from app.models.price import ItemPrice
from app.models.sales import Quotation, QuotationLine, SalesInvoice, SalesInvoiceLine
from app.models.shipment import Recipient
from app.services.audit_service import record_audit
from app.services.cost_redaction import can_see_costs
from app.services.inventory_service import quantize_cost
from app.services.unit_service import LineEntry

BELOW_MIN_PRICE = "below_min_price"
MIN_PRICE_OVERRIDE = "sales:min_price_override"

SalesLine = QuotationLine | SalesInvoiceLine
_FOUR_PLACES = Decimal("0.0001")
# item, pack unit (None = base unit), tier, branch (None = head office)
PriceKey = tuple[uuid.UUID, uuid.UUID | None, uuid.UUID, uuid.UUID | None]


@dataclass(frozen=True)
class Pack:
    """The unit of a line: its factor can be older than the item's (saved drafts)."""

    code: str
    factor: Decimal


@dataclass(frozen=True)
class Unit:
    id: uuid.UUID
    code: str
    factor: Decimal
    is_active: bool


@dataclass(frozen=True)
class PriceRow:
    """One stored price. ``price`` None = ended."""

    price: Decimal | None
    min_price: Decimal | None
    effective_from: date
    # Base units in the pack when the price was made; None = base unit.
    unit_factor: Decimal | None


@dataclass(frozen=True)
class ItemInfo:
    sku: str
    base_unit: str
    price_locked: bool


@dataclass(frozen=True)
class ResolvedPrice:
    """Price of one typed unit and the minimum stored next to it (not rounded)."""

    price: Decimal
    min_price: Decimal | None
    tier_id: uuid.UUID
    branch_id: uuid.UUID | None
    calculated: bool
    # Pack size of the stored price; None = price of the base unit.
    pack_size: Decimal | None
    # Rounding to 4 decimals moved the price by more than 1%: only good for the minimum.
    is_lost: bool


@dataclass(frozen=True)
class LineMinimum:
    """Lowest allowed total of a sales line, not rounded."""

    total: Decimal
    per_unit: Decimal  # total / typed quantity
    whole_packs: bool


@dataclass
class PriceBook:
    """Prices of some items, loaded with a fixed number of queries."""

    items: dict[uuid.UUID, ItemInfo]
    units: dict[uuid.UUID, dict[str, Unit]]
    locked_branches: set[uuid.UUID]
    # Oldest first.
    rows: dict[PriceKey, list[PriceRow]] = field(default_factory=dict)

    @classmethod
    def load(
        cls,
        db: Session,
        item_ids: Iterable[uuid.UUID],
        *,
        tier_ids: Collection[uuid.UUID] | None = None,
        branch_ids: Collection[uuid.UUID] | None = None,
        on_date: date | None = None,
    ) -> "PriceBook":
        """Head-office prices are always included. ``tier_ids`` / ``branch_ids`` None = all;
        without ``on_date`` every dated row is loaded."""
        ids = set(item_ids)
        items = {
            row.id: ItemInfo(row.sku, row.unit_of_measure, row.price_locked)
            for row in db.execute(
                select(
                    InventoryItem.id,
                    InventoryItem.sku,
                    InventoryItem.unit_of_measure,
                    InventoryItem.price_locked,
                ).where(InventoryItem.id.in_(ids))
            )
        }
        units: dict[uuid.UUID, dict[str, Unit]] = {}
        for row in db.execute(
            select(
                ItemUnit.item_id,
                ItemUnit.id,
                ItemUnit.unit_code,
                ItemUnit.factor_to_base,
                ItemUnit.is_active,
            )
            .where(ItemUnit.item_id.in_(ids))
            .order_by(ItemUnit.unit_code)
        ):
            units.setdefault(row.item_id, {})[row.unit_code] = Unit(
                row.id, row.unit_code, row.factor_to_base, row.is_active
            )
        locked = set(db.scalars(select(Branch.id).where(Branch.price_lock.is_(True))))
        book = cls(items, units, locked)

        key = (ItemPrice.item_id, ItemPrice.item_unit_id, ItemPrice.tier_id, ItemPrice.branch_id)
        stmt = select(
            *key, ItemPrice.price, ItemPrice.min_price, ItemPrice.effective_from,
            ItemPrice.unit_factor,
        ).where(ItemPrice.item_id.in_(ids))
        if tier_ids is not None:
            stmt = stmt.where(ItemPrice.tier_id.in_({*tier_ids, RETAIL_TIER_ID}))
        if branch_ids is not None:
            stmt = stmt.where(
                ItemPrice.branch_id.is_(None) | ItemPrice.branch_id.in_(branch_ids)
            )
        if on_date is None:
            stmt = stmt.order_by(ItemPrice.effective_from)
        else:
            stmt = (
                stmt.where(ItemPrice.effective_from <= on_date)
                .distinct(*key)
                .order_by(*key, ItemPrice.effective_from.desc())
            )
        for item_id, unit_id, tier_id, branch_id, price, minimum, start, size in db.execute(stmt):
            book.rows.setdefault((item_id, unit_id, tier_id, branch_id), []).append(
                PriceRow(price, minimum, start, size)
            )
        return book

    def own(self, key: PriceKey, on_date: date) -> PriceRow | None:
        """The stored row of exactly this key on that day (also an ended one)."""
        found = None
        for row in self.rows.get(key, ()):
            if row.effective_from <= on_date:
                found = row
        return found

    def put(self, key: PriceKey, new: PriceRow) -> None:
        """Remember a change that is about to be saved."""
        rows = [r for r in self.rows.get(key, ()) if r.effective_from != new.effective_from]
        self.rows[key] = sorted([*rows, new], key=lambda r: r.effective_from)

    def branch_prices_count(self, item_id: uuid.UUID, branch_id: uuid.UUID | None) -> bool:
        return (
            branch_id is not None
            and branch_id not in self.locked_branches
            and not self.items[item_id].price_locked
        )

    def _at(
        self,
        item_id: uuid.UUID,
        pack: Pack | None,
        tier_id: uuid.UUID,
        branch_id: uuid.UUID | None,
        on_date: date,
        *,
        base_row: bool,
    ) -> ResolvedPrice | None:
        factor = pack.factor if pack is not None else Decimal("1")
        unit_id: uuid.UUID | None = None
        if pack is not None and not base_row:
            unit = self.units.get(item_id, {}).get(pack.code)
            if unit is None:
                return None
            unit_id = unit.id
        row = self.own((item_id, unit_id, tier_id, branch_id), on_date)
        if row is None or not row.price:
            return None
        # A line of 10 per carton and a price made for 12: the price follows.
        size = row.unit_factor or Decimal("1")
        exact = row.price * factor / size
        price = round_up(exact)  # up: a calculated price is never below its minimum
        return ResolvedPrice(
            price=price,
            min_price=None if row.min_price is None else row.min_price * factor / size,
            tier_id=tier_id,
            branch_id=branch_id,
            calculated=factor != size,
            pack_size=row.unit_factor,
            is_lost=price - exact > exact / 100,
        )

    def _in_order(
        self,
        item_id: uuid.UUID,
        pack: Pack | None,
        *,
        tier_id: uuid.UUID,
        branch_id: uuid.UUID | None,
        on_date: date,
    ) -> Iterator[ResolvedPrice]:
        """Every price that could be used, the first one first."""
        branches: list[uuid.UUID | None] = [None]
        if self.branch_prices_count(item_id, branch_id):
            branches.insert(0, branch_id)
        for tier in dict.fromkeys((tier_id, RETAIL_TIER_ID)):
            for base_row in (True,) if pack is None else (False, True):
                for branch in branches:
                    found = self._at(item_id, pack, tier, branch, on_date, base_row=base_row)
                    if found is not None:
                        yield found

    def resolve(
        self,
        item_id: uuid.UUID,
        pack: Pack | None,
        *,
        tier_id: uuid.UUID,
        branch_id: uuid.UUID | None,
        on_date: date,
    ) -> ResolvedPrice | None:
        """The price to use; None = the user types one."""
        found = next(
            self._in_order(item_id, pack, tier_id=tier_id, branch_id=branch_id, on_date=on_date),
            None,
        )
        return None if found is None or found.is_lost else found

    def minimum(
        self,
        item_id: uuid.UUID,
        pack: Pack | None,
        *,
        tier_id: uuid.UUID,
        branch_id: uuid.UUID | None,
        on_date: date,
    ) -> Decimal | None:
        """Lowest allowed price of one typed unit, not rounded; None = no minimum."""
        branches: list[uuid.UUID | None] = [None]
        if self.branch_prices_count(item_id, branch_id):
            branches.append(branch_id)
        found = [
            _inherited_minimum(
                self._in_order(item_id, pack, tier_id=tier_id, branch_id=branch, on_date=on_date)
            )
            for branch in branches
        ]
        return max((m for m in found if m), default=None)

    def line_minimum(
        self,
        line: SalesLine,
        *,
        tier_id: uuid.UUID,
        branch_id: uuid.UUID | None,
        on_date: date,
    ) -> LineMinimum | None:
        """Whole packs at the minimum of the pack, the pieces that are left at the minimum per
        piece (or their share of the pack's, when that is higher).

        A pack is as large as the price was made for: a line of 12 per carton is only a part of a
        carton that has 120 now.
        """
        typed = line.quantity if line.entered_quantity is None else line.entered_quantity
        piece = self.minimum(
            line.item_id, None, tier_id=tier_id, branch_id=branch_id, on_date=on_date
        ) or Decimal("0")
        pack = _pack(line.entered_unit_code, line.unit_factor)
        size: Decimal | None = None
        if pack is not None:
            usable = self._in_order(
                line.item_id, pack, tier_id=tier_id, branch_id=branch_id, on_date=on_date
            )
            size = next((found.pack_size for found in usable if found.pack_size), None)
        if pack is None or size is None:
            total, left = piece * line.quantity, Decimal("0")
        else:
            per_pack = self.minimum(
                line.item_id, Pack(pack.code, size),
                tier_id=tier_id, branch_id=branch_id, on_date=on_date,
            ) or Decimal("0")
            left = line.quantity % size
            total = (line.quantity // size) * per_pack + part_minimum(per_pack, piece, left, size)
        if not total:
            return None
        return LineMinimum(total=total, per_unit=total / typed, whole_packs=left == 0)


def part_minimum(per_pack: Decimal, piece: Decimal, quantity: Decimal, size: Decimal) -> Decimal:
    """Minimum of ``quantity`` pieces that are less than a pack of ``size``."""
    return max(piece * quantity, per_pack * quantity / size)


def round_up(value: Decimal) -> Decimal:
    """To the four decimals of a price; also how a minimum is shown, so typing it is enough."""
    return value.quantize(_FOUR_PLACES, rounding=ROUND_CEILING)


def _round_down(value: Decimal) -> Decimal:
    return value.quantize(_FOUR_PLACES, rounding=ROUND_FLOOR)


def _inherited_minimum(prices: Iterable[ResolvedPrice]) -> Decimal | None:
    """The minimum of the first price. Blank = that of the next one, up to the price itself."""
    limit: Decimal | None = None
    for found in prices:
        if found.min_price is not None:
            return found.min_price if limit is None else min(limit, found.min_price)
        limit = found.price if limit is None else min(limit, found.price)
    return None


# ------------------------------------------------------------------------ sales lines


def customer_tier_id(db: Session, customer_id: uuid.UUID | None) -> uuid.UUID:
    """The customer's price group now; retail without one (walk-in customers)."""
    if customer_id is None:
        return RETAIL_TIER_ID
    row = db.execute(
        select(Recipient.id, Recipient.price_tier_id).where(Recipient.id == customer_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError("Customer not found")
    return row.price_tier_id or RETAIL_TIER_ID


@dataclass(frozen=True)
class DefaultPrices:
    """Prices for lines sent without one, on the date of the document. An item that had no price
    yet on an older date takes today's (a first price cannot start in the past)."""

    book: PriceBook
    tier_id: uuid.UUID
    branch_id: uuid.UUID | None
    on_date: date
    # Items without a price on that date, as of today.
    newer: PriceBook | None

    @classmethod
    def load(
        cls,
        db: Session,
        item_ids: Collection[uuid.UUID],
        *,
        customer_id: uuid.UUID | None,
        branch_id: uuid.UUID | None,
        on_date: date | None,
    ) -> "DefaultPrices":
        tier_id = customer_tier_id(db, customer_id)
        today = business_today()
        day = on_date or today
        branch_ids = [] if branch_id is None else [branch_id]
        book = PriceBook.load(db, item_ids, tier_ids={tier_id}, branch_ids=branch_ids, on_date=day)
        newer = None
        if day < today:
            # With a price of the base unit every unit has one.
            missing = [
                item_id
                for item_id in book.items
                if book.resolve(
                    item_id, None, tier_id=tier_id, branch_id=branch_id, on_date=day
                ) is None
            ]
            if missing:
                newer = PriceBook.load(
                    db, missing, tier_ids={tier_id}, branch_ids=branch_ids, on_date=today
                )
        return cls(book, tier_id, branch_id, day, newer)

    def find(self, item_id: uuid.UUID, pack: Pack | None) -> ResolvedPrice | None:
        found = self.book.resolve(
            item_id, pack, tier_id=self.tier_id, branch_id=self.branch_id, on_date=self.on_date
        )
        if found is None and self.newer is not None and item_id in self.newer.items:
            found = self.newer.resolve(
                item_id, pack,
                tier_id=self.tier_id, branch_id=self.branch_id, on_date=business_today(),
            )
        return found

    def price_of(self, item: InventoryItem, line: LineEntry) -> Decimal:
        """Price per typed unit; 422 when the price list has none."""
        found = self.find(item.id, _pack(line.unit_code, line.unit_factor))
        if found is None:
            raise ValidationDomainError(f"No selling price for '{item.sku}'. Enter a price")
        return found.price


def _pack(code: str | None, factor: Decimal | None) -> Pack | None:
    return None if code is None or factor is None else Pack(code, factor)


# ---------------------------------------------------------------------- minimum price


@dataclass(frozen=True)
class MinPriceOverride:
    """"Sell below the minimum" as sent with a request."""

    requested: bool = False
    reason: str | None = None

    def checked_reason(self, actor_role: PermissionHolder | None) -> str | None:
        """The reason, or None when nothing was requested. Fails closed without a role."""
        if not self.requested:
            return None
        if not has_permission(actor_role, MIN_PRICE_OVERRIDE):
            raise ForbiddenError(f"Selling below the minimum price requires {MIN_PRICE_OVERRIDE}")
        reason = (self.reason or "").strip()
        if len(reason) < 3:
            raise ValidationDomainError(
                "Give a reason (at least 3 characters) for selling below the minimum price"
            )
        return reason


NO_OVERRIDE = MinPriceOverride()


def _line_identity(line: SalesLine) -> tuple[object, ...]:
    return (
        line.item_id,
        line.quantity,
        line.entered_unit_code,
        line.unit_factor,
        line.entered_quantity,
        line.unit_price,
        line.entered_unit_price,
        line.line_subtotal,
        line.discount_amount,
        line.line_total,
    )


APPROVAL_COLUMNS = (
    "min_price_snapshot",
    "min_price_approved_total",
    "min_price_override_by",
    "min_price_override_reason",
)


def approval_of(line: SalesLine) -> dict[str, Any]:
    """Columns that copy an approval to the same line of another document."""
    if line.min_price_override_by is None:
        return {}
    return {name: getattr(line, name) for name in APPROVAL_COLUMNS}


def carry_approvals(old: Sequence[SalesLine], new: Sequence[SalesLine]) -> None:
    """Saving a draft replaces its lines. An approval stays only on a line that is still exactly
    the same, once per approved line."""
    approvals: dict[tuple[object, ...], list[dict[str, Any]]] = {}
    for line in old:
        if approval := approval_of(line):
            approvals.setdefault(_line_identity(line), []).append(approval)
    for line in new:
        kept = approvals.get(_line_identity(line))
        if kept:
            for name, value in kept.pop(0).items():
                setattr(line, name, value)


def clear_approvals(lines: Iterable[SalesLine]) -> None:
    for line in lines:
        for name in APPROVAL_COLUMNS:
            setattr(line, name, None)


def is_below(line: SalesLine, minimum_total: Decimal) -> bool:
    # Down: a discount rounded in the shop's favour must not refuse the allowed percentage.
    return line.line_total < _round_down(minimum_total)


def lowest_total(
    book: PriceBook, line: SalesLine, *, tier_id: uuid.UUID, branch_id: uuid.UUID
) -> Decimal:
    """Lowest allowed total of a line today; 0 = no minimum."""
    minimum = book.line_minimum(
        line, tier_id=tier_id, branch_id=branch_id, on_date=business_today()
    )
    return Decimal("0") if minimum is None else _round_down(minimum.total)


def _offer_alone(line: SalesLine) -> bool:
    """Only an offer made the price. Whoever made the offer confirmed that it may go below the
    minimum (``promotion_service``); any other discount on top of it may not."""
    return (
        isinstance(line, SalesInvoiceLine)
        and line.promotion_id is not None
        and line.discount_amount == line.offer_discount_amount
    )


def is_approved(line: SalesLine, minimum: Decimal) -> bool:
    """An approval covers the total and the minimum (per typed unit) it was given for, or
    better."""
    return (
        line.min_price_override_by is not None
        and line.min_price_approved_total is not None
        and line.min_price_snapshot is not None
        and line.line_total >= line.min_price_approved_total
        and _round_down(minimum) <= line.min_price_snapshot
    )


def needs_approval(line: SalesLine) -> bool:
    """For the output of drafts: below the minimum it was last checked against."""
    if line.min_price_override_by is not None or line.min_price_snapshot is None:
        return False
    if _offer_alone(line):
        return False
    quantity = line.quantity if line.entered_quantity is None else line.entered_quantity
    return is_below(line, line.min_price_snapshot * quantity)


def plain_number(value: Decimal) -> str:
    """12.000000 -> "12"."""
    return format(value.normalize(), "f")


def money_text(value: Decimal) -> str:
    """At least two decimals, more only when the amount has them."""
    text = format(quantize_cost(value), "f")
    whole, decimals = text.split(".")
    return f"{int(whole):,}.{decimals.rstrip('0').ljust(2, '0')}"


def enforce_minimum(
    db: Session,
    doc: Quotation | SalesInvoice,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder | None,
    override: MinPriceOverride = NO_OVERRIDE,
    flag_only: bool = False,
) -> None:
    """Check every line (net of its discount) against today's minimum, for the customer's price
    group of today. Below it, a line needs an approval that still covers it or a new one.

    ``flag_only`` (recurring runs) keeps the draft and marks its lines; posting still refuses.
    The document must be flushed. Users without ``costs:read`` never see the minimum: they read
    which items are refused, not which lines or how many, because one request can hold the same
    item at many prices.
    """
    reason = override.checked_reason(actor_role)
    tier_id = customer_tier_id(db, doc.customer_id)
    doc.price_tier_id = tier_id
    today = business_today()
    book = PriceBook.load(
        db,
        {line.item_id for line in doc.lines},
        tier_ids={tier_id},
        branch_ids={doc.branch_id},
        on_date=today,
    )
    is_quotation = isinstance(doc, Quotation)
    number = doc.quotation_number if isinstance(doc, Quotation) else doc.invoice_number
    refused: list[str] = []
    refused_skus: set[str] = set()
    for line in doc.lines:
        minimum = book.line_minimum(
            line, tier_id=tier_id, branch_id=doc.branch_id, on_date=today
        )
        snapshot = None if minimum is None else _round_down(minimum.per_unit)
        if minimum is None or _offer_alone(line) or not is_below(line, minimum.total):
            if line.min_price_override_by is None:
                line.min_price_snapshot = snapshot
            continue
        if is_approved(line, minimum.per_unit):
            continue
        info = book.items[line.item_id]
        price = line.unit_price if line.entered_unit_price is None else line.entered_unit_price
        clear_approvals([line])
        line.min_price_snapshot = snapshot
        if reason is not None:
            line.min_price_approved_total = line.line_total
            line.min_price_override_by = actor_id
            line.min_price_override_reason = reason
            record_audit(
                db,
                actor_id=actor_id,
                action="sales.min_price_override",
                entity_type="quotation" if is_quotation else "sales_invoice",
                entity_id=str(doc.id),
                details={
                    "document": number,
                    "line_no": line.line_no,
                    "sku": info.sku,
                    "unit": line.entered_unit_code or info.base_unit,
                    "unit_price": str(price),
                    "line_total": str(line.line_total),
                    "min_price": str(round_up(minimum.per_unit)),
                    "min_line_total": str(round_up(minimum.total)),
                    "min_price_override_reason": reason,
                },
            )
        elif not flag_only:
            unit = line.entered_unit_code or info.base_unit
            refused_skus.add(info.sku)
            if minimum.whole_packs:
                lowest = f"{money_text(round_up(minimum.per_unit))} per {unit}"
            else:
                lowest = (
                    f"{money_text(round_up(minimum.total))} for "
                    f"{plain_number(line.entered_quantity or line.quantity)} {unit}"
                )
            refused.append(f"line {line.line_no} ({info.sku}), minimum {lowest}")
    if refused and not can_see_costs(actor_role):
        raise ValidationDomainError(
            f"Below minimum price: {', '.join(sorted(refused_skus))}", code=BELOW_MIN_PRICE
        )
    if refused:
        more = f" and {len(refused) - 5} more" if len(refused) > 5 else ""
        raise ValidationDomainError(
            f"Below minimum price: {'; '.join(refused[:5])}{more}", code=BELOW_MIN_PRICE
        )
