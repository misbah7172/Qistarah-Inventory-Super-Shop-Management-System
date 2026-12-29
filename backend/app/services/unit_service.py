"""Pack units of an item, and the money and quantities of a line typed in a pack unit.

Money rule: the total of a line is ``typed quantity x typed price``, rounded once. It is stored
on the line and never rebuilt from base quantity x base price, because the price of one piece of
a carton is rounded (1,000.00 / 12 = 83.3333). Stock value stays base quantity x base cost; the
bill posts the difference to Purchase Price Variance.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from sqlalchemy import ColumnElement, String, and_, cast, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.enums import (
    PurchaseOrderStatus,
    QuotationStatus,
    RecurringTemplateStatus,
    SalesInvoiceStatus,
    ShipmentStatus,
    StockAdjustmentStatus,
    StockCountStatus,
    StockTransferStatus,
    VendorBillStatus,
)
from app.domain.pricing import business_today
from app.models.barcode import Barcode
from app.models.batch import BatchBalance, StockBatchEntry
from app.models.bom import BomHeader, BomLine, FactoryModuleComposition
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, ItemUnit
from app.models.disassembly import DisassemblyRecovery
from app.models.inventory import InventoryBalance, StockMovement
from app.models.payables import PurchaseReturnLine, VendorBill, VendorBillLine
from app.models.price import ItemPrice
from app.models.purchasing import PurchaseOrder, PurchaseOrderItem, PurchaseOrderReceiptLine
from app.models.recurring import RecurringTemplate
from app.models.sales import (
    Quotation,
    QuotationLine,
    SalesInvoice,
    SalesInvoiceLine,
    SalesReturnLine,
)
from app.models.service_subscription import ServiceSubscription
from app.models.shipment import Shipment, ShipmentItem
from app.models.stock_adjustment import StockAdjustment, StockAdjustmentLine
from app.models.stock_count import StockCount, StockCountEntry, StockCountLine
from app.models.stock_rules import ItemBranchSetting
from app.models.transfer import StockTransfer, StockTransferLine, StockTransferReceiptLine
from app.schemas.units import (
    ItemUnitCreateRequest,
    ItemUnitUpdateRequest,
    UnitCostOut,
    UnitPriceOut,
    UnitQuantityIn,
    UnitQuantityOut,
)
from app.services.accounting_service import quantize_money
from app.services.audit_service import record_audit
from app.services.inventory_service import quantize_cost, validate_quantity_for_item

ENTRY_MODELS: tuple[type[Any], ...] = (
    PurchaseOrderItem,
    PurchaseOrderReceiptLine,
    VendorBillLine,
    PurchaseReturnLine,
    QuotationLine,
    SalesInvoiceLine,
    SalesReturnLine,
    StockTransferLine,
    StockTransferReceiptLine,
)
COLUMN_LIMIT = Decimal(10) ** 10  # numeric(14, 4)
ONE_STEP = Decimal("0.0001")
BALANCE_QUANTITIES = (
    InventoryBalance.quantity_on_hand,
    InventoryBalance.quantity_reserved,
    InventoryBalance.quantity_quarantined,
    InventoryBalance.quantity_in_transit,
)


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


# ------------------------------------------------------------------------ typed lines


@dataclass(frozen=True)
class Snapshot:
    """Pack unit of an existing line, used when a later document refers to that line."""

    unit_code: str
    factor: Decimal
    price: Decimal | None  # per pack


@dataclass(frozen=True)
class LineEntry:
    """A line ready to store. ``quantity`` and ``unit_price`` are per base unit; ``gross`` is
    the money of the whole line."""

    quantity: Decimal
    unit_price: Decimal
    gross: Decimal
    unit_code: str | None = None
    unit_factor: Decimal | None = None
    entered_quantity: Decimal | None = None
    entered_price: Decimal | None = None

    @property
    def snapshot(self) -> Snapshot | None:
        if self.unit_code is None or self.unit_factor is None:
            return None
        return Snapshot(self.unit_code, self.unit_factor, self.entered_price)

    def columns(
        self, price_column: Literal["entered_unit_price", "entered_unit_cost"] | None = None
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "entered_unit_code": self.unit_code,
            "unit_factor": self.unit_factor,
            "entered_quantity": self.entered_quantity,
        }
        if price_column is not None:
            out[price_column] = self.entered_price
        return out


def snapshot_of(line: Any) -> Snapshot | None:
    """Pack unit of a stored line; None when it was typed in the base unit."""
    if line is None or line.entered_unit_code is None:
        return None
    price = getattr(line, "entered_unit_price", None)
    if price is None:
        price = getattr(line, "entered_unit_cost", None)
    return Snapshot(line.entered_unit_code, line.unit_factor, price)


# (item, unit code, factor) -> pack unit of a saved draft line.
KeptUnits = dict[tuple[uuid.UUID, str, Decimal], Snapshot]


def kept_units(lines: Iterable[Any]) -> KeptUnits:
    """Pack units of the lines an edit replaces. A line sent back with the factor it was saved
    with keeps it, even when the item's unit was changed since."""
    kept: KeptUnits = {}
    for ln in lines:
        if ln.entered_unit_code is not None:
            unit = Snapshot(ln.entered_unit_code, ln.unit_factor, None)
            kept[(ln.item_id, unit.unit_code, unit.factor)] = unit
    return kept


