"""Item variants: create many items that differ only in size / colour / material.

Every variant is an ordinary item with its own SKU, stock and cost. A variant group only links
them and remembers the option values. Creating variants writes no stock, barcode or journal.
"""

import itertools
import math
import uuid
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.enums import SIMPLE_PRODUCT_TYPES, ItemStatus, NegativeStockPolicy, VariantAxis
from app.domain.text import clean_text, match_key
from app.models.catalogue import InventoryItem, ItemUnit, ItemVariantGroup
from app.schemas.catalogue import (
    MAX_NEW_VARIANTS,
    VariantAxisInput,
    VariantGenerateOut,
    VariantGenerateRequest,
    VariantGroupAxis,
    VariantGroupOut,
    VariantGroupUpdateRequest,
    VariantMemberRequest,
    VariantPreviewOut,
    VariantPreviewRequest,
    VariantPreviewRow,
    VariantRowInput,
)
from app.services.audit_service import record_audit
from app.services.catalogue_service import assert_skus_not_barcodes, lock_skus, to_item_out
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import quantize_cost
from app.services.price_list_service import add_first_prices, copy_central_prices

IDEMPOTENCY_SCOPE = "item_variant_generate"
SKU_MAX = 64
NAME_MAX = 160
CODE_MAX = 8
AXIS_LETTER = {VariantAxis.SIZE: "S", VariantAxis.COLOUR: "C", VariantAxis.MATERIAL: "M"}
# Free-text specification keys that say the same thing as an option.
SPEC_KEYS = {
    VariantAxis.SIZE: {"size"},
    VariantAxis.COLOUR: {"colour", "color"},
    VariantAxis.MATERIAL: {"material"},
}

# Option values per axis, in display order.
AxisValues = dict[VariantAxis, list[str]]
Combination = dict[VariantAxis, str]


def _combination_key(attributes: Mapping[VariantAxis, str]) -> frozenset[tuple[str, str]]:
    return frozenset((axis.value, match_key(value)) for axis, value in attributes.items())


def _label(attributes: Mapping[VariantAxis, str]) -> str:
    return " / ".join(attributes.values())


def _group_axes(group: ItemVariantGroup) -> AxisValues:
    return {VariantAxis(a["key"]): list(a["values"]) for a in group.attributes}


def _to_json(axes: AxisValues) -> list[dict[str, Any]]:
    return [{"key": axis.value, "values": values} for axis, values in axes.items()]


def _stored(attributes: Mapping[VariantAxis, str]) -> dict[str, str]:
    return {axis.value: value for axis, value in attributes.items()}


def _item_combination(item: InventoryItem) -> Combination:
    return {VariantAxis(k): v for k, v in (item.variant_attributes or {}).items()}


def _axes_from_input(axes: Sequence[VariantAxisInput]) -> AxisValues:
    result: AxisValues = {}
    for axis in axes:
        if axis.key in result:
            raise ValidationDomainError(f"Option '{axis.key.value}' is listed twice")
        seen: set[str] = set()
        for value in axis.values:
            key = match_key(value)
            if key in seen:
                raise ValidationDomainError(f"'{value}' is listed twice for {axis.key.value}")
            seen.add(key)
        result[axis.key] = list(axis.values)
    return result


def _assert_same_axes(expected: AxisValues, given: Mapping[VariantAxis, Any], what: str) -> None:
    if set(expected) != set(given):
        names = ", ".join(axis.value for axis in expected)
        raise ValidationDomainError(f"{what} must use exactly these options: {names}")


def _canonical(axes: AxisValues, attributes: Mapping[VariantAxis, str]) -> Combination:
    """Attributes in axis order, using the spelling the axes already have.

    A value the axes do not know yet is appended to them.
    """
    result: Combination = {}
    for axis, values in axes.items():
        value = attributes[axis]
        known = next((v for v in values if match_key(v) == match_key(value)), None)
        if known is None:
            values.append(value)
        result[axis] = known or value
    return result


