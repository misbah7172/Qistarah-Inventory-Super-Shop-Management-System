"""Packs and barcodes from a CSV file, and the export in the same form.

One row is a pack, a code, or both. The file only adds: what is there already stays as it is, so
the same file can be loaded again.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, NamedTuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, ValidationDomainError
from app.core.sql import in_array
from app.domain.barcodes import (
    BARCODE_LENGTH,
    BarcodeKind,
    clean_scan,
    guess_kind,
    is_digits,
    is_gtin,
    scan_key,
)
from app.domain.branch_scope import BranchScope
from app.domain.enums import ItemType, OpeningImportType
from app.domain.pricing import business_today
from app.models.accounting import OpeningImportBatch
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem, ItemUnit
from app.reports.inventory_reports import dict_rows_to_csv
from app.schemas.accounting import CsvTextImportRequest, ImportCheckOut, OpeningImportBatchOut
from app.schemas.units import ItemUnitCreateRequest, clean_unit_code
from app.services.audit_service import record_audit
from app.services.barcode_service import (
    NewCode,
    add_item_codes,
    check_not_scale_label,
    check_number,
    clean_new_code,
    in_use_message,
    owned_by_item,
    stored_scale_formats,
)
from app.services.catalogue_service import lock_skus
from app.services.csv_files import CsvRow, csv_flag, csv_number, csv_text, is_scientific
from app.services.idempotency_service import acquire_idempotency_guard, hash_request_payload
from app.services.opening_import_common import (
    ImportPlan,
    ItemFinder,
    Row,
    finish,
    limited,
    read_only,
)
from app.services.sequence_service import next_sequence_codes
from app.services.unit_service import add_item_units, usable_factor

IMPORT_SCOPE = "setup_import_barcodes"
COLUMNS = (
    "sku", "name", "unit", "unit_factor", "barcode", "kind", "primary", "buy_default",
    "sell_default",
)
FACTOR_LIMIT = Decimal(10) ** 8  # numeric(14, 6)
ON_ITEM_PAGE = "change it on the item page"


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


class _Stored(NamedTuple):
    """An active code in the database, with the item it belongs to (None: serial, shipment)."""

    item_id: uuid.UUID | None
    unit_id: uuid.UUID | None
    kind: str | None
    is_primary: bool
    message: str | None


@dataclass
class _Pack:
    """A pack that the file adds."""

    item: InventoryItem
    code: str
    factor: Decimal
    line: int
    buy: bool = False
    sell: bool = False


@dataclass
class _Code:
    item: InventoryItem
    unit: str | None  # code of the pack; None = base unit
    value: str
    kind: BarcodeKind
    is_primary: bool


def _check_spreadsheet(value: str, kind: BarcodeKind | None) -> None:
    """Refuse numbers that a spreadsheet has damaged."""
    if is_scientific(value):
        raise ValidationDomainError(
            f"'{value}' is a long number that the spreadsheet shortened. Format the column as "
            "text and scan the code again"
        )
    if not is_digits(value):
        return
    if len(value) >= 16 and not value[15:].strip("0"):
        raise ValidationDomainError(
            f"The last digits of {value} were lost: a spreadsheet keeps only 15. Format the "
            "column as text and scan the code again"
        )
    if kind in (BarcodeKind.INTERNAL, BarcodeKind.LEGACY) or len(value) not in (7, 9, 10, 11):
        return
    full = value.zfill(8 if len(value) == 7 else 12)
    if is_gtin(full):
        raise ValidationDomainError(
            f"A zero at the start seems to be missing: {full}. Correct it, or write 'internal' "
            "under kind when the number is right"
        )


def _kind(raw: str) -> BarcodeKind:
    try:
        return BarcodeKind(raw.lower())
    except ValueError as exc:
        raise ValidationDomainError(
            "'kind' must be manufacturer, internal or legacy, or stay empty"
        ) from exc


class _BarcodePlan(ImportPlan):
    def __init__(self, db: Session, content: str, *, scope: BranchScope, lock: bool) -> None:
        super().__init__()
        self.db, self.scope = db, scope
        self.items: dict[uuid.UUID, InventoryItem] = {}
        self.packs: dict[tuple[uuid.UUID, str], _Pack] = {}
        self.codes: list[_Code] = []
        self.unchanged = 0
        self.empty = 0
        rows = self.read(content, columns=COLUMNS, required=("sku",))
        if not rows:
            return
        self._load(rows, lock=lock)
        # Scan key -> row of the file; product (and pack) -> row with the "yes".
        self.seen: dict[str, int] = {}
        self.primary: dict[tuple[uuid.UUID, str | None], int] = {}
        for source in rows:
            row = Row(self, source, ignored=("name",))
            item_id = self.finder.find(row)
            if item_id is not None:
                self._read(row, self.items[item_id])
        self._first_code_is_primary()
        for text, count in (
            ("New packs", len(self.packs)),
            ("New barcodes", len(self.codes)),
            ("Barcodes that are there already", self.unchanged),
            ("Rows without a barcode or pack, left out", self.empty),
        ):
            if count:
                self.notes.append(f"{text}: {count}")

    # ---------------------------------------------------------------- lookups

    def _load(self, rows: list[CsvRow], *, lock: bool) -> None:
        db = self.db
        if lock:
            lock_skus(db)
        self.finder = ItemFinder(db, rows)
        ids = set(self.finder.ids.values())
        items = (
            select(InventoryItem)
            .where(in_array(InventoryItem.id, ids))
            .order_by(InventoryItem.id)
            .execution_options(populate_existing=True)
        )
        if lock:
            items = items.with_for_update(of=InventoryItem)
        self.items = {i.id: i for i in db.scalars(items)}
        self.formats = stored_scale_formats(db, hold=lock)
        self.stored_packs = {
            (u.item_id, u.unit_code): u
            for u in db.scalars(
                select(ItemUnit)
                .where(in_array(ItemUnit.item_id, ids))
                .execution_options(populate_existing=True)
            )
        }
        # The pack of a product that is the default, stored or from the file.
        self.defaults: dict[tuple[uuid.UUID, str], str] = {}
        for (item_id, unit), pack in self.stored_packs.items():
            if pack.is_purchase_default:
                self.defaults[item_id, "buy_default"] = unit
            if pack.is_sale_default:
                self.defaults[item_id, "sell_default"] = unit
        values = {clean_scan(csv_text(r.cells.get("barcode", ""))) for r in rows} - {""}
        self.stored: dict[str, _Stored] = {}
        self.switched_off: set[str] = set()
        for r in db.execute(
            select(
                Barcode.scan_key, Barcode.barcode_value, Barcode.is_active, Barcode.item_id,
                Barcode.item_unit_id, Barcode.barcode_kind, Barcode.is_primary,
                InventoryItem.sku, InventoryItem.name, InventoryItem.is_archived,
                ItemUnit.unit_code,
            )
            .outerjoin(InventoryItem, InventoryItem.id == Barcode.item_id)
            .outerjoin(ItemUnit, ItemUnit.id == Barcode.item_unit_id)
            .where(
                or_(
                    in_array(Barcode.scan_key, {scan_key(v) for v in values}) & Barcode.is_active,
                    in_array(Barcode.barcode_value, values),
                )
            )
        ):
            if not r.is_active:
                self.switched_off.add(r.barcode_value)
                continue
            message = None
            if r.item_id is not None:
                message = owned_by_item(
                    r.barcode_value, sku=r.sku, name=r.name, unit_code=r.unit_code,
                    is_archived=r.is_archived,
                )
            self.stored[r.scan_key] = _Stored(
                r.item_id, r.item_unit_id, r.barcode_kind, r.is_primary, message
            )
        self.skus = {
            sku: item_id
            for sku, item_id in db.execute(
                select(func.lower(InventoryItem.sku), InventoryItem.id).where(
                    in_array(func.lower(InventoryItem.sku), {v.lower() for v in values})
                )
            ).tuples()
        }
        self.has_primary = {
            (item_id, unit_id)
            for item_id, unit_id in db.execute(
                select(Barcode.item_id, Barcode.item_unit_id).where(
                    in_array(Barcode.item_id, ids), Barcode.is_primary
                )
            ).tuples()
        }

    # ------------------------------------------------------------------- rows

    def _read(self, row: Row, item: InventoryItem) -> None:
        unit = row.cell("unit", clean_unit_code)
        if unit == item.unit_of_measure.strip().lower():
            unit = None
        factor = row.cell(
            "unit_factor",
            lambda raw: csv_number(raw, "unit_factor", places=6, limit=FACTOR_LIMIT),
        )
        buy = row.cell("buy_default", lambda raw: csv_flag(raw, "buy_default"))
        sell = row.cell("sell_default", lambda raw: csv_flag(raw, "sell_default"))
        primary = row.cell("primary", lambda raw: csv_flag(raw, "primary"))
        kind = row.cell("kind", _kind)
        has_code = bool(row.text("barcode"))
        if not row.ok:
            return
        if unit is None:
            if factor not in (None, Decimal("1")):
                row.problem(
                    f"{item.unit_of_measure} is the base unit of '{item.sku}'; write the pack "
                    "under 'unit'",
                    "unit_factor",
                )
            if buy or sell:
                row.problem("Only a pack can be the default for buying or selling")
            if not has_code:
                self.empty += 1
        elif (stored := self.stored_packs.get((item.id, unit))) is not None:
            self._known_pack(row, item, stored, factor, buy=buy, sell=sell, has_code=has_code)
        else:
            self._new_pack(row, item, unit, factor, buy=bool(buy), sell=bool(sell))
        if has_code and row.ok:
            row.attempt(lambda: self._read_code(row, item, unit, kind, primary), "barcode")

    def _known_pack(
        self, row: Row, item: InventoryItem, pack: ItemUnit, factor: Decimal | None, *,
        buy: bool | None, sell: bool | None, has_code: bool,
    ) -> None:
        if factor is not None and factor != pack.factor_to_base:
            row.problem(
                ConflictError(
                    f"{pack.unit_code.capitalize()} of '{item.sku}' is "
                    f"{_plain(pack.factor_to_base)} {item.unit_of_measure}, not {_plain(factor)}"
                ),
                "unit_factor",
            )
        for column, typed, is_default in (
            ("buy_default", buy, pack.is_purchase_default),
            ("sell_default", sell, pack.is_sale_default),
        ):
            if typed is not None and typed != is_default:
                row.problem(
                    f"{pack.unit_code.capitalize()} of '{item.sku}' exists already with another "
                    f"'{column}'; {ON_ITEM_PAGE}",
                    column,
                )
        if not has_code:
            row.attempt(lambda: usable_factor(item, pack.unit_code, pack), "unit")

    def _new_pack(
        self, row: Row, item: InventoryItem, unit: str, factor: Decimal | None, *,
        buy: bool, sell: bool,
    ) -> None:
        if factor is None:
            row.problem(
                f"Enter how many {item.unit_of_measure} are in one {unit}", "unit_factor"
            )
            return
        if factor <= 0 or factor == 1:
            row.problem(
                f"A pack cannot be {_plain(factor)} {item.unit_of_measure}", "unit_factor"
            )
            return
        pack = self.packs.setdefault((item.id, unit), _Pack(item, unit, factor, row.line))
        if pack.factor != factor:
            row.problem(
                f"{unit.capitalize()} has {_plain(pack.factor)} {item.unit_of_measure} in row "
                f"{pack.line}, here {_plain(factor)}",
                "unit_factor",
            )
            return
        for column, typed in (("buy_default", buy), ("sell_default", sell)):
            if typed and (other := self.defaults.setdefault((item.id, column), unit)) != unit:
                row.problem(f"'{item.sku}' already has '{column}' on {other}", column)
        pack.buy |= buy
        pack.sell |= sell

    def _read_code(
        self, row: Row, item: InventoryItem, unit: str | None, kind: BarcodeKind | None,
        primary: bool | None,
    ) -> None:
        value = limited("barcode", BARCODE_LENGTH)(clean_new_code(row.text("barcode")))
        key = scan_key(value)
        if key in self.seen:
            raise ValidationDomainError(f"Barcode {value} is also in row {self.seen[key]}")
        self.seen[key] = row.line
        if primary:
            other = self.primary.setdefault((item.id, unit), row.line)
            if other != row.line:
                row.problem(f"The primary code of this unit is already in row {other}", "primary")
        pack = self.stored_packs.get((item.id, unit)) if unit is not None else None
        stored = self.stored.get(key)
        if stored is not None and stored.item_id == item.id and stored.unit_id == (
            pack.id if pack is not None else None
        ) and (unit is None or pack is not None):
            self.unchanged += 1
            if primary and not stored.is_primary:
                row.problem(f"Barcode {value} is not the primary code; {ON_ITEM_PAGE}", "primary")
            if kind is not None and kind.value != stored.kind:
                row.warn(f"Barcode {value} is known as {stored.kind}; that stays", "kind")
            return
        if stored is not None or value in self.switched_off:
            raise ConflictError(
                (stored.message if stored is not None else None)
                or in_use_message(self.db, value, scope=self.scope, can_read_items=True)
            )
        _check_spreadsheet(value, kind)
        if pack is not None:
            usable_factor(item, pack.unit_code, pack)
        check_number(value, kind)
        check_not_scale_label(value, self.formats)
        if self.skus.get(value.lower(), item.id) != item.id:
            raise ConflictError(f"{value} is the SKU of another item")
        self.codes.append(_Code(item, unit, value, kind or guess_kind(value), bool(primary)))

    def _first_code_is_primary(self) -> None:
        done = {(c.item.id, c.unit) for c in self.codes if c.is_primary}
        for code in self.codes:
            pack = self.stored_packs.get((code.item.id, code.unit)) if code.unit else None
            is_new_unit = code.unit is not None and pack is None
            has_one = not is_new_unit and (
                (code.item.id, pack.id if pack is not None else None) in self.has_primary
            )
            if (code.item.id, code.unit) not in done and not has_one:
                code.is_primary = True
                done.add((code.item.id, code.unit))


def check_barcodes_csv(
    db: Session, payload: CsvTextImportRequest, *, scope: BranchScope
) -> ImportCheckOut:
    """Everything ``import_barcodes_csv`` would refuse; saves nothing."""
    read_only(db)
    try:
        return _BarcodePlan(db, payload.csv_content, scope=scope, lock=False).check_out()
    finally:
        db.rollback()


def import_barcodes_csv(
    db: Session,
    payload: CsvTextImportRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> OpeningImportBatchOut:
    """Add the packs and codes of a file, all or none."""
    req_hash = hash_request_payload(payload.model_dump(mode="json"))
    cached = acquire_idempotency_guard(
        db, scope=IMPORT_SCOPE, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return OpeningImportBatchOut.model_validate(cached)
    plan = _BarcodePlan(db, payload.csv_content, scope=scope, lock=True)
    plan.refuse()

    packs = list(plan.packs.values())
    added = add_item_units(
        db,
        [
            (
                p.item,
                ItemUnitCreateRequest(
                    unit_code=p.code, factor_to_base=p.factor, is_purchase_default=p.buy,
                    is_sale_default=p.sell,
                ),
            )
            for p in packs
        ],
        actor_id=actor_id,
    )
    unit_ids = {key: u.id for key, u in plan.stored_packs.items()} | {
        (u.item_id, u.unit_code): u.id for u in added
    }
    add_item_codes(
        db,
        [
            NewCode(
                item=c.item,
                unit_id=unit_ids[(c.item.id, c.unit)] if c.unit is not None else None,
                unit_code=c.unit or c.item.unit_of_measure,
                value=c.value,
                kind=c.kind,
                is_primary=c.is_primary,
            )
            for c in plan.codes
        ],
        actor_id=actor_id,
    )
    batch_code = next_sequence_codes(db, prefix="IMP-BAR", count=1, width=5)[0]
    counts = {
        "packs": len(packs), "barcodes": len(plan.codes), "unchanged": plan.unchanged
    }
    batch = OpeningImportBatch(
        batch_code=batch_code,
        import_type=OpeningImportType.BARCODES.value,
        file_name=payload.file_name or "barcodes.csv",
        as_of_date=payload.as_of_date or business_today(),
        row_count=plan.row_count,
        total_value=Decimal("0"),
        summary=counts,
        imported_by=actor_id,
    )
    db.add(batch)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.import_barcodes",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={"batch_code": batch_code, **counts},
    )
    return finish(
        db, batch, scope=IMPORT_SCOPE, key=idempotency_key, request_hash=req_hash,
        actor_id=actor_id,
    )


def export_barcodes_csv(db: Session) -> str:
    """Packs and codes of all products in the form of the import file. Products without a code
    are in it too, to be filled in."""
    products = (
        InventoryItem.item_type != ItemType.SERVICE.value, InventoryItem.is_archived.is_(False)
    )
    packs: dict[uuid.UUID, dict[uuid.UUID | None, ItemUnit | None]] = {}
    for unit in db.scalars(
        select(ItemUnit)
        .join(InventoryItem, InventoryItem.id == ItemUnit.item_id)
        .where(*products)
        .order_by(ItemUnit.unit_code)
    ):
        packs.setdefault(unit.item_id, {None: None})[unit.id] = unit
    codes: dict[tuple[uuid.UUID | None, uuid.UUID | None], list[Barcode]] = {}
    for code in db.scalars(
        select(Barcode)
        .join(InventoryItem, InventoryItem.id == Barcode.item_id)
        .where(Barcode.is_active, *products)
        .order_by(Barcode.is_primary.desc(), Barcode.created_at, Barcode.barcode_value)
    ):
        codes.setdefault((code.item_id, code.item_unit_id), []).append(code)

    def yes(value: bool) -> str:
        return "yes" if value else "no"

    rows: list[dict[str, Any]] = []
    for item_id, sku, name, base in db.execute(
        select(
            InventoryItem.id, InventoryItem.sku, InventoryItem.name, InventoryItem.unit_of_measure
        )
        .where(*products)
        .order_by(InventoryItem.sku)
    ).tuples():
        for unit_id, pack in packs.get(item_id, {None: None}).items():
            found = codes.get((item_id, unit_id), [])
            if pack is not None and not pack.is_active and not found:
                continue
            line = {
                "sku": sku,
                "name": name,
                "unit": base if pack is None else pack.unit_code,
                "unit_factor": "1" if pack is None else _plain(pack.factor_to_base),
                "buy_default": None if pack is None else yes(pack.is_purchase_default),
                "sell_default": None if pack is None else yes(pack.is_sale_default),
            }
            rows += [
                {
                    **line,
                    "barcode": code.barcode_value,
                    "kind": code.barcode_kind,
                    "primary": yes(code.is_primary),
                }
                for code in found
            ] or [line]
    return dict_rows_to_csv(rows, fieldnames=list(COLUMNS))
