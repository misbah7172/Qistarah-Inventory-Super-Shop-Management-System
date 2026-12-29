"""BOM management, cycle validation, factory composition, and loose-vs-embedded accounting."""

import uuid
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.bom_rules import detect_bom_cycle
from app.domain.enums import SIMPLE_PRODUCT_TYPES, ItemType, SerialStatus
from app.models.bom import BomHeader, BomLine, FactoryModuleComposition
from app.models.catalogue import InventoryItem
from app.models.inventory import InventoryBalance
from app.models.manufacturing import (
    AssemblyBatch,
    SerialUnit,
)
from app.schemas.bom import (
    BomCreateRequest,
    BomHeaderOut,
    BomLineOut,
    BomTreeNodeOut,
    ComponentAccountingOut,
    EmbeddedSourceOut,
    FactoryCompositionLineOut,
    FactoryCompositionSetRequest,
)
from app.services.audit_service import record_audit
from app.services.expired_stock import expired_per_item
from app.services.inventory_service import validate_quantity_for_item

ALLOWED_BOM_OUTPUT_TYPES = {ItemType.CUSTOM_MODULE.value, ItemType.FINISHED_DEVICE.value}


def _active_bom_edges(
    db: Session, *, exclude_output_item_id: uuid.UUID | None = None
) -> dict[uuid.UUID, list[uuid.UUID]]:
    stmt = (
        select(BomHeader.output_item_id, BomLine.child_item_id)
        .join(BomLine, BomLine.bom_id == BomHeader.id)
        .where(BomHeader.is_active.is_(True))
    )
    edges: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for out_id, child_id in db.execute(stmt).all():
        if exclude_output_item_id is not None and out_id == exclude_output_item_id:
            continue
        edges[out_id].append(child_id)
    return edges


def create_bom(
    db: Session, payload: BomCreateRequest, *, actor_id: uuid.UUID
) -> BomHeaderOut:
    output_item = db.get(InventoryItem, payload.output_item_id)
    if output_item is None:
        raise NotFoundError("Output inventory item not found")
    if output_item.item_type not in ALLOWED_BOM_OUTPUT_TYPES:
        raise ValidationDomainError(
            "BOMs can only be defined for custom modules or finished devices"
        )

    seen_children: set[uuid.UUID] = set()
    child_items_map: dict[uuid.UUID, InventoryItem] = {}
    for line in payload.lines:
        if line.child_item_id in seen_children:
            raise ValidationDomainError("Duplicate child item in BOM lines")
        seen_children.add(line.child_item_id)

        child = db.get(InventoryItem, line.child_item_id)
        if child is None:
            raise NotFoundError(f"Child item {line.child_item_id} not found")
        if output_item.item_type == ItemType.CUSTOM_MODULE.value and (
            child.item_type == ItemType.FINISHED_DEVICE.value
        ):
            raise ValidationDomainError(
                "A custom module BOM cannot contain a finished device"
            )
        validate_quantity_for_item(child, line.quantity_per_unit)
        if (
            child.is_serialized
            and line.quantity_per_unit != line.quantity_per_unit.to_integral_value()
        ):
            raise ValidationDomainError(
                f"Serialized item '{child.sku}' requires whole-unit BOM quantity"
            )
        child_items_map[child.id] = child

    # Check cycle against active BOMs (excluding prior versions of output_item if replacing active)
    active_edges = _active_bom_edges(
        db,
        exclude_output_item_id=output_item.id if payload.activate else None,
    )
    cycle = detect_bom_cycle(
        output_item.id,
        [line.child_item_id for line in payload.lines],
        active_edges,
    )
    if cycle is not None:
        sku_lookup = {output_item.id: output_item.sku}
        for cid, cobj in child_items_map.items():
            sku_lookup[cid] = cobj.sku
        for item_id in cycle:
            if item_id not in sku_lookup:
                found = db.get(InventoryItem, item_id)
                sku_lookup[item_id] = found.sku if found else str(item_id)
        cycle_str = " -> ".join(sku_lookup[i] for i in cycle)
        raise ValidationDomainError(f"Circular BOM dependency rejected: {cycle_str}")

    max_ver = db.scalar(
        select(func.coalesce(func.max(BomHeader.version), 0)).where(
            BomHeader.output_item_id == output_item.id
        )
    )
    next_version = int(max_ver or 0) + 1

    if payload.activate:
        prior_active = db.scalars(
            select(BomHeader).where(
                BomHeader.output_item_id == output_item.id,
                BomHeader.is_active.is_(True),
            )
        ).all()
        for prev in prior_active:
            prev.is_active = False

    bom = BomHeader(
        output_item_id=output_item.id,
        version=next_version,
        is_active=payload.activate,
        notes=payload.notes,
        created_by=actor_id,
    )
    db.add(bom)
    db.flush()

    for line in payload.lines:
        db.add(
            BomLine(
                bom_id=bom.id,
                child_item_id=line.child_item_id,
                quantity_per_unit=line.quantity_per_unit,
                notes=line.notes,
            )
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="bom.create",
        entity_type="bom_header",
        entity_id=str(bom.id),
        details={
            "output_sku": output_item.sku,
            "version": next_version,
            "is_active": payload.activate,
        },
    )
    db.commit()
    return get_bom_detail(db, bom.id)