def kept_unit(
    kept: KeptUnits, item_id: uuid.UUID, entry: UnitQuantityIn | None
) -> Snapshot | None:
    if entry is None or entry.unit_factor is None:
        return None
    return kept.get((item_id, entry.unit_code, entry.unit_factor))


def price_out(line: Any) -> UnitPriceOut | None:
    if line.entered_unit_code is None:
        return None
    return UnitPriceOut(
        unit_code=line.entered_unit_code,
        unit_factor=line.unit_factor,
        quantity=line.entered_quantity,
        unit_price=line.entered_unit_price,
    )


def cost_out(line: Any) -> UnitCostOut | None:
    if line.entered_unit_code is None:
        return None
    return UnitCostOut(
        unit_code=line.entered_unit_code,
        unit_factor=line.unit_factor,
        quantity=line.entered_quantity,
        unit_cost=line.entered_unit_cost,
    )


def quantity_out(line: Any) -> UnitQuantityOut | None:
    if line.entered_unit_code is None:
        return None
    return UnitQuantityOut(
        unit_code=line.entered_unit_code,
        unit_factor=line.unit_factor,
        quantity=line.entered_quantity,
    )


def usable_factor(item: InventoryItem, unit_code: str, unit: ItemUnit | None) -> Decimal:
    """Factor of a pack for a new line; ``unit``: the pack of the item with that code, if any."""
    if unit is None:
        raise ValidationDomainError(f"Item '{item.sku}' has no unit '{unit_code}'")
    if not unit.is_active:
        raise ValidationDomainError(f"Unit '{unit_code}' of '{item.sku}' is switched off")
    return unit.factor_to_base


def _factor(
    db: Session, item: InventoryItem, entry: UnitQuantityIn, sources: Sequence[Snapshot | None]
) -> Decimal:
    """Factor of the typed unit. A unit of the source line keeps the factor it was ordered or
    sold with, even when the item's unit was changed or switched off since."""
    factor = next(
        (s.factor for s in sources if s is not None and s.unit_code == entry.unit_code), None
    )
    if factor is None:
        unit = db.scalar(
            select(ItemUnit).where(
                ItemUnit.item_id == item.id, ItemUnit.unit_code == entry.unit_code
            )
        )
        factor = usable_factor(item, entry.unit_code, unit)
    if entry.unit_factor is not None and entry.unit_factor != factor:
        raise ConflictError(
            f"{entry.unit_code.capitalize()} is now {_plain(factor)} {item.unit_of_measure} "
            f"for '{item.sku}', check the line"
        )
    return factor


def assert_fits(*values: Decimal, what: str) -> None:
    """422 instead of a database overflow (also keeps ``quantize`` within its precision)."""
    if any(value >= COLUMN_LIMIT for value in values):
        raise ValidationDomainError(f"{what} is too large")


def hold_items(db: Session, item_ids: Iterable[uuid.UUID]) -> None:
    """Keep the items of a document from changing their base unit until it is committed.

    The lock the document's foreign keys take anyway, only earlier: before the units are read.
    It lets other documents and cost updates through, and waits only for ``lock_item``, whose
    holders lock one item and nothing that documents lock.
    """
    ids = sorted(set(item_ids), key=str)
    if ids:
        db.execute(
            select(InventoryItem.id)
            .where(InventoryItem.id.in_(ids))
            .order_by(InventoryItem.id)
            .with_for_update(read=True, key_share=True)
        ).all()