def _lock_item(db: Session, item_id: uuid.UUID) -> InventoryItem:
    item = db.scalar(
        select(InventoryItem)
        .where(InventoryItem.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise NotFoundError("Inventory item not found")
    return item


def _lock_group(db: Session, group_id: uuid.UUID) -> ItemVariantGroup:
    group = db.scalar(
        select(ItemVariantGroup)
        .where(ItemVariantGroup.id == group_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if group is None:
        raise NotFoundError("Variant group not found")
    return group


def _members(db: Session, group_id: uuid.UUID) -> list[InventoryItem]:
    return list(
        db.scalars(
            select(InventoryItem)
            .where(InventoryItem.variant_group_id == group_id)
            .options(selectinload(InventoryItem.units))
            .order_by(InventoryItem.name, InventoryItem.id)
        ).all()
    )


def _assert_can_have_variants(item: InventoryItem) -> None:
    if item.item_type not in SIMPLE_PRODUCT_TYPES:
        raise ValidationDomainError(f"Item '{item.sku}' is not a product that can have variants")
    if item.status == ItemStatus.ARCHIVED.value:
        raise ValidationDomainError(f"Item '{item.sku}' is archived")


def _code(axis: VariantAxis, value: str, position: int) -> str:
    """SKU part for a value: "24 cm" -> "24CM"; no Latin letters (Bangla) -> "S1"."""
    ascii_part = "".join(ch for ch in value if ch.isascii() and ch.isalnum()).upper()
    return ascii_part[:CODE_MAX] or f"{AXIS_LETTER[axis]}{position}"


def _codes(axes: AxisValues, attributes: Combination) -> str:
    return "".join(
        f"-{_code(axis, value, axes[axis].index(value) + 1)}"
        for axis, value in attributes.items()
    )


def _default_prefix(source: InventoryItem, axes: AxisValues) -> str:
    """The source SKU, without its own option codes when it already is a variant."""
    sku = source.sku
    if source.variant_attributes:
        suffix = _codes(axes, _canonical(axes, _item_combination(source)))
        if len(sku) > len(suffix) and sku.upper().endswith(suffix):
            return sku[: -len(suffix)]
    return sku


def _propose_sku(prefix: str, codes: str, taken: set[str]) -> str:
    for number in itertools.count(1):
        suffix = codes if number == 1 else f"{codes}-{number}"
        sku = f"{prefix[: SKU_MAX - len(suffix)].rstrip('- ')}{suffix}".lstrip("-")
        if sku.lower() not in taken:
            return sku
    raise AssertionError("unreachable")


def preview_variants(
    db: Session, item_id: uuid.UUID, payload: VariantPreviewRequest
) -> VariantPreviewOut:
    """Proposed SKU and name for every option combination. Writes nothing."""
    source = db.get(InventoryItem, item_id)
    if source is None:
        raise NotFoundError("Inventory item not found")
    _assert_can_have_variants(source)
    requested = _axes_from_input(payload.axes)
    if math.prod(len(values) for values in requested.values()) > 10 * MAX_NEW_VARIANTS:
        raise ValidationDomainError("Too many combinations; choose fewer options")

    base_name = source.name
    members: list[InventoryItem] = []
    axes = requested
    if source.variant_group_id is not None:
        group = db.get(ItemVariantGroup, source.variant_group_id)
        assert group is not None  # foreign key
        axes = _group_axes(group)
        _assert_same_axes(axes, requested, "This item's variants")
        base_name = group.name
        members = _members(db, group.id)
    existing = {_combination_key(_item_combination(m)): m for m in members}
    # Fixes the order and spelling: known values first, new ones after them.
    chosen: AxisValues = {
        axis: [_canonical({axis: axes[axis]}, {axis: v})[axis] for v in requested[axis]]
        for axis in axes
    }
    if source.variant_group_id is None and payload.source_attributes is not None:
        _assert_same_axes(axes, payload.source_attributes, "'source_attributes'")
        existing[_combination_key(payload.source_attributes)] = source

    prefix = clean_text(payload.sku_prefix or "") or _default_prefix(source, axes)
    if any(ord(ch) < 32 for ch in prefix):
        raise ValidationDomainError("SKU prefix cannot contain control characters")
    taken: set[str] = set(
        db.scalars(
            select(func.lower(InventoryItem.sku)).where(
                func.lower(InventoryItem.sku).startswith(prefix[:24].lower(), autoescape=True)
            )
        ).all()
    )
    rows: list[VariantPreviewRow] = []
    for values in itertools.product(*chosen.values()):
        attributes = dict(zip(chosen, values, strict=True))
        found = existing.get(_combination_key(attributes))
        if found is not None:
            sku, name = found.sku, found.name
        else:
            sku = _propose_sku(prefix, _codes(axes, attributes), taken)
            taken.add(sku.lower())
            label = f" - {_label(attributes)}"
            name = f"{base_name[: NAME_MAX - len(label)]}{label}"
        rows.append(
            VariantPreviewRow(
                attributes=attributes,
                sku=sku,
                name=name,
                exists=found is not None,
                existing_item_id=found.id if found is not None else None,
            )
        )
    new_count = sum(not row.exists for row in rows)
    if new_count > MAX_NEW_VARIANTS:
        raise ValidationDomainError(
            f"This would make {new_count} new items; the limit is {MAX_NEW_VARIANTS} at a time. "
            "Choose fewer options."
        )
    return VariantPreviewOut(rows=rows, new_count=new_count)


def _clone_item(
    source: InventoryItem,
    row: VariantRowInput,
    *,
    group_id: uuid.UUID,
    attributes: Combination,
    actor_id: uuid.UUID,
) -> InventoryItem:
    """New item copied from ``source``. Later slices add their copied fields here.

    Not copied: part number, barcodes, scale code, stock, serials, BOM, status and the unit cost
    (starts at 0 unless given: a copied cost would look right without being right).
    """
    axis_specs = set().union(*(SPEC_KEYS[axis] for axis in attributes))
    return InventoryItem(
        sku=row.sku,
        name=row.name.strip(),
        name_bn=row.name_bn,
        item_type=source.item_type,
        category_id=source.category_id,
        inventory_account_id=source.inventory_account_id,
        sales_account_id=source.sales_account_id,
        cogs_account_id=source.cogs_account_id,
        expense_account_id=source.expense_account_id,
        description=source.description,
        brand_id=source.brand_id,
        supplier=source.supplier,
        unit_of_measure=source.unit_of_measure,
        whole_units_only=source.whole_units_only,
        units=[
            ItemUnit(
                unit_code=unit.unit_code,
                factor_to_base=unit.factor_to_base,
                is_purchase_default=unit.is_purchase_default,
                is_sale_default=unit.is_sale_default,
                is_active=True,
                created_by=actor_id,
            )
            for unit in source.units
            if unit.is_active
        ],
        min_stock_threshold=source.min_stock_threshold,
        unit_cost=quantize_cost(row.unit_cost or Decimal("0")),
        hs_code=source.hs_code,
        vat_rate=source.vat_rate,
        is_serialized=source.is_serialized,
        track_batch=source.track_batch,
        track_expiry=source.track_expiry,
        # A stricter rule is copied; permission to go below zero is given per item.
        negative_stock_policy=(
            NegativeStockPolicy.BLOCK.value
            if source.negative_stock_policy == NegativeStockPolicy.BLOCK.value
            else NegativeStockPolicy.INHERIT.value
        ),
        attributes={
            k: v for k, v in source.attributes.items() if k.strip().lower() not in axis_specs
        },
        status=ItemStatus.ACTIVE.value,
        image_id=source.image_id,
        variant_group_id=group_id,
        variant_attributes=_stored(attributes),
        notes=source.notes,
    )


def _assert_skus_free(db: Session, rows: Sequence[VariantRowInput]) -> None:
    wanted: set[str] = set()
    for row in rows:
        if row.sku.lower() in wanted:
            raise ConflictError(f"SKU '{row.sku}' is used twice in this list")
        wanted.add(row.sku.lower())
    taken = db.scalar(
        select(InventoryItem.sku)
        .where(func.lower(InventoryItem.sku).in_(wanted))
        .order_by(InventoryItem.sku)
        .limit(1)
    )
    if taken is not None:
        raise ConflictError(f"Item SKU '{taken}' already exists")
    assert_skus_not_barcodes(db, [row.sku for row in rows])


def generate_variants(
    db: Session,
    item_id: uuid.UUID,
    payload: VariantGenerateRequest,
    *,
    actor_id: uuid.UUID,
    idempotency_key: str | None = None,
) -> VariantGenerateOut:
    """Create all listed variants or none. Submitted SKUs are never changed."""
    req_hash = hash_request_payload(
        {
            "source_item_id": str(item_id),
            "actor_id": str(actor_id),
            **payload.model_dump(mode="json", exclude_unset=True),
        }
    )
    cached = acquire_idempotency_guard(
        db, scope=IDEMPOTENCY_SCOPE, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return VariantGenerateOut.model_validate(cached)

    lock_skus(db)
    source = _lock_item(db, item_id)
    _assert_can_have_variants(source)
    requested = _axes_from_input(payload.axes)

    group: ItemVariantGroup | None = None
    # Only values that end up on an item are remembered.
    axes: AxisValues = {axis: [] for axis in requested}
    taken: dict[frozenset[tuple[str, str]], str] = {}
    if source.variant_group_id is not None:
        group = _lock_group(db, source.variant_group_id)
        axes = _group_axes(group)
        _assert_same_axes(axes, requested, "This item's variants")
        taken = {
            _combination_key(_item_combination(m)): m.sku for m in _members(db, group.id)
        }
    if payload.source_attributes is not None:
        _assert_same_axes(axes, payload.source_attributes, "'source_attributes'")
        if group is None:
            taken[_combination_key(payload.source_attributes)] = source.sku
        elif _combination_key(payload.source_attributes) != _combination_key(
            _item_combination(source)
        ):
            raise ValidationDomainError(
                f"Item '{source.sku}' is already the variant "
                f"{_label(_item_combination(source))}. Leave out 'source_attributes'"
            )

    allowed = {axis: {match_key(v): v for v in values} for axis, values in requested.items()}
    used: set[frozenset[tuple[str, str]]] = set()
    for row in payload.variants:
        _assert_same_axes(axes, row.attributes, f"Variant '{row.sku}'")
        for axis, value in row.attributes.items():
            if match_key(value) not in allowed[axis]:
                raise ValidationDomainError(
                    f"Variant '{row.sku}': '{value}' is not in the chosen {axis.value} values"
                )
        key = _combination_key(row.attributes)
        if key in taken:
            raise ConflictError(
                f"{_label(row.attributes)} already exists as item '{taken[key]}'"
            )
        if key in used:
            raise ConflictError(f"{_label(row.attributes)} is in this list twice")
        used.add(key)
    _assert_skus_free(db, payload.variants)

    # Keep the order the user chose for values the group does not know yet.
    row_keys = {
        axis: {match_key(r.attributes[axis]) for r in payload.variants} for axis in requested
    }
    source_combination: Combination | None = None
    if group is None and payload.source_attributes is not None:
        for axis, value in payload.source_attributes.items():
            row_keys[axis].add(match_key(value))
    for axis, values in requested.items():
        known = {match_key(v) for v in axes[axis]}
        axes[axis].extend(
            v for v in values if match_key(v) in row_keys[axis] and match_key(v) not in known
        )
    if group is None and payload.source_attributes is not None:
        source_combination = _canonical(axes, payload.source_attributes)
    combinations = [_canonical(axes, row.attributes) for row in payload.variants]

    action = "variant_group.extend" if group is not None else "variant_group.create"
    if group is None:
        group = ItemVariantGroup(
            name=clean_text(payload.group_name or "") or source.name,
            name_bn=payload.group_name_bn or source.name_bn,
            created_by=actor_id,
        )
        db.add(group)
    group.attributes = _to_json(axes)
    db.flush()
    if source_combination is not None:
        source.variant_group_id = group.id
        source.variant_attributes = _stored(source_combination)

    created = [
        _clone_item(source, row, group_id=group.id, attributes=attributes, actor_id=actor_id)
        for row, attributes in zip(payload.variants, combinations, strict=True)
    ]
    db.add_all(created)
    db.flush()
    # A row without its own price copies the whole price list of the source.
    same_price = [
        "selling_price" not in row.model_fields_set or row.selling_price == source.selling_price
        for row in payload.variants
    ]
    copy_central_prices(
        db, source, [i for i, same in zip(created, same_price, strict=True) if same],
        actor_id=actor_id,
    )
    add_first_prices(
        db,
        {
            item.id: row.selling_price
            for item, row, same in zip(created, payload.variants, same_price, strict=True)
            if not same
        },
        actor_id=actor_id,
    )
    record_audit(
        db,
        actor_id=actor_id,
        action=action,
        entity_type="item_variant_group",
        entity_id=str(group.id),
        details={
            "name": group.name,
            "source_sku": source.sku,
            "source_joined": source_combination is not None,
            "created_skus": [item.sku for item in created],
        },
    )
    for item in created:
        record_audit(
            db,
            actor_id=actor_id,
            action="item.create",
            entity_type="inventory_item",
            entity_id=str(item.id),
            details={"sku": item.sku, "item_type": item.item_type, "source_sku": source.sku},
        )
    result = VariantGenerateOut(
        group=_group_out(db, group), created=[to_item_out(item) for item in created]
    )
    store_idempotency_result(
        db,
        scope=IDEMPOTENCY_SCOPE,
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=result.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return result


def _group_out(db: Session, group: ItemVariantGroup) -> VariantGroupOut:
    return VariantGroupOut(
        id=group.id,
        name=group.name,
        name_bn=group.name_bn,
        attributes=[
            VariantGroupAxis(key=axis, values=values)
            for axis, values in _group_axes(group).items()
        ],
        members=[to_item_out(item) for item in _members(db, group.id)],
    )


def get_variant_group(db: Session, group_id: uuid.UUID) -> VariantGroupOut:
    group = db.get(ItemVariantGroup, group_id)
    if group is None:
        raise NotFoundError("Variant group not found")
    return _group_out(db, group)


def update_variant_group(
    db: Session, group_id: uuid.UUID, payload: VariantGroupUpdateRequest, *, actor_id: uuid.UUID
) -> VariantGroupOut:
    group = _lock_group(db, group_id)
    before = {"name": group.name, "name_bn": group.name_bn}
    if payload.name is not None:
        name = clean_text(payload.name)
        if not name:
            raise ValidationDomainError("Name cannot be empty")
        group.name = name
    if "name_bn" in payload.model_fields_set:
        group.name_bn = payload.name_bn
    record_audit(
        db,
        actor_id=actor_id,
        action="variant_group.update",
        entity_type="item_variant_group",
        entity_id=str(group.id),
        details={"before": before, "after": {"name": group.name, "name_bn": group.name_bn}},
    )
    db.commit()
    return _group_out(db, group)


def set_group_member(
    db: Session,
    group_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: VariantMemberRequest,
    *,
    actor_id: uuid.UUID,
) -> VariantGroupOut:
    """Add an existing item to the group, or correct the options of a member."""
    # Same lock order as generate: item, then group.
    item = _lock_item(db, item_id)
    group = _lock_group(db, group_id)
    _assert_can_have_variants(item)
    if item.variant_group_id is not None and item.variant_group_id != group.id:
        raise ConflictError(f"Item '{item.sku}' already belongs to another variant group")
    axes = _group_axes(group)
    _assert_same_axes(axes, payload.attributes, "The item")
    key = _combination_key(payload.attributes)
    for member in _members(db, group.id):
        if member.id != item.id and _combination_key(_item_combination(member)) == key:
            raise ConflictError(
                f"{_label(payload.attributes)} already exists as item '{member.sku}'"
            )
    before = item.variant_attributes
    attributes = _canonical(axes, payload.attributes)
    group.attributes = _to_json(axes)
    item.variant_group_id = group.id
    item.variant_attributes = _stored(attributes)
    record_audit(
        db,
        actor_id=actor_id,
        action="variant_group.member_set",
        entity_type="item_variant_group",
        entity_id=str(group.id),
        details={"sku": item.sku, "before": before, "after": item.variant_attributes},
    )
    db.commit()
    return _group_out(db, group)


def remove_group_member(
    db: Session, group_id: uuid.UUID, item_id: uuid.UUID, *, actor_id: uuid.UUID
) -> None:
    """Take an item out of the group; the item itself stays."""
    item = _lock_item(db, item_id)
    group = _lock_group(db, group_id)
    if item.variant_group_id != group.id:
        raise NotFoundError("This item is not in the variant group")
    record_audit(
        db,
        actor_id=actor_id,
        action="variant_group.member_remove",
        entity_type="item_variant_group",
        entity_id=str(group.id),
        details={"sku": item.sku, "attributes": item.variant_attributes},
    )
    item.variant_group_id = None
    item.variant_attributes = None
    db.commit()


def delete_variant_group(db: Session, group_id: uuid.UUID, *, actor_id: uuid.UUID) -> None:
    group = _lock_group(db, group_id)
    if _members(db, group.id):
        raise ConflictError("This variant group still has items; remove them from it first")
    record_audit(
        db,
        actor_id=actor_id,
        action="variant_group.delete",
        entity_type="item_variant_group",
        entity_id=str(group.id),
        details={"name": group.name},
    )
    db.delete(group)
    db.commit()
