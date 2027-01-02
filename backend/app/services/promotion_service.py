"""Offers of the shop: making and changing them, and finding the best one for a bill (phase 46).

- One offer per product: the one that saves the customer the most (owner decision).
- An offer may sell below the minimum price only when somebody confirmed that. Otherwise it
  leaves out the products that would go below it, also when a price or a minimum changes later.
- A price typed by hand gets no offer.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import ItemType, SalesInvoiceStatus
from app.domain.offers import OfferRule, lowest_price, missing_free, parse_rule, saving, spread
from app.domain.pricing import RETAIL_TIER_ID, business_today
from app.domain.text import clean_text
from app.models.auth import User
from app.models.branch import Branch
from app.models.catalogue import Category, InventoryItem
from app.models.price import PriceTier
from app.models.promotion import Promotion
from app.models.sales import SalesInvoice, SalesInvoiceLine
from app.schemas.promotions import (
    BelowMinimumOut,
    NamedOut,
    OfferActiveRequest,
    OfferCheckOut,
    OfferCheckRequest,
    OfferOut,
    OfferSaveRequest,
    OfferStatus,
)
from app.services.audit_service import record_audit
from app.services.cash_guard import shop_day
from app.services.pricing_service import (
    Pack,
    PriceBook,
    customer_tier_id,
    lowest_total,
    round_up,
)

ZERO = Decimal("0")
MAX_SHOWN = 100


# ------------------------------------------------------------------------------ on a bill


@dataclass(frozen=True)
class AppliedOffer:
    """The offer on one line of a bill, and the part of its saving that falls on this line."""

    promotion_id: uuid.UUID
    amount: Decimal
    # What the bill keeps: a later return calculates with it, whatever happens to the offer.
    snapshot: dict[str, Any]
    allow_extra_discount: bool

    @property
    def name(self) -> str:
        return str(self.snapshot["name"])

    def put_on(self, line: SalesInvoiceLine) -> None:
        """``discount_amount`` of the line must already include the saving."""
        line.promotion_id = self.promotion_id
        line.offer_discount_amount = self.amount
        line.offer = self.snapshot


@dataclass(frozen=True)
class BillOffers:
    lines: list[AppliedOffer | None]
    # Text for the cashier per line: more pieces would be free.
    hints: list[str | None]


def _running(
    db: Session, *, branch_id: uuid.UUID, on_date: date, tier_id: uuid.UUID
) -> list[Promotion]:
    """Oldest first, so that equal savings always choose the same one."""
    stmt = (
        select(Promotion)
        .where(
            Promotion.is_active.is_(True),
            Promotion.starts_on <= on_date,
            or_(Promotion.ends_on.is_(None), Promotion.ends_on >= on_date),
            or_(Promotion.branch_ids.is_(None), Promotion.branch_ids.any(branch_id)),  # type: ignore[arg-type]
        )
        .order_by(Promotion.created_at, Promotion.id)
    )
    if tier_id != RETAIL_TIER_ID:
        stmt = stmt.where(Promotion.for_price_groups.is_(True))
    return list(db.scalars(stmt))


def _fits(offer: Promotion, item: InventoryItem, categories: Collection[uuid.UUID]) -> bool:
    if offer.applies_to == "products":
        return item.id in offer.item_ids
    if item.item_type == ItemType.SERVICE.value:
        return False  # delivery or fitting is never part of "all products"
    return offer.applies_to == "all" or not set(categories).isdisjoint(offer.category_ids)


def offers_for(
    db: Session,
    lines: Sequence[SalesInvoiceLine],
    typed: Sequence[bool],
    *,
    customer_id: uuid.UUID | None,
    branch_id: uuid.UUID,
    on_date: date,
) -> BillOffers:
    """The best offer of every product on a bill. ``typed``: lines with a price typed by hand."""
    out: list[AppliedOffer | None] = [None] * len(lines)
    hints: list[str | None] = [None] * len(lines)
    tier_id = customer_tier_id(db, customer_id)
    running = _running(db, branch_id=branch_id, on_date=on_date, tier_id=tier_id)
    groups: dict[uuid.UUID, list[int]] = {}
    for i, line in enumerate(lines):
        if not typed[i]:
            groups.setdefault(line.item_id, []).append(i)
    if not running or not groups:
        return BillOffers(out, hints)

    items = {
        item.id: item
        for item in db.scalars(select(InventoryItem).where(InventoryItem.id.in_(groups)))
    }
    parents = dict(
        db.execute(
            select(Category.id, Category.parent_id).where(
                Category.id.in_({item.category_id for item in items.values()})
            )
        ).tuples().all()
    )
    rules = {offer.id: parse_rule(offer.rule) for offer in running}
    book: PriceBook | None = None
    for item_id, places in groups.items():
        item = items[item_id]
        own = item.category_id
        categories = {c for c in (own, parents.get(own) if own else None) if c is not None}
        fitting = [offer for offer in running if _fits(offer, item, categories)]
        if not fitting:
            continue
        if book is None:
            book = PriceBook.load(
                db, groups, tier_ids={tier_id}, branch_ids={branch_id}, on_date=business_today()
            )
        group = [lines[i] for i in places]
        parts = [(line.quantity, line.line_subtotal) for line in group]
        lowest = [
            lowest_total(book, line, tier_id=tier_id, branch_id=branch_id) for line in group
        ]

        def allowed(
            offer: Promotion, shares: Sequence[Decimal],
            parts: Sequence[tuple[Decimal, Decimal]] = parts, lowest: Sequence[Decimal] = lowest,
        ) -> bool:
            return offer.below_minimum_confirmed_by is not None or all(
                value - share >= low
                for (_, value), share, low in zip(parts, shares, lowest, strict=True)
            )

        best: tuple[Decimal, Promotion, list[Decimal]] | None = None
        for offer in fitting:
            amount = saving(rules[offer.id], parts)
            if amount <= ZERO or (best is not None and amount <= best[0]):
                continue
            shares = spread(amount, [value for _, value in parts])
            if allowed(offer, shares):
                best = (amount, offer, shares)
        if best is not None:
            _, offer, shares = best
            snapshot = {
                "name": offer.name,
                "name_bn": offer.name_bn,
                "rule": offer.rule,
            }
            for i, share in zip(places, shares, strict=True):
                out[i] = AppliedOffer(offer.id, share, snapshot, offer.allow_extra_discount)

        quantity = sum((q for q, _ in parts), ZERO)
        for offer in fitting if best is None else [best[1]]:
            rule = rules[offer.id]
            more = missing_free(rule, quantity)
            full = [value - lowest_price(rule, value, Decimal(1)) for _, value in parts]
            if more and allowed(offer, full):
                hints[places[-1]] = f"{more} more free: {offer.name}"
                break
    return BillOffers(out, hints)


# -------------------------------------------------------------------- below the minimum price


def check_offer(
    db: Session, payload: OfferCheckRequest, *, on_date: date | None = None
) -> OfferCheckOut:
    """Products that this offer can sell below their minimum price, at the prices of that day."""
    day = max(business_today(), on_date or date.min)
    stmt = select(InventoryItem.id, InventoryItem.name).where(
        InventoryItem.is_archived.is_(False)
    )
    if payload.applies_to == "products":
        stmt = stmt.where(InventoryItem.id.in_(payload.item_ids))
    else:
        stmt = stmt.where(InventoryItem.item_type != ItemType.SERVICE.value)
    if payload.applies_to == "categories":
        inside = select(Category.id).where(
            or_(
                Category.id.in_(payload.category_ids),
                Category.parent_id.in_(payload.category_ids),
            )
        )
        stmt = stmt.where(InventoryItem.category_id.in_(inside))
    names = dict(db.execute(stmt).tuples().all())
    tiers = {RETAIL_TIER_ID}
    if payload.for_price_groups:
        tiers |= set(db.scalars(select(PriceTier.id).where(PriceTier.is_active.is_(True))))
    branch_stmt = select(Branch.id, Branch.name).where(Branch.is_active.is_(True))
    if payload.branch_ids is not None:
        branch_stmt = branch_stmt.where(Branch.id.in_(payload.branch_ids))
    branches = dict(db.execute(branch_stmt).tuples().all())
    book = PriceBook.load(db, names, tier_ids=tiers, branch_ids=set(branches), on_date=day)
    own_prices: dict[uuid.UUID, set[uuid.UUID]] = {}
    for item_id, _unit, _tier, branch_id in book.rows:
        if branch_id is not None:
            own_prices.setdefault(item_id, set()).add(branch_id)

    found: list[BelowMinimumOut] = []
    below: set[uuid.UUID] = set()
    for item_id, name in sorted(names.items(), key=lambda row: book.items[row[0]].sku):
        info = book.items[item_id]
        packs: list[Pack | None] = [None]
        packs += [
            Pack(unit.code, unit.factor)
            for unit in book.units.get(item_id, {}).values()
            if unit.is_active
        ]
        places: list[uuid.UUID | None] = [None]
        places += [b for b in branches if b in own_prices.get(item_id, ())]
        for pack in packs:
            for place in places:
                worst = _worst(book, payload.rule, item_id, pack, tiers, place, day)
                if worst is None:
                    continue
                price, offer_price, minimum = worst
                below.add(item_id)
                if len(found) < MAX_SHOWN:
                    found.append(
                        BelowMinimumOut(
                            item_id=item_id,
                            sku=info.sku,
                            name=name,
                            unit=info.base_unit if pack is None else pack.code,
                            branch_name=None if place is None else branches[place],
                            price=price,
                            offer_price=round_up(offer_price),
                            min_price=round_up(minimum),
                        )
                    )
    return OfferCheckOut(
        product_count=len(names), below_minimum_count=len(below), below_minimum=found
    )


def _worst(
    book: PriceBook, rule: OfferRule, item_id: uuid.UUID, pack: Pack | None,
    tiers: Collection[uuid.UUID], branch_id: uuid.UUID | None, day: date,
) -> tuple[Decimal, Decimal, Decimal] | None:
    """Price, offer price and minimum of the price group that goes furthest below it."""
    worst: tuple[Decimal, Decimal, Decimal] | None = None
    for tier_id in tiers:
        found = book.resolve(item_id, pack, tier_id=tier_id, branch_id=branch_id, on_date=day)
        minimum = book.minimum(item_id, pack, tier_id=tier_id, branch_id=branch_id, on_date=day)
        if found is None or minimum is None:
            continue
        size = Decimal(1) if pack is None else pack.factor
        price = lowest_price(rule, found.price, size)
        if price < minimum and (worst is None or minimum - price > worst[2] - worst[1]):
            worst = (found.price, price, minimum)
    return worst


# ------------------------------------------------------------------------- make and change


def require_branches(scope: BranchScope, branch_ids: Collection[uuid.UUID] | None) -> None:
    if scope.is_group:
        return
    if branch_ids is None or not set(branch_ids) <= scope.allowed_ids:
        raise ForbiddenError("This offer counts in branches you do not work in")


def _check_targets(db: Session, payload: OfferSaveRequest) -> None:
    for model, ids, what in (
        (InventoryItem, payload.item_ids, "product"),
        (Category, payload.category_ids, "category"),
        (Branch, payload.branch_ids or [], "branch"),
    ):
        known = db.scalar(select(func.count()).select_from(model).where(model.id.in_(ids)))
        if known != len(set(ids)):
            raise ValidationDomainError(f"A {what} of this offer does not exist any more")


def _confirm(
    db: Session, offer: Promotion, payload: OfferCheckRequest, *, confirmed: bool, actor: User
) -> int:
    """Remember who allowed the offer below the minimum price, or ask. Returns the number of
    products below it."""
    below = check_offer(db, payload, on_date=offer.starts_on).below_minimum_count
    if below and not confirmed:
        raise ConflictError(
            f"This offer sells {below} product{'s' if below > 1 else ''} below the minimum "
            "price. Look at the list and confirm it",
            code="offer_below_minimum",
        )
    offer.below_minimum_confirmed_by = actor.id if below else None
    offer.below_minimum_confirmed_at = datetime.now(UTC) if below else None
    return below


def _audit(db: Session, offer: Promotion, action: str, below: int, actor: User) -> None:
    record_audit(
        db,
        actor_id=actor.id,
        action=f"promotion.{action}",
        entity_type="promotion",
        entity_id=str(offer.id),
        details={
            "name": offer.name,
            "rule": offer.rule,
            "applies_to": offer.applies_to,
            "items": [str(i) for i in offer.item_ids],
            "categories": [str(i) for i in offer.category_ids],
            "branches": None if offer.branch_ids is None else [str(i) for i in offer.branch_ids],
            "starts_on": offer.starts_on.isoformat(),
            "ends_on": offer.ends_on.isoformat() if offer.ends_on else None,
            "allow_extra_discount": offer.allow_extra_discount,
            "for_price_groups": offer.for_price_groups,
            "is_active": offer.is_active,
            "products_below_minimum": below,
        },
    )


def save_offer(
    db: Session,
    payload: OfferSaveRequest,
    *,
    offer_id: uuid.UUID | None = None,
    actor: User,
    scope: BranchScope,
) -> OfferOut:
    """A new offer, or new values for an existing one. Bills that used it stay as they are."""
    require_branches(scope, payload.branch_ids)
    if offer_id is None:
        offer = Promotion(id=uuid.uuid4(), created_by=actor.id, is_active=True)
    else:
        offer = _locked(db, offer_id, scope)
    _check_targets(db, payload)
    offer.name = clean_text(payload.name)
    offer.name_bn = clean_text(payload.name_bn or "") or None
    offer.rule = payload.rule.model_dump(mode="json")
    offer.applies_to = payload.applies_to
    offer.item_ids = list(dict.fromkeys(payload.item_ids))
    offer.category_ids = list(dict.fromkeys(payload.category_ids))
    offer.branch_ids = (
        None if payload.branch_ids is None else list(dict.fromkeys(payload.branch_ids))
    )
    offer.starts_on = payload.starts_on
    offer.ends_on = payload.ends_on
    offer.allow_extra_discount = payload.allow_extra_discount
    offer.for_price_groups = payload.for_price_groups
    below = _confirm(db, offer, payload, confirmed=payload.confirm_below_minimum, actor=actor)
    if offer_id is None:
        db.add(offer)
    db.flush()
    _audit(db, offer, "create" if offer_id is None else "update", below, actor)
    db.commit()
    return _out(db, [offer], scope)[0]


def _locked(db: Session, offer_id: uuid.UUID, scope: BranchScope) -> Promotion:
    offer = db.scalar(select(Promotion).where(Promotion.id == offer_id).with_for_update())
    if offer is None or not _visible(offer, scope):
        raise NotFoundError("This offer was not found")
    require_branches(scope, offer.branch_ids)
    return offer


def set_active(
    db: Session,
    offer_id: uuid.UUID,
    payload: OfferActiveRequest,
    *,
    actor: User,
    scope: BranchScope,
) -> OfferOut:
    """Stop an offer at once, or start it again."""
    offer = _locked(db, offer_id, scope)
    if offer.is_active != payload.is_active:
        below = 0
        if payload.is_active:
            check = OfferCheckRequest(
                rule=parse_rule(offer.rule),
                applies_to=offer.applies_to,  # type: ignore[arg-type]
                item_ids=offer.item_ids,
                category_ids=offer.category_ids,
                branch_ids=offer.branch_ids,
                for_price_groups=offer.for_price_groups,
            )
            below = _confirm(
                db, offer, check, confirmed=payload.confirm_below_minimum, actor=actor
            )
        offer.is_active = payload.is_active
        db.flush()
        _audit(db, offer, "start" if payload.is_active else "stop", below, actor)
        db.commit()
    return _out(db, [offer], scope)[0]


# ------------------------------------------------------------------------------------ list


def _visible(offer: Promotion, scope: BranchScope) -> bool:
    return offer.branch_ids is None or any(scope.is_visible(b) for b in offer.branch_ids)


def _status(offer: Promotion, day: date) -> OfferStatus:
    if not offer.is_active:
        return "stopped"
    if offer.ends_on is not None and offer.ends_on < day:
        return "ended"
    return "planned" if offer.starts_on > day else "running"


def list_offers(db: Session, *, scope: BranchScope, current: bool = False) -> list[OfferOut]:
    """Newest first. ``current``: only running and planned ones."""
    offers = [
        offer
        for offer in db.scalars(
            select(Promotion).order_by(Promotion.created_at.desc(), Promotion.id)
        )
        if _visible(offer, scope)
    ]
    out = _out(db, offers, scope)
    return [o for o in out if not current or o.status in ("running", "planned")]


def _names(db: Session, model: Any, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return dict(db.execute(select(model.id, model.name).where(model.id.in_(ids))).tuples().all())


def _out(db: Session, offers: Sequence[Promotion], scope: BranchScope) -> list[OfferOut]:
    items = _names(db, InventoryItem, {i for o in offers for i in o.item_ids})
    categories = _names(db, Category, {i for o in offers for i in o.category_ids})
    branches = _names(db, Branch, {i for o in offers for i in o.branch_ids or ()})
    users = dict(
        db.execute(
            select(User.id, User.full_name).where(User.id.in_({o.created_by for o in offers}))
        ).tuples().all()
    )
    stats_stmt = (
        select(
            SalesInvoiceLine.promotion_id,
            func.count(SalesInvoiceLine.invoice_id.distinct()),
            func.sum(SalesInvoiceLine.offer_discount_amount),
        )
        .join(SalesInvoice, SalesInvoice.id == SalesInvoiceLine.invoice_id)
        .where(
            SalesInvoiceLine.promotion_id.in_([o.id for o in offers]),
            SalesInvoice.status != SalesInvoiceStatus.REVERSED.value,
        )
        .group_by(SalesInvoiceLine.promotion_id)
    )
    stats = {
        row[0]: (row[1], row[2])
        for row in db.execute(scope.filter(stats_stmt, SalesInvoice.branch_id))
    }
    day = shop_day(db)

    def named(ids: Collection[uuid.UUID], names: dict[uuid.UUID, str]) -> list[NamedOut]:
        return [NamedOut(id=i, name=names.get(i, "(deleted)")) for i in ids]

    return [
        OfferOut(
            id=o.id,
            name=o.name,
            name_bn=o.name_bn,
            rule=parse_rule(o.rule),
            applies_to=o.applies_to,
            items=named(o.item_ids, items),
            categories=named(o.category_ids, categories),
            branches=None if o.branch_ids is None else named(o.branch_ids, branches),
            starts_on=o.starts_on,
            ends_on=o.ends_on,
            allow_extra_discount=o.allow_extra_discount,
            for_price_groups=o.for_price_groups,
            status=_status(o, day),
            below_minimum_confirmed=o.below_minimum_confirmed_by is not None,
            created_by_name=users.get(o.created_by, ""),
            bill_count=stats.get(o.id, (0, ZERO))[0],
            saved_total=stats.get(o.id, (0, ZERO))[1],
        )
        for o in offers
    ]