def hold_item(db: Session, item: InventoryItem) -> None:
    """``hold_items`` for one item, with its unit settings read again under the lock."""
    row = db.execute(
        select(
            InventoryItem.unit_of_measure,
            InventoryItem.whole_units_only,
            InventoryItem.is_serialized,
        )
        .where(InventoryItem.id == item.id)
        .with_for_update(read=True, key_share=True)
    ).one_or_none()
    if row is None:
        raise NotFoundError("Inventory item not found")
    if row.unit_of_measure != item.unit_of_measure:
        raise ConflictError(
            f"The base unit of '{item.sku}' was just changed to {row.unit_of_measure}; "
            "check the line"
        )
    set_committed_value(item, "whole_units_only", row.whole_units_only)
    set_committed_value(item, "is_serialized", row.is_serialized)


def resolve_quantity(
    db: Session,
    item: InventoryItem,
    *,
    quantity: Decimal | None,
    entry: UnitQuantityIn | None,
    sources: Sequence[Snapshot | None] = (),
) -> LineEntry:
    """Base quantity of a line without a price (transfers), or of one whose price needs the
    quantity first (returns). Checks the quantity against the item."""
    hold_item(db, item)
    is_pack = entry is not None and entry.unit_code != item.unit_of_measure.lower()
    factor = _factor(db, item, entry, sources) if entry is not None and is_pack else None
    return entered_line(item, quantity=quantity, entry=entry, factor=factor)


def entered_line(
    item: InventoryItem,
    *,
    quantity: Decimal | None,
    entry: UnitQuantityIn | None,
    factor: Decimal | None,
) -> LineEntry:
    """``resolve_quantity`` without the database: the caller holds the item and looked up the
    ``factor`` of the typed pack (None = the base unit)."""
    if entry is None:
        if quantity is None:
            raise ValidationDomainError("Quantity is required")
        assert_fits(quantity, what=f"The quantity of '{item.sku}'")
        validate_quantity_for_item(item, quantity)
        return LineEntry(quantity, Decimal("0"), Decimal("0"))
    if factor is None:
        if entry.unit_factor not in (None, Decimal("1")):
            raise ConflictError(f"'{entry.unit_code}' is the base unit of '{item.sku}'")
        validate_quantity_for_item(item, entry.quantity)
        return LineEntry(entry.quantity, Decimal("0"), Decimal("0"))

    base = entry.quantity * factor
    typed = f"{_plain(entry.quantity)} {entry.unit_code}"
    if base != quantize_cost(base):
        raise ValidationDomainError(
            f"{typed} of '{item.sku}' is {_plain(base)} {item.unit_of_measure}: "
            "use at most 4 decimals"
        )
    base = quantize_cost(base)
    if base >= COLUMN_LIMIT:
        raise ValidationDomainError(f"{typed} of '{item.sku}' is too many")
    if (item.whole_units_only or item.is_serialized) and base != base.to_integral_value():
        raise ValidationDomainError(
            f"{typed} of '{item.sku}' is {_plain(base)} {item.unit_of_measure}: "
            "it must be a whole number"
        )
    return LineEntry(
        base,
        Decimal("0"),
        Decimal("0"),
        unit_code=entry.unit_code,
        unit_factor=factor,
        entered_quantity=quantize_cost(entry.quantity),
    )


def with_price(
    line: LineEntry,
    price: Decimal | None,
    *,
    default_base_price: Decimal,
    sources: Sequence[Snapshot | None] = (),
) -> LineEntry:
    """Add the price typed for ``line``'s unit, or the default.

    A line in the same pack family as its source takes the source's price (half a carton of
    1,000.00 is 500.00), and always the given base price.
    """
    if price is not None:
        assert_fits(price, what="The price")
    if line.unit_factor is None:
        base_price = quantize_cost(price if price is not None else default_base_price)
        gross = quantize_money(line.quantity * base_price)
        assert_fits(base_price, gross, what="The price or the line total")
        return LineEntry(line.quantity, base_price, gross)
    assert line.entered_quantity is not None
    if price is None:
        base_price = quantize_cost(default_base_price)
        source = next((s for s in sources if s is not None and s.price is not None), None)
        if source is not None and source.price is not None and (
            quantize_cost(source.price / source.factor) == base_price
        ):
            typed = quantize_cost(source.price * line.unit_factor / source.factor)
        else:
            typed = quantize_cost(base_price * line.unit_factor)
    else:
        typed = quantize_cost(price)
        base_price = quantize_cost(typed / line.unit_factor)
    gross = quantize_money(line.entered_quantity * typed)
    assert_fits(base_price, typed, gross, what="The price or the line total")
    return LineEntry(
        line.quantity,
        base_price,
        gross,
        unit_code=line.unit_code,
        unit_factor=line.unit_factor,
        entered_quantity=line.entered_quantity,
        entered_price=typed,
    )