def set_bom_active_state(
    db: Session, bom_id: uuid.UUID, *, is_active: bool, actor_id: uuid.UUID
) -> BomHeaderOut:
    bom = db.scalar(
        select(BomHeader)
        .options(joinedload(BomHeader.lines), joinedload(BomHeader.output_item))
        .where(BomHeader.id == bom_id)
    )
    if bom is None:
        raise NotFoundError("BOM not found")

    if is_active:
        active_edges = _active_bom_edges(db, exclude_output_item_id=bom.output_item_id)
        cycle = detect_bom_cycle(
            bom.output_item_id,
            [line.child_item_id for line in bom.lines],
            active_edges,
        )
        if cycle is not None:
            raise ValidationDomainError("Cannot activate BOM because it introduces a cycle")

        others = db.scalars(
            select(BomHeader).where(
                BomHeader.output_item_id == bom.output_item_id,
                BomHeader.is_active.is_(True),
                BomHeader.id != bom.id,
            )
        ).all()
        for other in others:
            other.is_active = False

    bom.is_active = is_active
    record_audit(
        db,
        actor_id=actor_id,
        action="bom.status",
        entity_type="bom_header",
        entity_id=str(bom.id),
        details={"version": bom.version, "is_active": is_active},
    )
    db.commit()
    return get_bom_detail(db, bom.id)


def delete_bom(db: Session, bom_id: uuid.UUID, *, actor_id: uuid.UUID) -> None:
    """Delete a BOM that has no manufacturing or assembly batches referencing it."""
    bom = db.get(BomHeader, bom_id)
    if bom is None:
        raise NotFoundError("BOM not found")
    used_in_batch = db.scalar(
        select(AssemblyBatch.id).where(AssemblyBatch.bom_id == bom_id).limit(1)
    )
    if used_in_batch is not None:
        raise ConflictError(
            f"Cannot delete BOM v{bom.version} because it is referenced by assembly batches; "
            "deactivate it instead."
        )
    version = bom.version
    db.delete(bom)
    record_audit(
        db,
        actor_id=actor_id,
        action="bom.delete",
        entity_type="bom_header",
        entity_id=str(bom_id),
        details={"version": version},
    )
    db.commit()


