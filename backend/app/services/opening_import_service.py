"""One-time setup CSV import service for products, opening warehouse stock, and GL balances."""

import csv
import io
import re
import uuid
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    ItemType,
    JournalSourceType,
    MovementReferenceType,
    MovementType,
    OpeningImportType,
)
from app.domain.text import clean_name, match_key
from app.models.accounting import Account, JournalEntry, OpeningImportBatch
from app.models.auth import User
from app.models.catalogue import Category, InventoryItem, Location
from app.schemas.accounting import (
    CsvTextImportRequest,
    JournalLineInput,
    OpeningAccountBalanceImportRequest,
    OpeningAccountRowInput,
    OpeningImportBatchOut,
)
from app.schemas.batches import BatchIn
from app.schemas.catalogue import PRICE_LIMIT
from app.services import batch_service
from app.services.accounting_service import (
    SUBLEDGER_CONTROL_SUBTYPES,
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
    quantize_money,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import can_access_branch, default_location_for_branch
from app.services.branch_service import default_branch_id
from app.services.brand_service import lock_brands, resolve_brand
from app.services.catalogue_service import (
    add_category,
    assert_skus_not_barcodes,
    lock_categories,
    lock_skus,
)
from app.services.idempotency_service import (
    acquire_idempotency_guard,
    hash_request_payload,
    store_idempotency_result,
)
from app.services.inventory_service import (
    apply_stock_movement,
    create_received_serial_units,
    lock_item_costs,
    lock_or_create_balance,
    quantize_cost,
    update_weighted_average_cost,
    validate_quantity_for_item,
    validate_received_serials,
)
from app.services.price_list_service import add_first_prices
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import add_allowed_unit, get_system_settings

ITEM_TYPE_ALIASES: dict[str, ItemType] = {
    "goods": ItemType.GOODS,
    "product": ItemType.GOODS,
    "component": ItemType.COMPONENT,
    "part": ItemType.COMPONENT,
    "individual_component": ItemType.COMPONENT,
    "factory_module": ItemType.FACTORY_MODULE,
    "factory-made module": ItemType.FACTORY_MODULE,
    "custom_module": ItemType.CUSTOM_MODULE,
    "custom-made module": ItemType.CUSTOM_MODULE,
    "finished_device": ItemType.FINISHED_DEVICE,
    "machine": ItemType.FINISHED_DEVICE,
    "finished_machine": ItemType.FINISHED_DEVICE,
    "device": ItemType.FINISHED_DEVICE,
    "service": ItemType.SERVICE,
}

TEMPLATES: dict[str, str] = {
    "products": (
        "sku,name,item_type,category,brand,supplier,part_number,unit_of_measure,"
        "min_stock_threshold,unit_cost,selling_price,is_serialized,track_batch,track_expiry,"
        "description,notes\n"
        "PAN-FRY-24,Non-stick Frying Pan 24 cm,goods,Cookware,Kiam,Dhaka Cookware Supply,"
        "KFP-24,pcs,5,650.00,950.00,false,false,false,Induction base,\n"
        "RICE-COOK-18,Rice Cooker 1.8 L,goods,Kitchen Appliances,Walton,Dhaka Cookware Supply,"
        "WRC-18,pcs,2,1800.00,2600.00,true,false,false,,\n"
        "OIL-1L,Soybean Oil 1 L,goods,Grocery,Teer,City Group,,pcs,20,160.00,185.00,false,"
        "true,true,,\n"
    ),
    "opening_stock": (
        "sku,warehouse_code,quantity,unit_cost,serial_numbers,batch_no,mfg_date,expiry_date,"
        "notes\n"
        "PAN-FRY-24,MAIN,50,650.00,,,,,Initial shelf count in MAIN\n"
        "RICE-COOK-18,MAIN,2,1800.00,WRC-SN-001;WRC-SN-002,,,,Opening cookers with serials\n"
        "OIL-1L,MAIN,24,160.00,,LOT-7A,2026-09-01,2027-08-31,One row per batch\n"
        "OIL-1L,MAIN,12,160.00,,LOT-8C,2026-11-01,2027-10-31,Second batch\n"
    ),
    "opening_accounts": (
        "account_code,debit,credit,description\n"
        "1010,25000.00,0,Opening bank cash balance\n"
        "1500,12000.00,0,Workshop machinery opening cost\n"
        "3100,0,15000.00,Historical retained earnings\n"
    ),
}


def get_csv_template(kind: str) -> str:
    if kind not in TEMPLATES:
        raise NotFoundError(f"Unknown setup template '{kind}'")
    return TEMPLATES[kind]


def _parse_csv_rows(raw_text: str) -> list[dict[str, str]]:
    if "\x00" in raw_text:
        raise ValidationDomainError("The CSV file is not plain text (UTF-8)")
    clean_text = raw_text.lstrip("\ufeff").strip()
    if not clean_text:
        raise ValidationDomainError("CSV content cannot be empty")
    reader = csv.DictReader(io.StringIO(clean_text))
    if not reader.fieldnames:
        raise ValidationDomainError("CSV header row is missing")
    rows: list[dict[str, str]] = []
    for raw_row in reader:
        normalized = {
            (k or "").strip().lower().replace(" ", "_"): (v or "").strip()
            for k, v in raw_row.items()
            if k is not None
        }
        if any(normalized.values()):
            rows.append(normalized)
    if not rows:
        raise ValidationDomainError("CSV contains no data rows")
    return rows


def _parse_decimal(
    raw: str, *, field: str, row_num: int, default: Decimal | None = None
) -> Decimal:
    if not raw:
        if default is not None:
            return default
        raise ValidationDomainError(f"Row {row_num}: '{field}' is required")
    try:
        val = Decimal(raw)
    except InvalidOperation as exc:
        raise ValidationDomainError(
            f"Row {row_num}: invalid decimal '{raw}' for '{field}'"
        ) from exc
    if not val.is_finite():
        raise ValidationDomainError(f"Row {row_num}: invalid decimal '{raw}' for '{field}'")
    if val < Decimal("0"):
        raise ValidationDomainError(f"Row {row_num}: '{field}' cannot be negative")
    return val


def _parse_price(
    raw: str, *, field: str, row_num: int, default: Decimal | None = None
) -> Decimal:
    """Price, cost or stock threshold of a product: numeric(14, 4)."""
    val = _parse_decimal(raw, field=field, row_num=row_num, default=default)
    if val >= PRICE_LIMIT or quantize_cost(val) >= PRICE_LIMIT:
        raise ValidationDomainError(f"Row {row_num}: '{field}' is too large")
    return quantize_cost(val)


def _parse_name(raw: str, *, field: str, row_num: int, max_length: int) -> str:
    try:
        return clean_name(raw, max_length=max_length)
    except ValueError as exc:
        raise ValidationDomainError(f"Row {row_num}: '{field}': {exc}") from exc


def _parse_bool(raw: str, default: bool = False) -> bool:
    if not raw:
        return default
    return raw.lower() in {"1", "true", "yes", "y"}


def _parse_flag(r: dict[str, str], name: str, *, row_num: int) -> bool:
    """Yes or no; a typing error must not switch a control off without a word."""
    raw = r.get(name, "").lower()
    if raw not in {"", "0", "1", "true", "false", "yes", "no", "y", "n"}:
        raise ValidationDomainError(f"Row {row_num}: '{name}' must be true or false")
    return _parse_bool(raw)


def _parse_batch(r: dict[str, str], *, quantity: Decimal, row_num: int) -> list[BatchIn] | None:
    """The batch of an opening stock row; None when the three columns are empty."""
    typed = {name: r.get(name) or None for name in ("batch_no", "mfg_date", "expiry_date")}
    if not any(typed.values()):
        return None
    for name in ("mfg_date", "expiry_date"):
        value = typed[name]
        if value is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value, re.ASCII):
            raise ValidationDomainError(
                f"Row {row_num}: '{name}' must be a date like 2027-03-31, not '{value[:40]}'"
            )
    try:
        return [BatchIn.model_validate({**typed, "quantity": quantity})]
    except ValidationError as exc:
        error = exc.errors(include_url=False, include_context=False, include_input=False)[0]
        where = f"'{error['loc'][0]}': " if error["loc"] else ""
        raise ValidationDomainError(
            f"Row {row_num}: {where}{error['msg'].removeprefix('Value error, ')}"
        ) from exc