def _loses_price(price: Decimal, factor: Decimal) -> bool:
    """Whether the rounded price per base unit is more than 1% off the pack price."""
    return abs(quantize_cost(price / factor) * factor - price) > price / 100


def assert_cost_survives(
    item: InventoryItem, line: LineEntry, sources: Sequence[Snapshot | None] = ()
) -> None:
    """Refuse a pack price whose cost per base unit is lost in rounding: 1,000 pcs for 0.04
    would come into stock at 0.

    Only for prices typed now. A line of an order or receipt that already has such a price can
    still be received and billed; refusing it there would strand the order.
    """
    if line.unit_factor is None or line.entered_price is None:
        return
    if any(s is not None and s.price is not None and _loses_price(s.price, s.factor)
           for s in sources):
        return
    if _loses_price(line.entered_price, line.unit_factor):
        base = item.unit_of_measure
        raise ValidationDomainError(
            f"{_plain(line.entered_price)} per {line.unit_code} of '{item.sku}' is too low for "
            f"{_plain(line.unit_factor)} {base}: the cost of one {base} is kept with 4 decimals "
            f"and would be {_plain(line.unit_price)}. Use an item with a larger base unit"
        )


def resolve_entry(
    db: Session,
    item: InventoryItem,
    *,
    quantity: Decimal | None,
    price: Decimal | None,
    entry: UnitQuantityIn | None,
    default_base_price: Decimal = Decimal("0"),
    sources: Sequence[Snapshot | None] = (),
    is_purchase: bool = False,
) -> LineEntry:
    """Turn a request line (base fields or ``entry``) into what is stored. ``is_purchase``: the
    price becomes a stock cost."""
    line = resolve_quantity(db, item, quantity=quantity, entry=entry, sources=sources)
    typed_price = entry.price if entry is not None else price
    priced = with_price(
        line, typed_price, default_base_price=default_base_price, sources=sources
    )
    if is_purchase and typed_price is not None:
        assert_cost_survives(item, priced, sources)
    return priced


def value_of_part(
    *, total: Decimal, quantity: Decimal, part: Decimal, unit_price: Decimal, is_pack: bool
) -> Decimal:
    """Money of ``part`` of a line. Base-unit lines use part x unit price; for pack lines that
    would lose the rounding of the unit price, so they take their share of the total."""
    if part == quantity:
        return total
    if is_pack:
        return quantize_money(total * part / quantity)
    return quantize_money(part * unit_price)


@dataclass(frozen=True)
class ReturnedPart:
    """An earlier return of a line that is still posted."""

    quantity: Decimal
    credit: Decimal
    price_typed: bool


def return_credit(
    *,
    total: Decimal,
    quantity: Decimal,
    returned_before: Decimal,
    returning: Decimal,
    earlier: Sequence[ReturnedPart],
) -> Decimal:
    """Credit for returning part of a line at the price it was sold or billed for.

    The difference of two rounded running totals, and for the last part exactly what is left of
    the line total. So the credits still posted always add up to the total, whatever was
    reversed and returned again in between. A return with a typed price counts as its share:
    a lower price agreed for one piece is not given back with the last one.
    """

    def share(part: Decimal) -> Decimal:
        return quantize_money(total * part / quantity)

    given = sum((share(p.quantity) if p.price_typed else p.credit for p in earlier), Decimal("0"))
    rest = max(total - given, Decimal("0"))
    after = returned_before + returning
    if after >= quantity:
        return rest
    return min(share(after) - share(returned_before), rest)


def is_typed_credit(
    credit: Decimal, *, total: Decimal, quantity: Decimal, returning: Decimal
) -> bool:
    """Whether a credit is another price, and not only the rounding of the unit price."""
    share = total * returning / quantity
    return abs(credit - share) > ONE_STEP / 2 * returning + ONE_STEP


# ----------------------------------------------------------------------- item units