def list_boms(
    db: Session,
    *,
    output_item_id: uuid.UUID | None = None,
    active_only: bool = False,
) -> list[BomHeaderOut]:
    stmt = (
        select(BomHeader)
        .options(
            joinedload(BomHeader.output_item),
            joinedload(BomHeader.lines).joinedload(BomLine.child_item),
        )
        .order_by(BomHeader.created_at.desc())
    )
    if output_item_id is not None:
        stmt = stmt.where(BomHeader.output_item_id == output_item_id)
    if active_only:
        stmt = stmt.where(BomHeader.is_active.is_(True))

    boms = db.scalars(stmt).unique().all()
    return [_to_bom_out(b) for b in boms]


def get_bom_detail(db: Session, bom_id: uuid.UUID) -> BomHeaderOut:
    bom = db.scalar(
        select(BomHeader)
        .options(
            joinedload(BomHeader.output_item),
            joinedload(BomHeader.lines).joinedload(BomLine.child_item),
        )
        .where(BomHeader.id == bom_id)
    )
    if bom is None:
        raise NotFoundError("BOM not found")
    return _to_bom_out(bom)


def get_bom_tree(db: Session, bom_id: uuid.UUID) -> BomTreeNodeOut:
    """Build nested composition tree including informational factory subcomponents."""
    root_bom = db.scalar(
        select(BomHeader)
        .options(
            joinedload(BomHeader.output_item),
            joinedload(BomHeader.lines).joinedload(BomLine.child_item),
        )
        .where(BomHeader.id == bom_id)
    )
    if root_bom is None:
        raise NotFoundError("BOM not found")

    active_boms = {
        b.output_item_id: b
        for b in db.scalars(
            select(BomHeader)
            .options(joinedload(BomHeader.lines).joinedload(BomLine.child_item))
            .where(BomHeader.is_active.is_(True))
        )
        .unique()
        .all()
    }
    factory_comps: dict[uuid.UUID, list[FactoryModuleComposition]] = defaultdict(list)
    for fc in db.scalars(
        select(FactoryModuleComposition).options(
            joinedload(FactoryModuleComposition.component_item)
        )
    ).all():
        factory_comps[fc.factory_module_item_id].append(fc)

    def build_children(
        item_id: uuid.UUID,
        parent_cum_qty: Decimal,
        visited: set[uuid.UUID],
        explicit_bom: BomHeader | None = None,
    ) -> list[BomTreeNodeOut]:
        bom = explicit_bom or active_boms.get(item_id)
        if bom is not None:
            nodes: list[BomTreeNodeOut] = []
            for line in bom.lines:
                cum = parent_cum_qty * line.quantity_per_unit
                sub_children: list[BomTreeNodeOut] = []
                if line.child_item_id not in visited:
                    next_visited = visited | {line.child_item_id}
                    if line.child_item.item_type == ItemType.FACTORY_MODULE.value:
                        sub_children = [
                            BomTreeNodeOut(
                                item_id=fc.component_item_id,
                                sku=fc.component_item.sku,
                                name=fc.component_item.name,
                                item_type=fc.component_item.item_type,
                                unit_of_measure=fc.component_item.unit_of_measure,
                                quantity_per_parent=fc.quantity_per_module,
                                cumulative_quantity=cum * fc.quantity_per_module,
                                unit_cost=fc.component_item.unit_cost,
                                line_cost=(
                                    cum * fc.quantity_per_module * fc.component_item.unit_cost
                                ).quantize(Decimal("0.0001")),
                                is_informational=True,
                                children=[],
                            )
                            for fc in factory_comps.get(line.child_item_id, [])
                        ]
                    else:
                        sub_children = build_children(line.child_item_id, cum, next_visited)
                node_line_cost = (cum * line.child_item.unit_cost).quantize(Decimal("0.0001"))
                nodes.append(
                    BomTreeNodeOut(
                        item_id=line.child_item_id,
                        sku=line.child_item.sku,
                        name=line.child_item.name,
                        item_type=line.child_item.item_type,
                        unit_of_measure=line.child_item.unit_of_measure,
                        quantity_per_parent=line.quantity_per_unit,
                        cumulative_quantity=cum,
                        unit_cost=line.child_item.unit_cost,
                        line_cost=node_line_cost,
                        is_informational=False,
                        children=sub_children,
                    )
                )
            return nodes
        return []

    root = root_bom.output_item
    tree_children = build_children(
        root.id, Decimal("1"), {root.id}, explicit_bom=root_bom
    )
    root_est_cost = sum(
        (c.line_cost or Decimal("0") for c in tree_children), Decimal("0")
    ).quantize(Decimal("0.0001"))
    return BomTreeNodeOut(
        item_id=root.id,
        sku=root.sku,
        name=root.name,
        item_type=root.item_type,
        unit_of_measure=root.unit_of_measure,
        quantity_per_parent=Decimal("1"),
        cumulative_quantity=Decimal("1"),
        unit_cost=root_est_cost if root.unit_cost == Decimal("0") else root.unit_cost,
        line_cost=root_est_cost,
        is_informational=False,
        children=tree_children,
    )