def _to_batch_out(
    batch: OpeningImportBatch, username: str, je_number: str | None
) -> OpeningImportBatchOut:
    return OpeningImportBatchOut(
        id=batch.id,
        batch_code=batch.batch_code,
        import_type=batch.import_type,
        file_name=batch.file_name,
        as_of_date=batch.as_of_date,
        row_count=batch.row_count,
        total_value=batch.total_value,
        journal_entry_id=batch.journal_entry_id,
        journal_entry_number=je_number,
        summary=batch.summary,
        imported_by=batch.imported_by,
        imported_by_username=username,
        created_at=batch.created_at,
    )


def import_products_csv(
    db: Session,
    payload: CsvTextImportRequest,
    *,
    actor_id: uuid.UUID,
    idempotency_key: str | None = None,
    can_create_brand: bool = False,
) -> OpeningImportBatchOut:
    """One-time setup CSV import for catalogue products (auto-creates categories & units).

    Brands follow the item-form rules: known names match ignoring case and spacing, unknown
    names are created only with ``can_create_brand``, inactive brands are refused.
    """
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    cached = acquire_idempotency_guard(
        db, scope="setup_import_products", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return OpeningImportBatchOut.model_validate(cached)

    rows = _parse_csv_rows(payload.csv_content)
    lock_skus(db)
    lock_categories(db)
    lock_brands(db)
    existing_skus = {
        s.lower() for s in db.scalars(select(InventoryItem.sku)).all()
    }
    # The same name can exist at both levels: the top-level category wins.
    categories_by_name = {
        match_key(c.name): c
        for c in sorted(db.scalars(select(Category)).all(), key=lambda c: c.parent_id is None)
    }
    sys_settings = get_system_settings(db)
    allowed_units = {u.lower() for u in (sys_settings.allowed_units or [])}

    seen_skus: set[str] = set()
    created_items: list[InventoryItem] = []
    selling_prices: list[Decimal | None] = []

    for idx, r in enumerate(rows, start=2):
        sku = r.get("sku", "").strip()
        name = r.get("name", "").strip()
        raw_type = r.get("item_type", "").strip().lower() or ItemType.GOODS.value
        if not sku or not name:
            raise ValidationDomainError(f"Row {idx}: 'sku' and 'name' are required")
        name = _parse_name(name, field="name", row_num=idx, max_length=160)
        if sku.lower() in seen_skus:
            raise ValidationDomainError(f"Row {idx}: duplicate SKU '{sku}' in CSV")
        if sku.lower() in existing_skus:
            raise ConflictError(f"Row {idx}: SKU '{sku}' already exists in inventory")
        seen_skus.add(sku.lower())

        parsed_type = ITEM_TYPE_ALIASES.get(raw_type)
        if parsed_type is None:
            raise ValidationDomainError(
                f"Row {idx}: invalid item_type '{raw_type}' for SKU '{sku}'"
            )

        cat_id: uuid.UUID | None = None
        cat_name = r.get("category", "").strip()
        if cat_name:
            cat_name = _parse_name(cat_name, field="category", row_num=idx, max_length=96)
            cat = categories_by_name.get(match_key(cat_name))
            if cat is None:
                cat = add_category(db, cat_name)
                categories_by_name[match_key(cat_name)] = cat
            cat_id = cat.id

        try:
            brand = resolve_brand(
                db,
                brand_text=r.get("brand"),
                can_create=can_create_brand,
                actor_id=actor_id,
            )
        except AppError as exc:
            exc.message = f"Row {idx}: {exc.message}"
            raise

        unit = (
            r.get("unit_of_measure", "").strip().lower()
            or ("service" if parsed_type == ItemType.SERVICE else "pcs")
        )
        if unit not in allowed_units:
            add_allowed_unit(db, unit=unit, actor_id=actor_id)
            allowed_units.add(unit)

        min_thresh = _parse_price(
            r.get("min_stock_threshold", ""),
            field="min_stock_threshold",
            row_num=idx,
            default=Decimal("0"),
        )
        unit_cost = _parse_price(
            r.get("unit_cost", ""),
            field="unit_cost",
            row_num=idx,
            default=Decimal("0"),
        )
        selling_raw = r.get("selling_price", "").strip()
        selling_price = (
            _parse_price(selling_raw, field="selling_price", row_num=idx)
            if selling_raw
            else None
        )
        default_ser = parsed_type in {ItemType.CUSTOM_MODULE, ItemType.FINISHED_DEVICE}
        is_serialized = (
            False
            if parsed_type == ItemType.SERVICE
            else _parse_bool(r.get("is_serialized", ""), default=default_ser)
        )

        track_batch = _parse_flag(r, "track_batch", row_num=idx)
        track_expiry = _parse_flag(r, "track_expiry", row_num=idx)
        if (track_batch or track_expiry) and (
            parsed_type is not ItemType.GOODS or is_serialized
        ):
            raise ValidationDomainError(
                f"Row {idx}: only goods without serial numbers can track batches or expiry "
                f"dates ('{sku}')"
            )

        item = InventoryItem(
            sku=sku,
            name=name,
            item_type=parsed_type.value,
            category_id=cat_id,
            brand_id=brand.id if brand is not None else None,
            supplier=r.get("supplier") or None,
            part_number=r.get("part_number") or None,
            unit_of_measure=unit,
            min_stock_threshold=min_thresh,
            unit_cost=unit_cost,
            is_serialized=is_serialized,
            track_batch=track_batch,
            track_expiry=track_expiry,
            description=r.get("description") or None,
            notes=r.get("notes") or None,
        )
        db.add(item)
        created_items.append(item)
        selling_prices.append(selling_price)

    assert_skus_not_barcodes(db, seen_skus)
    batch_code = next_sequence_codes(db, prefix="IMP-PROD", count=1, width=5)[0]
    actor = db.get(User, actor_id)
    batch = OpeningImportBatch(
        batch_code=batch_code,
        import_type=OpeningImportType.PRODUCTS.value,
        file_name=payload.file_name or "products.csv",
        as_of_date=payload.as_of_date or date.today(),
        row_count=len(created_items),
        total_value=Decimal("0"),
        summary={"skus": [i.sku for i in created_items[:50]]},
        imported_by=actor_id,
    )
    db.add(batch)
    db.flush()
    add_first_prices(
        db,
        {i.id: price for i, price in zip(created_items, selling_prices, strict=True)},
        actor_id=actor_id,
    )
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.import_products",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={"batch_code": batch_code, "count": len(created_items)},
    )
    out = _to_batch_out(batch, actor.username if actor else "", None)
    store_idempotency_result(
        db,
        scope="setup_import_products",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out


def import_opening_stock_csv(
    db: Session,
    payload: CsvTextImportRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> OpeningImportBatchOut:
    """Import opening stock per warehouse with StockMovements and balanced GL JE (zero PO/Bill).

    Branches: every row's location must be in scope. With one active branch the locations
    must belong to it (a location of a branch the user cannot access: 404, of another
    accessible branch: 422) and a row without a code uses the branch's default location;
    under 'All branches' (group users) rows may span branches. Journal lines are split per
    location branch; the header sits on the active branch, the only branch of the rows, or the
    head office for a multi-branch import.
    """
    req_hash = hash_request_payload(
        {
            "branch_id": str(scope.active_branch_id) if scope.active_branch_id else "all",
            **payload.model_dump(mode="json"),
        }
    )
    cached = acquire_idempotency_guard(
        db, scope="setup_import_opening_stock", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return OpeningImportBatchOut.model_validate(cached)

    bootstrap_accounting_defaults(db)
    sys_settings = get_system_settings(db)
    if (
        sys_settings.default_inventory_account_id is None
        or sys_settings.default_opening_equity_account_id is None
    ):
        raise ValidationDomainError(
            "Default Inventory or Opening Equity accounts are not configured"
        )

    as_of_date = payload.as_of_date or date.today()
    rows = _parse_csv_rows(payload.csv_content)

    items_by_sku = {
        i.sku.lower(): i for i in db.scalars(select(InventoryItem)).all()
    }
    locs_by_code = {
        loc.code.upper(): loc for loc in db.scalars(select(Location)).all()
    }

    parsed_lines: list[tuple[InventoryItem, Location, Decimal, Decimal, list[str], str | None]] = []
    # Row number and batch of each parsed line.
    typed_batches: list[tuple[int, list[BatchIn] | None]] = []
    for idx, r in enumerate(rows, start=2):
        sku = r.get("sku", "").strip()
        raw_code = (r.get("warehouse_code") or r.get("location_code") or "").strip().upper()
        if raw_code:
            wh_code = raw_code
        elif scope.active_branch_id is not None:
            wh_code = default_location_for_branch(db, scope.active_branch_id).code.upper()
        else:
            wh_code = "MAIN"
        if not sku:
            raise ValidationDomainError(f"Row {idx}: 'sku' is required")
        item = items_by_sku.get(sku.lower())
        if item is None:
            raise NotFoundError(f"Row {idx}: item SKU '{sku}' not found")
        if item.is_archived:
            raise ValidationDomainError(
                f"Row {idx}: archived item '{sku}' cannot receive opening stock"
            )
        if item.item_type == ItemType.SERVICE.value:
            raise ValidationDomainError(
                f"Row {idx}: service item '{sku}' cannot hold warehouse stock"
            )

        loc = locs_by_code.get(wh_code)
        if loc is None or not loc.is_active or not can_access_branch(scope, loc.branch_id):
            raise NotFoundError(f"Row {idx}: active warehouse code '{wh_code}' not found")
        if scope.active_branch_id is not None and loc.branch_id != scope.active_branch_id:
            raise ValidationDomainError(
                f"Row {idx}: location '{loc.code}' belongs to another branch than the active one"
            )

        qty = _parse_decimal(r.get("quantity", ""), field="quantity", row_num=idx)
        validate_quantity_for_item(item, qty)
        cost_raw = r.get("unit_cost", "").strip()
        cost = (
            _parse_decimal(cost_raw, field="unit_cost", row_num=idx)
            if cost_raw
            else item.unit_cost
        )
        serial_raw = r.get("serial_numbers", "").strip()
        serials = [
            s.strip()
            for s in serial_raw.replace("|", ";").split(";")
            if s.strip()
        ] if serial_raw else []
        cleaned_serials = validate_received_serials(
            db, item=item, quantity=qty, serial_numbers=serials, actor_id=actor_id
        )
        parsed_lines.append(
            (item, loc, qty, quantize_cost(cost), cleaned_serials, r.get("notes") or None)
        )
        typed_batches.append((idx, _parse_batch(r, quantity=qty, row_num=idx)))

    # Lock all balances deterministically
    for item, loc, _q, _c, _s, _n in sorted(
        parsed_lines, key=lambda x: (str(x[0].id), str(x[1].id))
    ):
        lock_or_create_balance(db, item_id=item.id, location_id=loc.id)
    lock_item_costs(db, (line[0].id for line in parsed_lines))

    batch_code = next_sequence_codes(db, prefix="OPEN-STK", count=1, width=5)[0]
    # Keyed by (inventory account, location branch) so each branch's stock lands on its branch.
    debit_by_inventory_account: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = defaultdict(Decimal)
    value_by_branch: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    total_value = Decimal("0")
    created_movements = []

    for (item, loc, qty, cost, cleaned_serials, line_notes), (row_num, typed) in zip(
        parsed_lines, typed_batches, strict=True
    ):
        try:
            # Expired goods are counted in too, to be written off properly.
            batches = batch_service.arrivals(
                db,
                item,
                typed,
                batch_service.BaseLine(qty),
                actor_id=actor_id,
                allow_expired=True,
            )
        except AppError as exc:
            exc.message = f"Row {row_num}: {exc.message}"
            raise
        update_weighted_average_cost(
            db, item=item, added_qty=qty, incoming_unit_cost=cost, location_id=loc.id
        )
        line_val = quantize_cost(qty * cost)
        movement = apply_stock_movement(
            db,
            item=item,
            location_id=loc.id,
            quantity_delta=qty,
            movement_type=MovementType.OPENING_BALANCE,
            performed_by=actor_id,
            dest_location_id=loc.id,
            reference_type=MovementReferenceType.OPENING,
            reference_id=batch_code,
            unit_cost=cost,
            total_cost=line_val,
            reason=line_notes or f"Opening stock setup {batch_code} at {loc.code}",
            lock_already_held=True,
            batches=batches,
        )
        created_movements.append(movement)
        create_received_serial_units(
            db,
            item=item,
            location=loc,
            quantity=qty,
            serial_numbers=cleaned_serials,
            source_movement_id=movement.id,
            actor_id=actor_id,
        )
        inv_acc_id = (
            item.inventory_account_id
            or loc.inventory_account_id
            or sys_settings.default_inventory_account_id
        )
        if line_val > Decimal("0"):
            key = (inv_acc_id, loc.branch_id)
            debit_by_inventory_account[key] = quantize_money(
                debit_by_inventory_account[key] + line_val
            )
            value_by_branch[loc.branch_id] = quantize_money(
                value_by_branch[loc.branch_id] + line_val
            )
            total_value = quantize_money(total_value + line_val)

    je_id: uuid.UUID | None = None
    je_number: str | None = None
    if total_value > Decimal("0"):
        line_branches = {b for b, amt in value_by_branch.items() if amt > Decimal("0")}
        if scope.active_branch_id is not None:
            header_branch_id = scope.active_branch_id
        elif len(line_branches) == 1:
            header_branch_id = next(iter(line_branches))
        else:
            header_branch_id = default_branch_id(db)
        je_lines = [
            JournalLineInput(
                account_id=acc_id,
                debit=amt,
                branch_id=line_branch_id,
                description=f"Opening stock valuation ({batch_code})",
            )
            for (acc_id, line_branch_id), amt in debit_by_inventory_account.items()
            if amt > Decimal("0")
        ]
        je_lines.extend(
            JournalLineInput(
                account_id=sys_settings.default_opening_equity_account_id,
                credit=amt,
                branch_id=line_branch_id,
                description=f"Opening stock equity offset ({batch_code})",
            )
            for line_branch_id, amt in value_by_branch.items()
            if amt > Decimal("0")
        )
        je = create_and_post_journal_entry(
            db,
            entry_date=as_of_date,
            memo=f"One-time opening warehouse stock import {batch_code} (no PO/Bill created)",
            lines=je_lines,
            source_type=JournalSourceType.OPENING_STOCK,
            source_id=batch_code,
            source_reference=batch_code,
            actor_id=actor_id,
            branch_id=header_branch_id,
            is_opening=True,
            post_immediately=True,
            commit=False,
        )
        je_id = je.id
        je_number = je.entry_number
        for mov in created_movements:
            mov.journal_entry_id = je.id

    if sys_settings.accounting_go_live_date is None:
        sys_settings.accounting_go_live_date = as_of_date

    actor = db.get(User, actor_id)
    batch = OpeningImportBatch(
        batch_code=batch_code,
        import_type=OpeningImportType.OPENING_STOCK.value,
        file_name=payload.file_name or "opening_stock.csv",
        as_of_date=as_of_date,
        row_count=len(parsed_lines),
        total_value=total_value,
        journal_entry_id=je_id,
        summary={
            "warehouses": sorted({loc.code for _i, loc, _q, _c, _s, _n in parsed_lines}),
            "journal_entry_number": je_number,
        },
        imported_by=actor_id,
    )
    db.add(batch)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.import_opening_stock",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={
            "batch_code": batch_code,
            "rows": len(parsed_lines),
            "total_value": str(total_value),
            "journal_entry_number": je_number,
        },
    )
    out = _to_batch_out(batch, actor.username if actor else "", je_number)
    store_idempotency_result(
        db,
        scope="setup_import_opening_stock",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out


def import_opening_account_balances(
    db: Session,
    payload: OpeningAccountBalanceImportRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> OpeningImportBatchOut:
    """One-time opening GL account balances import balanced via Opening Balance Equity.

    Posts on the active write branch (422 under 'All branches')."""
    branch_id = scope.require_write_branch()
    req_hash = hash_request_payload(
        {"branch_id": str(branch_id), **payload.model_dump(mode="json")}
    )
    cached = acquire_idempotency_guard(
        db, scope="setup_import_opening_accounts", key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return OpeningImportBatchOut.model_validate(cached)

    bootstrap_accounting_defaults(db)
    sys_settings = get_system_settings(db)
    if sys_settings.default_opening_equity_account_id is None:
        raise ValidationDomainError("Default Opening Balance Equity account missing")

    row_inputs: list[OpeningAccountRowInput] = list(payload.rows)
    if payload.csv_content:
        csv_rows = _parse_csv_rows(payload.csv_content)
        for idx, r in enumerate(csv_rows, start=2):
            code = r.get("account_code", "").strip()
            if not code:
                raise ValidationDomainError(f"Row {idx}: 'account_code' is required")
            d = _parse_decimal(
                r.get("debit", ""), field="debit", row_num=idx, default=Decimal("0")
            )
            c = _parse_decimal(
                r.get("credit", ""), field="credit", row_num=idx, default=Decimal("0")
            )
            row_inputs.append(
                OpeningAccountRowInput(
                    account_code=code,
                    debit=d,
                    credit=c,
                    description=r.get("description") or None,
                )
            )

    if not row_inputs:
        raise ValidationDomainError("Provide CSV rows or account balance rows to import")

    accounts_by_code = {
        a.code.upper(): a for a in db.scalars(select(Account)).all()
    }
    je_lines: list[JournalLineInput] = []
    sum_debit = Decimal("0")
    sum_credit = Decimal("0")

    for idx, row in enumerate(row_inputs, start=1):
        acc = accounts_by_code.get(row.account_code.strip().upper())
        if acc is None or not acc.is_active:
            raise NotFoundError(f"Row {idx}: active account '{row.account_code}' not found")
        if acc.account_subtype in SUBLEDGER_CONTROL_SUBTYPES:
            raise ValidationDomainError(
                f"Row {idx}: '{acc.code} - {acc.name}' is a control account carried by a "
                "subledger; import its opening balance as opening invoices, bills, vendor "
                "advances or the opening stock import instead"
            )
        d = quantize_money(row.debit)
        c = quantize_money(row.credit)
        if d == Decimal("0") and c == Decimal("0"):
            continue
        if d > Decimal("0") and c > Decimal("0"):
            raise ValidationDomainError(
                f"Row {idx} ({acc.code}): provide either debit or credit, not both"
            )
        sum_debit += d
        sum_credit += c
        je_lines.append(
            JournalLineInput(
                account_id=acc.id,
                debit=d,
                credit=c,
                description=row.description or f"Opening balance — {acc.code} {acc.name}",
            )
        )

    if not je_lines:
        raise ValidationDomainError("At least one non-zero opening balance row is required")

    diff = quantize_money(sum_debit - sum_credit)
    if diff != Decimal("0"):
        if not payload.auto_balance_opening_equity:
            raise ValidationDomainError(
                f"Opening balances do not balance (Debits {sum_debit} vs Credits {sum_credit})"
            )
        if diff > Decimal("0"):
            je_lines.append(
                JournalLineInput(
                    account_id=sys_settings.default_opening_equity_account_id,
                    credit=diff,
                    description="Auto-balancing Opening Balance Equity offset",
                )
            )
            sum_credit += diff
        else:
            je_lines.append(
                JournalLineInput(
                    account_id=sys_settings.default_opening_equity_account_id,
                    debit=abs(diff),
                    description="Auto-balancing Opening Balance Equity offset",
                )
            )
            sum_debit += abs(diff)

    batch_code = next_sequence_codes(db, prefix="OPEN-GL", count=1, width=5)[0]
    je = create_and_post_journal_entry(
        db,
        entry_date=payload.as_of_date,
        memo=f"One-time opening account balances import ({batch_code})",
        lines=je_lines,
        source_type=JournalSourceType.OPENING_BALANCE,
        source_id=batch_code,
        source_reference=batch_code,
        actor_id=actor_id,
        branch_id=branch_id,
        is_opening=True,
        post_immediately=True,
        commit=False,
    )
    if sys_settings.accounting_go_live_date is None:
        sys_settings.accounting_go_live_date = payload.as_of_date

    actor = db.get(User, actor_id)
    batch = OpeningImportBatch(
        batch_code=batch_code,
        import_type=OpeningImportType.OPENING_ACCOUNTS.value,
        file_name=payload.file_name or "opening_accounts.csv",
        as_of_date=payload.as_of_date,
        row_count=len(je_lines),
        total_value=quantize_money(sum_debit),
        journal_entry_id=je.id,
        summary={"journal_entry_number": je.entry_number, "auto_balanced_diff": str(diff)},
        imported_by=actor_id,
    )
    db.add(batch)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.import_opening_accounts",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={"batch_code": batch_code, "total": str(sum_debit), "je": je.entry_number},
    )
    out = _to_batch_out(batch, actor.username if actor else "", je.entry_number)
    store_idempotency_result(
        db,
        scope="setup_import_opening_accounts",
        key=idempotency_key,
        request_hash=req_hash,
        status_code=201,
        response_body=out.model_dump(mode="json"),
        actor_id=actor_id,
    )
    db.commit()
    return out


def list_opening_import_batches(
    db: Session, *, scope: BranchScope
) -> list[OpeningImportBatchOut]:
    """Batches whose journal is on a branch in scope, plus product imports (no journal)."""
    rows = db.scalars(
        select(OpeningImportBatch)
        .options(joinedload(OpeningImportBatch.journal_entry))
        .outerjoin(JournalEntry, JournalEntry.id == OpeningImportBatch.journal_entry_id)
        .where(
            OpeningImportBatch.journal_entry_id.is_(None) | scope.clause(JournalEntry.branch_id)
        )
        .order_by(OpeningImportBatch.created_at.desc())
        .limit(100)
    ).all()
    user_ids = {b.imported_by for b in rows}
    users = (
        {
            u.id: u.username
            for u in db.scalars(select(User).where(User.id.in_(list(user_ids)))).all()
        }
        if user_ids
        else {}
    )
    return [
        _to_batch_out(
            b,
            users.get(b.imported_by, ""),
            b.journal_entry.entry_number if b.journal_entry else None,
        )
        for b in rows
    ]