def lock_item(db: Session, item_id: uuid.UUID) -> InventoryItem:
    """Lock an item row. Waits for unfinished documents that use the item (their foreign keys
    hold a key-share lock), so the usage checks below see them."""
    item = db.scalar(
        select(InventoryItem)
        .where(InventoryItem.id == item_id)
        .with_for_update(of=InventoryItem)
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise NotFoundError("Inventory item not found")
    return item


def list_item_units(db: Session, item_id: uuid.UUID) -> list[ItemUnit]:
    if db.get(InventoryItem, item_id) is None:
        raise NotFoundError("Inventory item not found")
    return list(
        db.scalars(
            select(ItemUnit).where(ItemUnit.item_id == item_id).order_by(ItemUnit.unit_code)
        ).all()
    )


def units_of_items(db: Session, item_ids: Sequence[uuid.UUID]) -> list[ItemUnit]:
    return list(
        db.scalars(
            select(ItemUnit)
            .where(ItemUnit.item_id.in_(item_ids))
            .order_by(ItemUnit.item_id, ItemUnit.unit_code)
        ).all()
    )


def _unit_details(item: InventoryItem, unit: ItemUnit) -> dict[str, Any]:
    return {
        "sku": item.sku,
        "unit": unit.unit_code,
        "factor_to_base": _plain(unit.factor_to_base),
        "is_purchase_default": unit.is_purchase_default,
        "is_sale_default": unit.is_sale_default,
        "is_active": unit.is_active,
    }


def _assert_factor(item: InventoryItem, factor: Decimal) -> None:
    if factor == Decimal("1"):
        raise ValidationDomainError(
            f"A pack unit cannot be 1 {item.unit_of_measure}: that is the base unit"
        )


def _clear_other_defaults(
    db: Session, item_id: uuid.UUID, *, keep: uuid.UUID | None, purchase: bool, sale: bool
) -> None:
    """At most one default per item and use; flushed first for the unique indexes."""
    for other in list_item_units(db, item_id):
        if other.id == keep:
            continue
        if purchase:
            other.is_purchase_default = False
        if sale:
            other.is_sale_default = False
    db.flush()


def add_item_units(
    db: Session,
    units: Sequence[tuple[InventoryItem, ItemUnitCreateRequest]],
    *,
    actor_id: uuid.UUID,
) -> list[ItemUnit]:
    """Insert and audit checked packs of locked items (import). The caller made sure that no
    other pack of the item has the same code or default, and commits."""
    added = [
        ItemUnit(
            id=uuid.uuid4(), item_id=item.id, created_by=actor_id, is_active=True,
            **payload.model_dump(),
        )
        for item, payload in units
    ]
    db.add_all(added)
    db.flush()
    for (item, _payload), unit in zip(units, added, strict=True):
        record_audit(
            db,
            actor_id=actor_id,
            action="item_unit.create",
            entity_type="inventory_item",
            entity_id=str(item.id),
            details=_unit_details(item, unit),
        )
    return added


def create_item_unit(
    db: Session, item_id: uuid.UUID, payload: ItemUnitCreateRequest, *, actor_id: uuid.UUID
) -> ItemUnit:
    item = lock_item(db, item_id)
    if payload.unit_code == item.unit_of_measure.strip().lower():
        raise ValidationDomainError(f"'{payload.unit_code}' is already the base unit of this item")
    _assert_factor(item, payload.factor_to_base)
    units = list_item_units(db, item_id)
    existing = next((u for u in units if u.unit_code == payload.unit_code), None)
    if existing is not None:
        state = "" if existing.is_active else " (switched off)"
        raise ConflictError(f"'{item.sku}' already has a unit '{payload.unit_code}'{state}")
    _clear_other_defaults(
        db,
        item_id,
        keep=None,
        purchase=payload.is_purchase_default,
        sale=payload.is_sale_default,
    )
    unit = ItemUnit(item_id=item_id, created_by=actor_id, **payload.model_dump())
    unit.is_active = True
    db.add(unit)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="item_unit.create",
        entity_type="inventory_item",
        entity_id=str(item_id),
        details=_unit_details(item, unit),
    )
    db.commit()
    db.expire(item, ["units"])
    return unit