def get_factory_composition(
    db: Session, factory_module_item_id: uuid.UUID
) -> list[FactoryCompositionLineOut]:
    item = db.get(InventoryItem, factory_module_item_id)
    if item is None:
        raise NotFoundError("Factory module item not found")
    if item.item_type != ItemType.FACTORY_MODULE.value:
        raise ValidationDomainError(
            "Informational composition is only supported for factory_module items"
        )

    rows = db.scalars(
        select(FactoryModuleComposition)
        .options(joinedload(FactoryModuleComposition.component_item))
        .where(FactoryModuleComposition.factory_module_item_id == factory_module_item_id)
    ).all()
    return [
        FactoryCompositionLineOut(
            id=r.id,
            factory_module_item_id=r.factory_module_item_id,
            component_item_id=r.component_item_id,
            component_sku=r.component_item.sku,
            component_name=r.component_item.name,
            component_unit_of_measure=r.component_item.unit_of_measure,
            quantity_per_module=r.quantity_per_module,
            notes=r.notes,
        )
        for r in rows
    ]


def set_factory_composition(
    db: Session,
    factory_module_item_id: uuid.UUID,
    payload: FactoryCompositionSetRequest,
    *,
    actor_id: uuid.UUID,
) -> list[FactoryCompositionLineOut]:
    """Define informational internal components of a factory module without affecting stock."""
    item = db.get(InventoryItem, factory_module_item_id)
    if item is None:
        raise NotFoundError("Factory module item not found")
    if item.item_type != ItemType.FACTORY_MODULE.value:
        raise ValidationDomainError(
            "Informational composition can only be set for factory_module items"
        )

    seen: set[uuid.UUID] = set()
    for line in payload.lines:
        if line.component_item_id in seen:
            raise ValidationDomainError("Duplicate component in factory module composition")
        seen.add(line.component_item_id)
        comp = db.get(InventoryItem, line.component_item_id)
        if comp is None:
            raise NotFoundError(f"Component {line.component_item_id} not found")
        if comp.id == item.id:
            raise ValidationDomainError("Factory module cannot reference itself")
        validate_quantity_for_item(comp, line.quantity_per_module)

    db.execute(
        delete(FactoryModuleComposition).where(
            FactoryModuleComposition.factory_module_item_id == factory_module_item_id
        )
    )
    for line in payload.lines:
        db.add(
            FactoryModuleComposition(
                factory_module_item_id=factory_module_item_id,
                component_item_id=line.component_item_id,
                quantity_per_module=line.quantity_per_module,
                notes=line.notes,
            )
        )

    record_audit(
        db,
        actor_id=actor_id,
        action="factory_composition.update",
        entity_type="inventory_item",
        entity_id=str(factory_module_item_id),
        details={"sku": item.sku, "line_count": len(payload.lines)},
    )
    db.commit()
    return get_factory_composition(db, factory_module_item_id)


