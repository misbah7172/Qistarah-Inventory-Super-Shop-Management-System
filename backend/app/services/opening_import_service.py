"""Opening setup from CSV files: the products, the example files and the list of imports.

The other files have their own modules: ``barcode_import_service``, ``opening_stock_service``,
``opening_stock_undo`` and ``opening_accounts_service``.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.sql import in_array
from app.domain.branch_scope import BranchScope
from app.domain.enums import ItemType, OpeningImportType
from app.domain.pricing import business_today
from app.domain.text import clean_name, match_key
from app.models.accounting import OpeningImportBatch
from app.models.catalogue import Brand, Category, InventoryItem
from app.schemas.accounting import CsvTextImportRequest, ImportCheckOut, OpeningImportBatchOut
from app.schemas.catalogue import HsCode, Sku
from app.schemas.units import clean_unit_code
from app.services.audit_service import record_audit
from app.services.brand_service import (
    add_brand,
    clean_brand_name,
    inactive_brand,
    lock_brands,
    unknown_brand,
)
from app.services.catalogue_service import (
    SERIALIZED_IS_WHOLE,
    add_category,
    lock_categories,
    lock_skus,
    skus_taken_by_codes,
)
from app.services.csv_files import (
    csv_flag,
    csv_number,
    is_scientific,
    looks_like_excel_date,
)
from app.services.idempotency_service import acquire_idempotency_guard, hash_request_payload
from app.services.opening_import_common import (
    ImportPlan,
    Row,
    batches_out,
    file_skus,
    finish,
    limited,
    read_only,
)
from app.services.price_list_service import add_first_prices
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import (
    allowed_units_of,
    append_allowed_units,
    get_system_settings,
)

PRODUCTS_SCOPE = "setup_import_products"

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

PRODUCT_COLUMNS = (
    "sku", "name", "name_bn", "item_type", "category", "brand", "supplier", "part_number",
    "unit_of_measure", "whole_units_only", "min_stock_threshold", "unit_cost", "selling_price",
    "hs_code", "vat_rate", "is_serialized", "track_batch", "track_expiry", "description", "notes",
)

TEMPLATES: dict[str, str] = {
    "products": (
        "sku,name,name_bn,item_type,category,brand,supplier,part_number,unit_of_measure,"
        "whole_units_only,min_stock_threshold,unit_cost,selling_price,hs_code,vat_rate,"
        "is_serialized,track_batch,track_expiry,description,notes\n"
        "PAN-FRY-24,Non-stick Frying Pan 24 cm,ফ্রাইং প্যান ২৪ সেমি,goods,Cookware,Kiam,"
        "Dhaka Cookware Supply,KFP-24,pcs,yes,5,650.00,950.00,7615.10,7.5,no,no,no,"
        "Induction base,\n"
        "RICE-COOK-18,Rice Cooker 1.8 L,,goods,Kitchen Appliances,Walton,Dhaka Cookware Supply,"
        "WRC-18,pcs,yes,2,1800.00,2600.00,,,yes,no,no,,\n"
        "OIL-1L,Soybean Oil 1 L,,goods,Grocery,Teer,City Group,,pcs,yes,20,160.00,185.00,,,no,"
        "yes,yes,,\n"
    ),
    "barcodes": (
        "sku,name,unit,unit_factor,barcode,kind,primary,buy_default,sell_default\n"
        "PAN-FRY-24,Non-stick Frying Pan 24 cm,,,8941234567896,manufacturer,yes,,\n"
        "PAN-FRY-24,Non-stick Frying Pan 24 cm,carton,12,18941234567893,manufacturer,yes,yes,no\n"
        "OIL-1L,Soybean Oil 1 L,,,OIL1,internal,yes,,\n"
    ),
    "opening_stock": (
        "sku,warehouse_code,quantity,unit,unit_cost,serial_numbers,batch_no,mfg_date,expiry_date,"
        "notes\n"
        "PAN-FRY-24,MAIN,2,carton,7800.00,,,,,Cost of one carton\n"
        "PAN-FRY-24,MAIN,5,,650.00,,,,,Loose pieces on the shelf\n"
        "RICE-COOK-18,MAIN,2,,1800.00,WRC-SN-001;WRC-SN-002,,,,Opening cookers with serials\n"
        "OIL-1L,MAIN,24,,160.00,,LOT-7A,2026-09-01,2027-08-31,One row per batch\n"
        "OIL-1L,MAIN,12,,160.00,,LOT-8C,2026-11-01,2027-10-31,Second batch\n"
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


# ----------------------------------------------------------------------------- products


def _typed_by(annotation: Any, column: str) -> Callable[[str], Any]:
    """The rule of the item form for a cell."""
    adapter: TypeAdapter[Any] = TypeAdapter(annotation)

    def parse(raw: str) -> Any:
        try:
            return adapter.validate_python(raw)
        except ValidationError as exc:
            message = exc.errors(include_url=False, include_context=False)[0]["msg"]
            raise ValidationDomainError(
                f"'{column}': {message.removeprefix('Value error, ')}"
            ) from exc

    return parse


_parse_sku = _typed_by(Sku, "sku")
_parse_hs_code = _typed_by(HsCode, "hs_code")


@dataclass(frozen=True)
class _Product:
    line: int
    values: dict[str, Any]
    category: str | None  # match key
    brand: str | None  # match key
    selling_price: Decimal | None


class _ProductPlan(ImportPlan):
    def __init__(self) -> None:
        super().__init__()
        self.products: list[_Product] = []
        self.categories: dict[str, Category] = {}
        self.brands: dict[str, Brand] = {}
        # Match key -> name, in the order of the file.
        self.new_categories: dict[str, str] = {}
        self.new_brands: dict[str, str] = {}
        self.new_units: list[str] = []


def _plan_products(
    db: Session, content: str, *, can_create_names: bool, lock: bool
) -> _ProductPlan:
    plan = _ProductPlan()
    rows = plan.read(content, columns=PRODUCT_COLUMNS, required=("sku", "name"))
    if not rows:
        return plan
    if lock:
        lock_skus(db)
        lock_categories(db)
        lock_brands(db)
    skus = file_skus(rows)
    existing: set[str] = set(
        db.scalars(
            select(func.lower(InventoryItem.sku)).where(
                in_array(func.lower(InventoryItem.sku), skus)
            )
        )
    )
    taken = {sku.lower(): m for sku, m in skus_taken_by_codes(db, skus).items()}
    # The same name can exist at both levels: the top-level category wins.
    plan.categories = {
        match_key(c.name): c
        for c in sorted(db.scalars(select(Category)).all(), key=lambda c: c.parent_id is None)
    }
    plan.brands = {b.name_key: b for b in db.scalars(select(Brand))}
    known_units = set(allowed_units_of(get_system_settings(db)))
    seen: dict[str, int] = {}
    for source in rows:
        row = Row(plan, source)
        sku = row.required("sku")
        if sku is not None:
            row.attempt(partial(_check_new_sku, sku, existing, taken, seen), "sku")
            seen.setdefault(sku.lower(), row.line)
        product = _read_product(plan, row, can_create_names=can_create_names)
        if product is None:
            continue
        unit = product.values["unit_of_measure"]
        if unit not in known_units:
            known_units.add(unit)
            plan.new_units.append(unit)
        plan.products.append(product)
    for label, names in (
        ("categories", plan.new_categories.values()),
        ("brands", plan.new_brands.values()),
        ("units", plan.new_units),
    ):
        if names:
            plan.notes.append(f"New {label}: {', '.join(names)}")
    return plan


def _check_new_sku(
    sku: str, existing: set[str], taken: dict[str, str], seen: dict[str, int]
) -> None:
    if is_scientific(sku) or looks_like_excel_date(sku):
        raise ValidationDomainError(
            f"'{sku}' is not a code but what a spreadsheet made of it. Format the column as text "
            "and type the code again"
        )
    _parse_sku(sku)
    key = sku.lower()
    if key in seen:
        raise ValidationDomainError(f"duplicate SKU '{sku}' in CSV (also in row {seen[key]})")
    if key in existing:
        raise ConflictError(f"SKU '{sku}' already exists in inventory")
    if key in taken:
        raise ConflictError(taken[key])


def _name(max_length: int) -> Callable[[str], str]:
    return lambda raw: clean_name(raw, max_length=max_length)


def _item_type(raw: str) -> ItemType:
    found = ITEM_TYPE_ALIASES.get(raw.lower())
    if found is None:
        raise ValidationDomainError(f"invalid item_type '{raw[:40]}'")
    return found


def _read_product(plan: _ProductPlan, row: Row, *, can_create_names: bool) -> _Product | None:
    """The values of a new item, by the rules of the item form (``create_item``)."""

    def category(raw: str) -> str:
        name = clean_name(raw, max_length=96)
        key = match_key(name)
        if key not in plan.categories and key not in plan.new_categories:
            if not can_create_names:
                raise ForbiddenError(
                    f"Category '{name}' does not exist. Permission 'categories:write' is "
                    "required to add a category"
                )
            plan.new_categories[key] = name
        return key

    def brand(raw: str) -> str:
        name = clean_brand_name(raw)
        key = match_key(name)
        known = plan.brands.get(key)
        if known is not None and not known.is_active:
            raise inactive_brand(known)
        if known is None and key not in plan.new_brands:
            if not can_create_names:
                raise unknown_brand(name)
            plan.new_brands[key] = name
        return key

    def number(column: str, **limits: Any) -> Decimal | None:
        return row.cell(column, lambda raw: csv_number(raw, column, **limits))

    def flag(column: str) -> bool | None:
        return row.cell(column, lambda raw: csv_flag(raw, column))

    row.required("name")
    item_type = row.cell("item_type", _item_type) or ItemType.GOODS
    is_service = item_type is ItemType.SERVICE
    unit = row.cell("unit_of_measure", clean_unit_code) or ("service" if is_service else "pcs")
    typed_serialized = flag("is_serialized")
    is_serialized = not is_service and (
        typed_serialized
        if typed_serialized is not None
        else item_type in {ItemType.CUSTOM_MODULE, ItemType.FINISHED_DEVICE}
    )
    whole = flag("whole_units_only")
    if is_serialized and whole is False:
        row.problem(SERIALIZED_IS_WHOLE, "whole_units_only")
    track_batch, track_expiry = bool(flag("track_batch")), bool(flag("track_expiry"))
    if (track_batch or track_expiry) and (item_type is not ItemType.GOODS or is_serialized):
        row.problem("only goods without serial numbers can track batches or expiry dates")
    vat_rate = number("vat_rate")
    if vat_rate is not None and vat_rate > 100:
        row.problem("'vat_rate' is a percentage, at most 100", "vat_rate")
    values = {
        "sku": row.text("sku"),
        "name": row.cell("name", _name(160)),
        "name_bn": row.cell("name_bn", _name(160)),
        "item_type": item_type.value,
        "supplier": row.cell("supplier", limited("supplier", 128)),
        "part_number": row.cell("part_number", limited("part_number", 128)),
        "unit_of_measure": unit,
        "whole_units_only": whole if whole is not None else is_serialized or unit == "pcs",
        "min_stock_threshold": number("min_stock_threshold") or Decimal("0"),
        "unit_cost": number("unit_cost") or Decimal("0"),
        "hs_code": row.cell("hs_code", _parse_hs_code),
        "vat_rate": vat_rate or Decimal("0"),
        "is_serialized": is_serialized,
        "track_batch": track_batch,
        "track_expiry": track_expiry,
        "description": row.text("description") or None,
        "notes": row.text("notes") or None,
    }
    product = _Product(
        line=row.line,
        values=values,
        category=row.cell("category", category),
        brand=row.cell("brand", brand),
        selling_price=number("selling_price"),
    )
    return product if row.ok else None


def check_products_csv(
    db: Session, payload: CsvTextImportRequest, *, can_create_names: bool
) -> ImportCheckOut:
    """Everything ``import_products_csv`` would refuse; saves nothing."""
    read_only(db)
    try:
        return _plan_products(
            db, payload.csv_content, can_create_names=can_create_names, lock=False
        ).check_out()
    finally:
        db.rollback()


def import_products_csv(
    db: Session,
    payload: CsvTextImportRequest,
    *,
    actor_id: uuid.UUID,
    idempotency_key: str | None = None,
    can_create_names: bool = False,
) -> OpeningImportBatchOut:
    """New catalogue products, all or none, with their categories, brands and units.

    Known categories and brands match ignoring case and spacing; new names need
    ``can_create_names`` (``categories:write``), and inactive brands are refused.
    """
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    cached = acquire_idempotency_guard(
        db, scope=PRODUCTS_SCOPE, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return OpeningImportBatchOut.model_validate(cached)

    plan = _plan_products(db, payload.csv_content, can_create_names=can_create_names, lock=True)
    plan.refuse()

    category_ids = {key: c.id for key, c in plan.categories.items()}
    for key, name in plan.new_categories.items():
        category_ids[key] = add_category(db, name).id
    brand_ids = {key: b.id for key, b in plan.brands.items()}
    for key, name in plan.new_brands.items():
        brand_ids[key] = add_brand(db, name, actor_id=actor_id, details={"source": "import"}).id
    if plan.new_units:
        append_allowed_units(db, plan.new_units, actor_id=actor_id)
    items = [
        InventoryItem(
            id=uuid.uuid4(),
            category_id=category_ids[p.category] if p.category is not None else None,
            brand_id=brand_ids[p.brand] if p.brand is not None else None,
            **p.values,
        )
        for p in plan.products
    ]
    db.add_all(items)
    db.flush()
    add_first_prices(
        db,
        {i.id: p.selling_price for i, p in zip(items, plan.products, strict=True)},
        actor_id=actor_id,
    )

    batch_code = next_sequence_codes(db, prefix="IMP-PROD", count=1, width=5)[0]
    new_names = {
        "new_categories": list(plan.new_categories.values()),
        "new_brands": list(plan.new_brands.values()),
        "new_units": plan.new_units,
    }
    batch = OpeningImportBatch(
        batch_code=batch_code,
        import_type=OpeningImportType.PRODUCTS.value,
        file_name=payload.file_name or "products.csv",
        as_of_date=payload.as_of_date or business_today(),
        row_count=len(items),
        total_value=Decimal("0"),
        summary={"skus": [i.sku for i in items[:50]], **new_names},
        imported_by=actor_id,
    )
    db.add(batch)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.import_products",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={"batch_code": batch_code, "count": len(items), **new_names},
    )
    return finish(
        db, batch, scope=PRODUCTS_SCOPE, key=idempotency_key, request_hash=req_hash,
        actor_id=actor_id,
    )


# ------------------------------------------------------------------------------ history


def list_opening_import_batches(
    db: Session, *, scope: BranchScope
) -> list[OpeningImportBatchOut]:
    """Imports of the branches in scope, and products and barcodes, which belong to all. Stock of
    several branches is only for users with all branches."""
    visible = [
        scope.clause(OpeningImportBatch.branch_id),
        and_(
            OpeningImportBatch.branch_id.is_(None),
            OpeningImportBatch.import_type.in_(
                [OpeningImportType.PRODUCTS.value, OpeningImportType.BARCODES.value]
            ),
        ),
    ]
    if scope.is_group:
        visible.append(OpeningImportBatch.branch_id.is_(None))
    return batches_out(
        db,
        db.scalars(
            select(OpeningImportBatch)
            .where(or_(*visible))
            .order_by(OpeningImportBatch.created_at.desc())
            .limit(100)
        ).all(),
    )