def _get_unit(db: Session, item_id: uuid.UUID, unit_id: uuid.UUID) -> ItemUnit:
    unit = db.scalar(
        select(ItemUnit)
        .where(ItemUnit.id == unit_id, ItemUnit.item_id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if unit is None:
        raise NotFoundError("Unit not found")
    return unit


def _has_own_price(db: Session, unit_id: uuid.UUID) -> bool:
    """A price of the pack in effect today or later, in any group or branch. It would silently be
    the price of another number of pieces."""
    today = business_today()
    latest = (
        select(ItemPrice.price, ItemPrice.effective_from)
        .where(ItemPrice.item_unit_id == unit_id, ItemPrice.effective_from <= today)
        .distinct(ItemPrice.tier_id, ItemPrice.branch_id)
        .order_by(ItemPrice.tier_id, ItemPrice.branch_id, ItemPrice.effective_from.desc())
        .subquery()
    )
    coming = select(ItemPrice.id).where(
        ItemPrice.item_unit_id == unit_id,
        ItemPrice.effective_from > today,
        ItemPrice.price.is_not(None),
    )
    return bool(
        db.scalar(select(func.count()).select_from(latest).where(latest.c.price.is_not(None)))
        or db.scalar(coming.limit(1))
    )


def _assert_no_barcode(db: Session, item: InventoryItem, unit: ItemUnit, instead: str) -> None:
    """Packs with a printed code keep their size: a scan of the old carton must not mean another
    number of pieces."""
    codes = db.scalars(
        select(Barcode.barcode_value)
        .where(Barcode.item_unit_id == unit.id)
        .order_by(Barcode.barcode_value)
    ).all()
    if codes:
        more = f" and {len(codes) - 5} more" if len(codes) > 5 else ""
        raise ConflictError(
            f"{unit.unit_code.capitalize()} of '{item.sku}' has barcodes "
            f"({', '.join(codes[:5])}{more}). {instead}"
        )


def update_item_unit(
    db: Session,
    item_id: uuid.UUID,
    unit_id: uuid.UUID,
    payload: ItemUnitUpdateRequest,
    *,
    actor_id: uuid.UUID,
) -> ItemUnit:
    """Change a pack unit. A new factor is used by new lines only: existing lines, open orders
    and drafts keep the factor they were entered with."""
    item = lock_item(db, item_id)
    unit = _get_unit(db, item_id, unit_id)
    if payload.expected_factor not in (None, unit.factor_to_base):
        raise ConflictError(
            f"{unit.unit_code.capitalize()} of '{item.sku}' was changed to "
            f"{_plain(unit.factor_to_base)} {item.unit_of_measure} in the meantime; "
            "open the item again"
        )
    before = _unit_details(item, unit)
    if payload.factor_to_base is not None:
        _assert_factor(item, payload.factor_to_base)
        if payload.factor_to_base != unit.factor_to_base and _has_own_price(db, unit.id):
            raise ConflictError(
                f"{unit.unit_code.capitalize()} has its own price. End that price first, then "
                "change the pack size."
            )
        if payload.factor_to_base != unit.factor_to_base:
            _assert_no_barcode(
                db, item, unit, "Add the new size as a new unit with its own barcode"
            )
        unit.factor_to_base = payload.factor_to_base
    if payload.is_active is not None:
        unit.is_active = payload.is_active
    if not unit.is_active:
        if payload.is_purchase_default or payload.is_sale_default:
            raise ValidationDomainError("A unit that is switched off cannot be a default")
        unit.is_purchase_default = unit.is_sale_default = False
    if payload.is_purchase_default or payload.is_sale_default:
        _clear_other_defaults(
            db,
            item_id,
            keep=unit.id,
            purchase=bool(payload.is_purchase_default),
            sale=bool(payload.is_sale_default),
        )
    if payload.is_purchase_default is not None:
        unit.is_purchase_default = payload.is_purchase_default
    if payload.is_sale_default is not None:
        unit.is_sale_default = payload.is_sale_default
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="item_unit.update",
        entity_type="inventory_item",
        entity_id=str(item_id),
        details={"before": before, "after": _unit_details(item, unit)},
    )
    db.commit()
    return unit


def _recurring_uses(item_id: uuid.UUID, unit_code: str | None = None) -> ColumnElement[bool]:
    """Recurring templates keep their lines as JSON."""
    line: dict[str, Any] = {"item_id": str(item_id)}
    if unit_code is not None:
        line["entry"] = {"unit_code": unit_code}
    return RecurringTemplate.payload.contains({"lines": [line]})


def delete_item_unit(
    db: Session, item_id: uuid.UUID, unit_id: uuid.UUID, *, actor_id: uuid.UUID
) -> None:
    item = lock_item(db, item_id)
    unit = _get_unit(db, item_id, unit_id)
    used = any(
        db.scalar(
            select(model.id)
            .where(model.item_id == item_id, model.entered_unit_code == unit.unit_code)
            .limit(1)
        )
        for model in ENTRY_MODELS
    ) or db.scalar(
        select(RecurringTemplate.id).where(_recurring_uses(item_id, unit.unit_code)).limit(1)
    )
    if db.scalar(select(ItemPrice.id).where(ItemPrice.item_unit_id == unit.id).limit(1)):
        raise ConflictError(
            f"Unit '{unit.unit_code}' of '{item.sku}' has its own prices; switch it off instead"
        )
    if used:
        raise ConflictError(
            f"Unit '{unit.unit_code}' of '{item.sku}' is used on documents; "
            "switch it off instead"
        )
    _assert_no_barcode(db, item, unit, "Delete them first, or switch the unit off")
    details = _unit_details(item, unit)
    db.delete(unit)
    record_audit(
        db,
        actor_id=actor_id,
        action="item_unit.delete",
        entity_type="inventory_item",
        entity_id=str(item_id),
        details=details,
    )
    db.commit()
    db.expire(item, ["units"])


def assert_base_unit_can_change(db: Session, item: InventoryItem) -> None:
    """Quantities, costs and prices are stored per base unit, so renaming it would change what
    every one of them means."""
    checks: list[tuple[str, type[Any], ColumnElement[bool]]] = [
        ("stock movements", StockMovement, StockMovement.item_id == item.id),
        (
            "stock",
            InventoryBalance,
            and_(
                InventoryBalance.item_id == item.id, or_(*(q != 0 for q in BALANCE_QUANTITIES))
            ),
        ),
        *(("documents", model, model.item_id == item.id) for model in ENTRY_MODELS),
        ("documents", ShipmentItem, ShipmentItem.item_id == item.id),
        ("stock adjustments", StockAdjustmentLine, StockAdjustmentLine.item_id == item.id),
        ("stock takes", StockCountEntry, StockCountEntry.item_id == item.id),
        (
            "disassembly records",
            DisassemblyRecovery,
            DisassemblyRecovery.recovered_item_id == item.id,
        ),
        ("subscriptions", ServiceSubscription, ServiceSubscription.service_item_id == item.id),
        ("recurring templates", RecurringTemplate, _recurring_uses(item.id)),
        ("a BOM", BomHeader, BomHeader.output_item_id == item.id),
        ("a BOM", BomLine, BomLine.child_item_id == item.id),
        (
            "a BOM",
            FactoryModuleComposition,
            or_(
                FactoryModuleComposition.factory_module_item_id == item.id,
                FactoryModuleComposition.component_item_id == item.id,
            ),
        ),
        ("pack units", ItemUnit, ItemUnit.item_id == item.id),
        ("prices", ItemPrice, ItemPrice.item_id == item.id),
        ("branch reorder levels", ItemBranchSetting, ItemBranchSetting.item_id == item.id),
        # The code on the product keeps meaning one of what it was put on.
        ("a barcode", Barcode, Barcode.item_id == item.id),
    ]
    for label, model, condition in checks:
        if db.scalar(select(cast(model.id, String)).where(condition).limit(1)) is not None:
            raise ConflictError(
                f"The base unit of '{item.sku}' cannot change any more: the item has {label}. "
                "Make a new item instead."
            )


def _open_fractions(db: Session, item_id: uuid.UUID) -> list[str]:
    """Numbers of open and draft documents with a part of a base unit of the item."""
    po_open = PurchaseOrderItem.quantity_ordered - PurchaseOrderItem.quantity_received
    on_the_way = (
        StockTransferLine.quantity_dispatched
        - StockTransferLine.quantity_received
        - StockTransferLine.quantity_shortfall
    )
    drafts: list[tuple[Any, type[Any], Any, Any, tuple[StrEnum, ...]]] = [
        (
            PurchaseOrder.po_number,
            PurchaseOrderItem,
            PurchaseOrderItem.purchase_order_id == PurchaseOrder.id,
            and_(po_open > 0, po_open % 1 != 0),
            (
                PurchaseOrderStatus.DRAFT,
                PurchaseOrderStatus.ORDERED,
                PurchaseOrderStatus.PARTIALLY_RECEIVED,
            ),
        ),
        (
            VendorBill.bill_number,
            VendorBillLine,
            VendorBillLine.bill_id == VendorBill.id,
            VendorBillLine.quantity % 1 != 0,
            (VendorBillStatus.DRAFT,),
        ),
        (
            Quotation.quotation_number,
            QuotationLine,
            QuotationLine.quotation_id == Quotation.id,
            QuotationLine.quantity % 1 != 0,
            (QuotationStatus.DRAFT, QuotationStatus.SENT, QuotationStatus.ACCEPTED),
        ),
        (
            SalesInvoice.invoice_number,
            SalesInvoiceLine,
            SalesInvoiceLine.invoice_id == SalesInvoice.id,
            SalesInvoiceLine.quantity % 1 != 0,
            (SalesInvoiceStatus.DRAFT,),
        ),
        (
            StockTransfer.transfer_number,
            StockTransferLine,
            StockTransferLine.transfer_id == StockTransfer.id,
            StockTransferLine.quantity_requested % 1 != 0,
            (StockTransferStatus.DRAFT,),
        ),
        (
            StockTransfer.transfer_number,
            StockTransferLine,
            StockTransferLine.transfer_id == StockTransfer.id,
            on_the_way % 1 != 0,
            (StockTransferStatus.IN_TRANSIT, StockTransferStatus.PARTIALLY_RECEIVED),
        ),
        (
            StockAdjustment.reference_code,
            StockAdjustmentLine,
            StockAdjustmentLine.adjustment_id == StockAdjustment.id,
            StockAdjustmentLine.quantity % 1 != 0,
            (StockAdjustmentStatus.PENDING,),
        ),
        (
            StockCount.number,
            StockCountLine,
            StockCountLine.count_id == StockCount.id,
            StockCountLine.counted_qty % 1 != 0,
            (StockCountStatus.COUNTING, StockCountStatus.SUBMITTED),
        ),
        (
            Shipment.shipment_code,
            ShipmentItem,
            ShipmentItem.shipment_id == Shipment.id,
            ShipmentItem.quantity % 1 != 0,
            (ShipmentStatus.DRAFT,),
        ),
    ]
    names: set[str] = set()
    for number, line, link, is_fraction, statuses in drafts:
        header = number.class_
        names.update(
            db.scalars(
                select(number)
                .join(line, link)
                .where(
                    line.item_id == item_id,
                    is_fraction,
                    header.status.in_([s.value for s in statuses]),
                )
            )
        )
    for template in db.scalars(
        select(RecurringTemplate).where(
            _recurring_uses(item_id),
            RecurringTemplate.status != RecurringTemplateStatus.ENDED.value,
        )
    ):
        units = {u.unit_code: u.factor_to_base for u in units_of_items(db, [item_id])}
        for line in template.payload["lines"]:
            if line.get("item_id") != str(item_id):
                continue
            entry = line.get("entry")
            quantity = Decimal(str(entry["quantity"] if entry else line["quantity"]))
            if entry:
                quantity *= units.get(entry["unit_code"], Decimal("1"))
            if quantity % 1 != 0:
                names.add(f"template '{template.name}'")
    return sorted(names)


def assert_can_be_whole(db: Session, item: InventoryItem) -> None:
    """Before an item takes only whole units: nothing open may need a part of one."""
    names = _open_fractions(db, item.id)
    if names:
        more = f" and {len(names) - 5} more" if len(names) > 5 else ""
        raise ConflictError(
            f"'{item.sku}' has part units on {', '.join(names[:5])}{more}; "
            "finish or change these first"
        )
    if db.scalar(
        select(InventoryBalance.id)
        .where(InventoryBalance.item_id == item.id, or_(*(q % 1 != 0 for q in BALANCE_QUANTITIES)))
        .limit(1)
    ):
        raise ConflictError(
            f"'{item.sku}' has stock that is not a whole number; adjust the stock first"
        )
    # 0.5 + 0.5 is a whole total. Goods on the way count too: they arrive in the same batches.
    on_the_way = (
        select(StockTransferLine.dispatch_movement_id)
        .join(StockTransfer, StockTransfer.id == StockTransferLine.transfer_id)
        .where(
            StockTransferLine.item_id == item.id,
            StockTransfer.status.in_(
                [
                    StockTransferStatus.IN_TRANSIT.value,
                    StockTransferStatus.PARTIALLY_RECEIVED.value,
                ]
            ),
        )
    )
    if db.scalar(
        select(BatchBalance.batch_id)
        .where(BatchBalance.item_id == item.id, BatchBalance.quantity % 1 != 0)
        .limit(1)
    ) or db.scalar(
        select(StockBatchEntry.id)
        .where(
            StockBatchEntry.stock_movement_id.in_(on_the_way),
            StockBatchEntry.quantity_delta % 1 != 0,
        )
        .limit(1)
    ):
        raise ConflictError(
            f"'{item.sku}' has a batch that is not a whole number; move stock between its "
            "batches first"
        )
    branch = db.scalar(
        select(Branch.code)
        .join(ItemBranchSetting, ItemBranchSetting.branch_id == Branch.id)
        .where(
            ItemBranchSetting.item_id == item.id,
            or_(
                *(
                    level % 1 != 0
                    for level in (
                        ItemBranchSetting.reorder_level,
                        ItemBranchSetting.reorder_qty,
                        ItemBranchSetting.max_level,
                    )
                )
            ),
        )
        .order_by(Branch.code)
        .limit(1)
    )
    if branch is not None:
        raise ConflictError(
            f"'{item.sku}' has a reorder level in branch {branch} that is not a whole number; "
            "change it first"
        )