def get_component_accounting_summary(db: Session) -> list[ComponentAccountingOut]:
    """Compute loose, embedded (custom modules & devices), and factory informational stock."""
    items = db.scalars(
        select(InventoryItem)
        .where(InventoryItem.is_archived.is_(False))
        .order_by(InventoryItem.name.asc())
    ).all()
    items_by_id = {i.id: i for i in items}

    bal_rows = db.execute(
        select(
            InventoryBalance.item_id,
            func.coalesce(func.sum(InventoryBalance.quantity_on_hand), 0),
            func.coalesce(func.sum(InventoryBalance.quantity_reserved), 0),
        ).group_by(InventoryBalance.item_id)
    ).all()
    on_hand_map: dict[uuid.UUID, Decimal] = {r[0]: Decimal(r[1]) for r in bal_rows}
    expired = expired_per_item(db, [i.id for i in items if i.tracks_batches])
    available_map: dict[uuid.UUID, Decimal] = {
        r[0]: Decimal(r[1]) - Decimal(r[2]) - expired.get(r[0], Decimal("0")) for r in bal_rows
    }

    active_boms = {
        b.output_item_id: b
        for b in db.scalars(
            select(BomHeader)
            .options(joinedload(BomHeader.lines))
            .where(BomHeader.is_active.is_(True))
        )
        .unique()
        .all()
    }
    factory_comps: dict[uuid.UUID, list[FactoryModuleComposition]] = defaultdict(list)
    for fc in db.scalars(select(FactoryModuleComposition)).all():
        factory_comps[fc.factory_module_item_id].append(fc)

    embedded_custom: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    embedded_device: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    info_factory: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    sources_map: dict[uuid.UUID, list[EmbeddedSourceOut]] = defaultdict(list)

    # Factory modules: informational composition on currently on-hand units
    for item in items:
        if item.item_type == ItemType.FACTORY_MODULE.value:
            mod_qty = on_hand_map.get(item.id, Decimal("0"))
            if mod_qty > Decimal("0"):
                for fc in factory_comps.get(item.id, []):
                    qty = mod_qty * fc.quantity_per_module
                    info_factory[fc.component_item_id] += qty
                    sources_map[fc.component_item_id].append(
                        EmbeddedSourceOut(
                            container_item_id=item.id,
                            container_sku=item.sku,
                            container_name=item.name,
                            container_type=item.item_type,
                            container_on_hand_qty=mod_qty,
                            embedded_component_qty=qty,
                            is_informational=True,
                        )
                    )

    # Custom modules and finished devices: use immutable batch consumption snapshots
    # for manufactured stock, falling back to active BOM only for unbatched opening stock.
    batches = db.scalars(
        select(AssemblyBatch)
        .options(joinedload(AssemblyBatch.consumptions))
        .where(AssemblyBatch.status == "completed")
        .order_by(AssemblyBatch.created_at.desc())
    ).unique().all()
    batches_by_id = {b.id: b for b in batches}
    batches_by_output: dict[uuid.UUID, list[AssemblyBatch]] = defaultdict(list)
    for b in batches:
        batches_by_output[b.output_item_id].append(b)

    on_hand_serials = db.scalars(
        select(SerialUnit).where(
            SerialUnit.status.in_([SerialStatus.IN_STOCK.value, SerialStatus.RESERVED.value])
        )
    ).all()
    on_hand_serials_by_item: dict[uuid.UUID, list[SerialUnit]] = defaultdict(list)
    for su in on_hand_serials:
        on_hand_serials_by_item[su.item_id].append(su)

    serials_by_id = {
        su.id: su for su in db.scalars(select(SerialUnit)).all()
    }

    def add_embedded_component(
        root_item: InventoryItem,
        root_on_hand_qty: Decimal,
        comp_id: uuid.UUID,
        qty: Decimal,
        target_bucket: dict[uuid.UUID, Decimal],
    ) -> None:
        if qty <= Decimal("0"):
            return
        target_bucket[comp_id] += qty
        sources_map[comp_id].append(
            EmbeddedSourceOut(
                container_item_id=root_item.id,
                container_sku=root_item.sku,
                container_name=root_item.name,
                container_type=root_item.item_type,
                container_on_hand_qty=root_on_hand_qty,
                embedded_component_qty=qty,
                is_informational=False,
            )
        )

    def accumulate_from_bom(
        root_item: InventoryItem,
        root_on_hand_qty: Decimal,
        container_qty: Decimal,
        current_item_id: uuid.UUID,
        multiplier: Decimal,
        target_bucket: dict[uuid.UUID, Decimal],
        visited: set[uuid.UUID],
    ) -> None:
        bom = active_boms.get(current_item_id)
        if bom is None:
            return
        for line in bom.lines:
            next_mult = multiplier * line.quantity_per_unit
            child = items_by_id.get(line.child_item_id)
            if child is None:
                continue
            if child.item_type in SIMPLE_PRODUCT_TYPES:
                add_embedded_component(
                    root_item, root_on_hand_qty, child.id, container_qty * next_mult, target_bucket
                )
            elif child.id not in visited and child.item_type in ALLOWED_BOM_OUTPUT_TYPES:
                accumulate_from_bom(
                    root_item,
                    root_on_hand_qty,
                    container_qty,
                    child.id,
                    next_mult,
                    target_bucket,
                    visited | {child.id},
                )

    def accumulate_from_batch(
        root_item: InventoryItem,
        root_on_hand_qty: Decimal,
        batch: AssemblyBatch,
        unit_count: Decimal,
        target_bucket: dict[uuid.UUID, Decimal],
        visited_batches: set[uuid.UUID],
    ) -> None:
        if batch.id in visited_batches or batch.output_quantity <= Decimal("0"):
            return
        ratio = unit_count / batch.output_quantity
        next_visited = visited_batches | {batch.id}

        # Aggregate non-serialized consumption or trace individual consumed serials
        non_serial_totals: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
        for cons in batch.consumptions:
            child = items_by_id.get(cons.consumed_item_id)
            if child is None:
                continue
            if child.item_type in SIMPLE_PRODUCT_TYPES:
                add_embedded_component(
                    root_item,
                    root_on_hand_qty,
                    child.id,
                    cons.quantity_consumed * ratio,
                    target_bucket,
                )
            elif cons.consumed_serial_id is not None:
                child_su = serials_by_id.get(cons.consumed_serial_id)
                if child_su and child_su.batch_id and child_su.batch_id in batches_by_id:
                    child_batch = batches_by_id[child_su.batch_id]
                    accumulate_from_batch(
                        root_item,
                        root_on_hand_qty,
                        child_batch,
                        ratio * cons.quantity_consumed,
                        target_bucket,
                        next_visited,
                    )
                else:
                    accumulate_from_bom(
                        root_item,
                        root_on_hand_qty,
                        ratio * cons.quantity_consumed,
                        child.id,
                        Decimal("1"),
                        target_bucket,
                        {child.id},
                    )
            elif child.item_type in ALLOWED_BOM_OUTPUT_TYPES:
                non_serial_totals[child.id] += cons.quantity_consumed * ratio

        for child_item_id, child_qty in non_serial_totals.items():
            child_batches = batches_by_output.get(child_item_id, [])
            if child_batches:
                accumulate_from_batch(
                    root_item,
                    root_on_hand_qty,
                    child_batches[0],
                    child_qty,
                    target_bucket,
                    next_visited,
                )
            else:
                accumulate_from_bom(
                    root_item,
                    root_on_hand_qty,
                    child_qty,
                    child_item_id,
                    Decimal("1"),
                    target_bucket,
                    {child_item_id},
                )

    for item in items:
        if item.item_type not in ALLOWED_BOM_OUTPUT_TYPES:
            continue
        qty = on_hand_map.get(item.id, Decimal("0"))
        if qty <= Decimal("0"):
            continue
        target_bucket = (
            embedded_custom if item.item_type == ItemType.CUSTOM_MODULE.value else embedded_device
        )

        covered_qty = Decimal("0")
        if item.is_serialized:
            unit_counts_by_batch: dict[uuid.UUID, int] = defaultdict(int)
            for su in on_hand_serials_by_item.get(item.id, []):
                if su.batch_id and su.batch_id in batches_by_id:
                    unit_counts_by_batch[su.batch_id] += 1
            for bid, cnt in unit_counts_by_batch.items():
                covered_qty += Decimal(cnt)
                accumulate_from_batch(
                    item, qty, batches_by_id[bid], Decimal(cnt), target_bucket, set()
                )
        else:
            remaining_to_cover = qty
            for b in batches_by_output.get(item.id, []):
                if remaining_to_cover <= Decimal("0"):
                    break
                take = min(remaining_to_cover, b.output_quantity)
                covered_qty += take
                remaining_to_cover -= take
                accumulate_from_batch(item, qty, b, take, target_bucket, set())

        unbatched_qty = max(Decimal("0"), qty - covered_qty)
        if unbatched_qty > Decimal("0"):
            accumulate_from_bom(
                item, qty, unbatched_qty, item.id, Decimal("1"), target_bucket, {item.id}
            )

    results: list[ComponentAccountingOut] = []
    for item in items:
        loose_oh = on_hand_map.get(item.id, Decimal("0"))
        loose_av = available_map.get(item.id, Decimal("0"))
        emb_cm = embedded_custom.get(item.id, Decimal("0"))
        emb_fd = embedded_device.get(item.id, Decimal("0"))
        info_fm = info_factory.get(item.id, Decimal("0"))
        total = loose_oh + emb_cm + emb_fd + info_fm

        if (
            item.item_type in SIMPLE_PRODUCT_TYPES
            or emb_cm > 0
            or emb_fd > 0
            or info_fm > 0
        ):
            results.append(
                ComponentAccountingOut(
                    item_id=item.id,
                    sku=item.sku,
                    name=item.name,
                    item_type=item.item_type,
                    unit_of_measure=item.unit_of_measure,
                    loose_on_hand=loose_oh,
                    loose_available=loose_av,
                    embedded_in_custom_modules=emb_cm,
                    embedded_in_finished_devices=emb_fd,
                    informational_in_factory_modules=info_fm,
                    total_accounted=total,
                    sources=sources_map.get(item.id, []),
                )
            )
    return results


def _to_bom_out(bom: BomHeader) -> BomHeaderOut:
    line_outs: list[BomLineOut] = []
    est_cost = Decimal("0")
    for line in bom.lines:
        child_cost = line.child_item.unit_cost
        line_cost = (line.quantity_per_unit * child_cost).quantize(Decimal("0.0001"))
        est_cost += line_cost
        line_outs.append(
            BomLineOut(
                id=line.id,
                child_item_id=line.child_item_id,
                child_sku=line.child_item.sku,
                child_name=line.child_item.name,
                child_item_type=line.child_item.item_type,
                child_unit_of_measure=line.child_item.unit_of_measure,
                quantity_per_unit=line.quantity_per_unit,
                child_unit_cost=child_cost,
                line_cost=line_cost,
                notes=line.notes,
            )
        )
    return BomHeaderOut(
        id=bom.id,
        output_item_id=bom.output_item_id,
        output_sku=bom.output_item.sku,
        output_name=bom.output_item.name,
        output_item_type=bom.output_item.item_type,
        version=bom.version,
        is_active=bom.is_active,
        estimated_unit_cost=est_cost.quantize(Decimal("0.0001")),
        notes=bom.notes,
        created_by=bom.created_by,
        created_at=bom.created_at,
        lines=line_outs,
    )
