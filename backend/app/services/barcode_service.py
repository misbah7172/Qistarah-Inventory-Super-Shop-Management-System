"""Barcodes: item, pack and serial codes, what a scan means, and label data.

``find_scan`` says what a scanned text stands for: an item in a unit with a quantity, a serial or
a shipment. An ordinary barcode costs one indexed query; a point of sale calls it directly.
``resolve_barcode`` adds the item, stock, serial or shipment detail for the screens.

A quantity or price that comes from a scale label is only a suggestion for the line. The document
checks unit, quantity and minimum price like for any typed line.
"""

import json
import re
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.sql import in_array
from app.domain.barcodes import (
    MAX_SCAN_LENGTH,
    UNITS_PER_KG,
    BarcodeKind,
    ScaleFormat,
    build_internal,
    clean_scan,
    guess_kind,
    has_bangla_letters,
    is_gtin,
    looks_like_gtin,
    parse_scale,
    price_label_line,
    scale_format_of,
    scale_formats,
    scan_key,
    symbology_for,
)
from app.domain.branch_scope import BranchScope
from app.domain.pricing import RETAIL_TIER_ID, business_today
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem, ItemUnit
from app.models.manufacturing import SerialUnit
from app.models.settings import SystemSetting
from app.models.shipment import Shipment
from app.schemas.barcode import (
    BarcodeCreateRequest,
    BarcodeOut,
    BarcodeResolveResponse,
    LabelOut,
    LabelTarget,
    ScanItemOut,
    ScanUnitOut,
)
from app.schemas.catalogue import ItemWithStockOut
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_location_in_scope,
    head_office_visible,
    require_head_office_scope,
)
from app.services.catalogue_service import get_item_with_stock
from app.services.inventory_service import quantize_cost
from app.services.manufacturing_service import get_serial_detail, serial_visible
from app.services.pricing_service import Pack, PriceBook
from app.services.sequence_service import next_sequence_numbers
from app.services.unit_service import lock_item

# Counter row of our own EAN-13 codes; the underscore keeps it apart from document prefixes.
INTERNAL_COUNTER = "INTERNAL_BARCODE"
KEYBOARD_HINT = "Barcode not found. Switch the keyboard to English and scan again"

# Each one costs a few queries.
MAX_QR_CANDIDATES = 10

QR_IDENTITY_KEYS = (
    "barcode",
    "barcode_value",
    "serial",
    "serial_number",
    "shipment_code",
    "shipment",
    "sku",
    "code",
    "item_code",
    "part_number",
)
# With a barcode in the text these are not tried: a deleted carton code would become one piece.
QR_ITEM_KEYS = frozenset({"sku", "code", "item_code", "part_number"})
QST_CODE_RE = re.compile(
    r"\b(QST-(?:ITM|GDS|CMP|CM|FD|FM|SHP|BATCH|SUB)-[A-Za-z0-9_-]+)\b", re.IGNORECASE
)
KV_PREFIX_RE = re.compile(r"^([A-Za-z\u00C0-\u024F_ -]{2,32}?)\s*([:=])\s*(.+)$")
KV_ENTRY_RE = re.compile(
    r"(?:^|[\{\s,;])([A-Za-z\u00C0-\u024F_ -]{2,32}?)\s*[:=]\s*\"?([^\{\}\r\n,;\"=]+)\"?"
)
_SPACES = re.compile(r"[^\S\r\n]+")


def _strip_accents(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", value) if unicodedata.category(ch) != "Mn"
    )


def _format_qr_decimal(value: object) -> str:
    text = str(value).strip()
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _sanitize_qr_value(value: str) -> str:
    """Strip newlines, quotes, and semicolons so scanner dead keys do not corrupt payloads."""
    return (
        value.replace("\r", " ")
        .replace("\n", " ")
        .replace(";", ",")
        .replace('"', "")
        .strip()
    )


def extract_qr_lookup_candidates(raw: str) -> list[str]:
    """Extract barcode/serial/SKU candidates from JSON, semicolon KV, or mangled QR text: at most
    ``MAX_QR_CANDIDATES``, without control characters."""
    clean = raw[:MAX_SCAN_LENGTH].strip()
    if not clean:
        return []

    found_by_key: dict[str, list[str]] = {}
    ordered_candidates: list[str] = []

    def add_candidate(key_norm: str, val: str) -> None:
        # JSON can hold characters the database refuses (NUL, half surrogate pairs).
        v = "".join(ch for ch in val if unicodedata.category(ch) not in ("Cc", "Cs"))
        v = v.strip().strip('"').strip("'").strip()
        if not v or v == clean or v.startswith("{"):
            return
        bucket = found_by_key.setdefault(key_norm, [])
        if v not in bucket:
            bucket.append(v)
        # Recover custom codes if US-International dead keys turned quotes/apostrophes into accents.
        stripped = _strip_accents(v)
        if stripped and stripped != v and stripped not in bucket:
            bucket.append(stripped)

    if clean.startswith("{") and clean.endswith("}"):
        try:
            parsed = json.loads(clean)
        except (ValueError, RecursionError):
            parsed = None
        if isinstance(parsed, dict):
            for k, v in parsed.items():
                if isinstance(v, (str, int, float)):
                    norm_k = _strip_accents(str(k)).lower().strip().replace(" ", "_")
                    add_candidate(norm_k, str(v))

    # Split semicolon/newline payloads first so values containing '=', ',', or URLs stay intact.
    body = clean[1:-1] if clean.startswith("{") and clean.endswith("}") else clean
    for segment in re.split(r"[\r\n;]+", body):
        seg = segment.strip()
        if not seg:
            continue
        seg_match = KV_PREFIX_RE.match(seg)
        if seg_match:
            raw_k, raw_v = seg_match.group(1), seg_match.group(3)
            norm_k = _strip_accents(raw_k).lower().strip().replace("-", "_").replace(" ", "_")
            add_candidate(norm_k, raw_v)

    # Runs of spaces would make this search quadratic.
    for match in KV_ENTRY_RE.finditer(_SPACES.sub(" ", clean)):
        raw_k, raw_v = match.group(1), match.group(2)
        norm_k = _strip_accents(raw_k).lower().strip().replace("-", "_").replace(" ", "_")
        add_candidate(norm_k, raw_v)

    has_barcode = "barcode" in found_by_key or "barcode_value" in found_by_key
    for key in QR_IDENTITY_KEYS:
        if has_barcode and key in QR_ITEM_KEYS:
            continue
        for val in found_by_key.get(key, []):
            if val not in ordered_candidates:
                ordered_candidates.append(val)

    for qst_match in () if has_barcode else QST_CODE_RE.finditer(clean):
        tok = qst_match.group(1).strip()
        if tok not in ordered_candidates and tok != clean:
            ordered_candidates.append(tok)

    return ordered_candidates[:MAX_QR_CANDIDATES]


def build_item_qr_payload(item: InventoryItem, barcode_value: str) -> str:
    """Build quote-free QR text with item details so USB/BT scanners avoid dead keys. Details that
    would make it longer than a scan may be are left out, the last ones first."""
    pairs: list[tuple[str, str]] = [
        ("barcode", barcode_value),
        ("sku", item.sku),
        ("name", item.name),
        ("type", item.item_type),
        ("unit", item.unit_of_measure),
    ]
    if item.brand:
        pairs.append(("brand", item.brand))
    if item.supplier:
        pairs.append(("supplier", item.supplier))
    if item.part_number:
        pairs.append(("part_number", item.part_number))
    if item.min_stock_threshold and item.min_stock_threshold > 0:
        pairs.append(("min_stock", _format_qr_decimal(item.min_stock_threshold)))
    if getattr(item, "is_recurring", False):
        pairs.append(("recurring", f"{item.billing_period_months or 12}m"))
    if isinstance(item.attributes, dict):
        for attr_k, attr_v in list(item.attributes.items())[:6]:
            if isinstance(attr_v, str) and attr_v.strip():
                safe_k = _strip_accents(str(attr_k)).strip().replace(";", "_").replace("=", "_")
                pairs.append((safe_k, attr_v))
    if item.description and item.description.strip():
        pairs.append(("description", item.description.strip()[:80]))

    payload = ""
    for k, v in pairs:
        value = _sanitize_qr_value(v)
        if not value:
            continue
        part = f"{';' if payload else ''}{k}={value}"
        if len(payload) + len(part) > MAX_SCAN_LENGTH:
            break
        payload += part
    return payload


def _to_barcode_out(bc: Barcode, item: InventoryItem | None = None) -> BarcodeOut:
    target = item or bc.item
    unit = bc.item_unit
    return BarcodeOut(
        id=bc.id,
        barcode_value=bc.barcode_value,
        symbology=bc.symbology,
        entity_type=bc.entity_type,
        item_id=bc.item_id,
        serial_unit_id=bc.serial_unit_id,
        kind=None if bc.barcode_kind is None else BarcodeKind(bc.barcode_kind),
        item_unit_id=bc.item_unit_id,
        unit_code=(
            unit.unit_code if unit is not None
            else target.unit_of_measure if target is not None and bc.item_id is not None
            else None
        ),
        unit_factor=(
            unit.factor_to_base if unit is not None
            else Decimal("1") if bc.item_id is not None
            else None
        ),
        is_primary=bc.is_primary,
        qr_payload=(
            build_item_qr_payload(target, bc.barcode_value)
            if bc.entity_type == "item" and target is not None
            else None
        ),
        is_active=bc.is_active,
        created_at=bc.created_at,
    )


SERIAL_NOT_FOUND = "Serial unit not found"


def _assert_serial_in_scope(
    db: Session, scope: BranchScope | None, su: SerialUnit, *, for_write: bool
) -> None:
    """A serial follows its current location's branch (404 outside the scope, 422 for another
    accessible branch on writes); a serial without a location belongs to the head office."""
    if scope is None:
        return
    if su.current_location_id is not None:
        assert_location_in_scope(
            db, scope, su.current_location_id, for_write=for_write, message=SERIAL_NOT_FOUND
        )
        return
    require_head_office_scope(scope, db, write=for_write, message=SERIAL_NOT_FOUND)


def _serial_in_read_scope(db: Session, scope: BranchScope | None, su: SerialUnit) -> bool:
    if scope is None:
        return True
    loc_branch = su.current_location.branch_id if su.current_location is not None else None
    return serial_visible(scope, loc_branch, head_office_visible=head_office_visible(scope, db))


# ------------------------------------------------------------------------------ writing


def owned_by_item(
    value: str, *, sku: str, name: str, unit_code: str | None, is_archived: bool
) -> str:
    unit = f", {unit_code}" if unit_code is not None else ""
    archived = " (archived)" if is_archived else ""
    return f"Barcode {value} already belongs to SKU {sku} ({name}){unit}{archived}"


def in_use_message(
    db: Session, value: str, *, scope: BranchScope | None, can_read_items: bool
) -> str:
    """Whose code it is, as far as the caller may know: a serial of another branch and a shipment
    are not named."""
    generic = f"Barcode {value} is already in use"
    owner = db.scalar(
        select(Barcode)
        .where(
            or_(
                and_(Barcode.scan_key == scan_key(value), Barcode.is_active),
                Barcode.barcode_value == value,
            )
        )
        .order_by(Barcode.is_active.desc())
        .limit(1)
    )
    if owner is None or not can_read_items:
        return generic
    if owner.item is not None:
        return owned_by_item(
            value,
            sku=owner.item.sku,
            name=owner.item.name,
            unit_code=owner.item_unit.unit_code if owner.item_unit is not None else None,
            is_archived=owner.item.is_archived,
        )
    serial = owner.serial_unit
    if serial is not None and _serial_in_read_scope(db, scope, serial):
        sku = db.scalar(select(InventoryItem.sku).where(InventoryItem.id == serial.item_id))
        return f"Barcode {value} already belongs to serial {serial.serial_number} of SKU {sku}"
    return generic


def _insert(db: Session, **values: Any) -> Barcode | None:
    """New row, or None when the code exists. Waits for another session that is adding it."""
    new_id = db.scalar(
        pg_insert(Barcode).values(**values).on_conflict_do_nothing().returning(Barcode.id)
    )
    return None if new_id is None else db.get(Barcode, new_id)


def clean_new_code(raw: str) -> str:
    value = clean_scan(raw)
    if len(value) < 2:
        raise ValidationDomainError("A barcode has at least 2 characters")
    if any(unicodedata.category(ch) == "Cf" for ch in value):
        raise ValidationDomainError(
            "The barcode has invisible characters. Scan it, or type it by hand"
        )
    return value


def _unit_of(db: Session, item: InventoryItem, item_unit_id: uuid.UUID | None) -> ItemUnit | None:
    """The pack a new code is for (the caller locked the item); None = base unit."""
    if item_unit_id is None:
        return None
    unit = db.scalar(
        select(ItemUnit)
        .where(ItemUnit.id == item_unit_id, ItemUnit.item_id == item.id)
        .execution_options(populate_existing=True)
    )
    if unit is None:
        raise NotFoundError("Unit not found")
    if not unit.is_active:
        raise ValidationDomainError(f"Unit '{unit.unit_code}' of '{item.sku}' is switched off")
    return unit


def _primary_of(
    db: Session, item_id: uuid.UUID, item_unit_id: uuid.UUID | None
) -> Barcode | None:
    return db.scalar(
        select(Barcode)
        .where(
            Barcode.item_id == item_id,
            Barcode.item_unit_id.is_not_distinct_from(item_unit_id),
            Barcode.is_primary,
        )
        .execution_options(populate_existing=True)
    )


def _code_details(bc: Barcode, item: InventoryItem, unit: ItemUnit | None) -> dict[str, Any]:
    return {
        "barcode_value": bc.barcode_value,
        "target_type": "item",
        "sku": item.sku,
        "unit": item.unit_of_measure if unit is None else unit.unit_code,
        "kind": bc.barcode_kind,
        "is_primary": bc.is_primary,
    }


def _store_item_code(
    db: Session,
    item: InventoryItem,
    unit: ItemUnit | None,
    *,
    value: str,
    kind: BarcodeKind,
    symbology: str,
    make_primary: bool,
    actor_id: uuid.UUID,
    **extra: Any,
) -> Barcode | None:
    """Insert and audit a code of a locked item; None when the code is taken. The first code of a
    unit becomes its primary one."""
    unit_id = None if unit is None else unit.id
    old = _primary_of(db, item.id, unit_id)
    is_primary = make_primary or old is None
    if is_primary and old is not None:
        old.is_primary = False
        db.flush()  # one primary per unit: the old one first
    bc = _insert(
        db,
        barcode_value=value,
        symbology=symbology,
        entity_type="item",
        item_id=item.id,
        item_unit_id=unit_id,
        barcode_kind=kind.value,
        is_primary=is_primary,
        is_active=True,
        created_by=actor_id,
    )
    if bc is None:
        return None
    details = _code_details(bc, item, unit) | extra
    if is_primary and old is not None:
        details["previous_primary"] = old.barcode_value
    record_audit(
        db,
        actor_id=actor_id,
        action="barcode.create",
        entity_type="barcode",
        entity_id=str(bc.id),
        details=details,
    )
    return bc


def check_number(value: str, kind: BarcodeKind | None) -> None:
    """A wrong check digit is a typing error, unless the user says it is an old number."""
    if looks_like_gtin(value) and not is_gtin(value) and kind is not BarcodeKind.LEGACY:
        raise ValidationDomainError(
            f"The check digit of {value} is wrong. Scan it again, or mark it as an old number"
        )


def check_not_scale_label(value: str, formats: Sequence[ScaleFormat]) -> None:
    scale = scale_format_of(scan_key(value), formats)
    if scale is not None:
        raise ValidationDomainError(
            f"{value} is a label of the weighing scale (starts with {scale.prefix}). "
            "Set the scale code of the item instead"
        )


def _assert_code_allowed(
    db: Session, item: InventoryItem, value: str, kind: BarcodeKind | None
) -> None:
    check_number(value, kind)
    _assert_not_scale_or_sku(db, value, item.id)


def _assert_not_scale_or_sku(db: Session, value: str, item_id: uuid.UUID) -> None:
    check_not_scale_label(value, stored_scale_formats(db, hold=True))
    other = db.scalar(
        select(InventoryItem.sku)
        .where(func.lower(InventoryItem.sku) == value.lower(), InventoryItem.id != item_id)
        .limit(1)
    )
    if other is not None:
        raise ConflictError(f"{value} is the SKU of another item")


def stored_scale_formats(db: Session, *, hold: bool) -> list[ScaleFormat]:
    """``hold``: with a shared lock, so that the formats cannot change until a new code is
    stored."""
    stmt = select(SystemSetting.scale_barcode_formats).where(SystemSetting.id == 1)
    return scale_formats(db.scalar(stmt.with_for_update(read=True) if hold else stmt))


@dataclass(frozen=True)
class NewCode:
    """A checked code of a locked item (``unit_id`` None = base unit)."""

    item: InventoryItem
    unit_id: uuid.UUID | None
    unit_code: str
    value: str
    kind: BarcodeKind
    is_primary: bool


def add_item_codes(db: Session, codes: Sequence[NewCode], *, actor_id: uuid.UUID) -> None:
    """Insert and audit many codes at once (import). A primary code replaces the old primary one
    of its unit. 409 when somebody added one of them meanwhile. The caller commits."""
    if not codes:
        return
    primary = {(c.item.id, c.unit_id) for c in codes if c.is_primary}
    previous: dict[tuple[uuid.UUID, uuid.UUID | None], str] = {}
    for old in db.scalars(
        select(Barcode)
        .where(in_array(Barcode.item_id, {i for i, _unit in primary}), Barcode.is_primary)
        .execution_options(populate_existing=True)
    ):
        if old.item_id is not None and (key := (old.item_id, old.item_unit_id)) in primary:
            old.is_primary = False
            previous[key] = old.barcode_value
    db.flush()  # one primary per unit: the old ones first
    rows = [
        {
            "id": uuid.uuid4(),
            "barcode_value": c.value,
            "symbology": symbology_for(c.value),
            "entity_type": "item",
            "item_id": c.item.id,
            "item_unit_id": c.unit_id,
            "barcode_kind": c.kind.value,
            "is_primary": c.is_primary,
            "is_active": True,
            "created_by": actor_id,
        }
        for c in codes
    ]
    stored = set(
        db.scalars(
            pg_insert(Barcode).on_conflict_do_nothing().returning(Barcode.id), rows
        )
    )
    for code, row in zip(codes, rows, strict=True):
        if row["id"] not in stored:
            raise ConflictError(f"Barcode {code.value} was just added by somebody else")
        details = {
            "barcode_value": code.value,
            "target_type": "item",
            "sku": code.item.sku,
            "unit": code.unit_code,
            "kind": code.kind.value,
            "is_primary": code.is_primary,
        }
        if code.is_primary and (code.item.id, code.unit_id) in previous:
            details["previous_primary"] = previous[(code.item.id, code.unit_id)]
        record_audit(
            db,
            actor_id=actor_id,
            action="barcode.create",
            entity_type="barcode",
            entity_id=str(row["id"]),
            details=details,
        )


def create_barcode(
    db: Session,
    payload: BarcodeCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
    can_read_items: bool = True,
) -> BarcodeOut:
    value = clean_new_code(payload.barcode_value)
    symbology = payload.symbology or symbology_for(value)
    if payload.entity_type == "item":
        if payload.item_id is None or payload.serial_unit_id is not None:
            raise ValidationDomainError("Item barcode must specify item_id only")
        item = lock_item(db, payload.item_id)
        unit = _unit_of(db, item, payload.item_unit_id)
        _assert_code_allowed(db, item, value, payload.kind)
        bc = _store_item_code(
            db,
            item,
            unit,
            value=value,
            kind=payload.kind or guess_kind(value),
            symbology=symbology,
            make_primary=payload.is_primary,
            actor_id=actor_id,
        )
    else:
        if payload.serial_unit_id is None or payload.item_id is not None:
            raise ValidationDomainError("Serial barcode must specify serial_unit_id only")
        if payload.item_unit_id is not None or payload.kind is not None or payload.is_primary:
            raise ValidationDomainError("A serial barcode has no unit, kind or primary mark")
        su = db.get(SerialUnit, payload.serial_unit_id)
        if su is None:
            raise NotFoundError(SERIAL_NOT_FOUND)
        _assert_serial_in_scope(db, scope, su, for_write=True)
        _assert_not_scale_or_sku(db, value, su.item_id)
        bc = _insert(
            db,
            barcode_value=value,
            symbology=symbology,
            entity_type="serial_unit",
            serial_unit_id=su.id,
            is_active=True,
            created_by=actor_id,
        )
        if bc is not None:
            record_audit(
                db,
                actor_id=actor_id,
                action="barcode.create",
                entity_type="barcode",
                entity_id=str(bc.id),
                details={"barcode_value": value, "target_type": "serial_unit"},
            )
    if bc is None:
        message = in_use_message(db, value, scope=scope, can_read_items=can_read_items)
        db.rollback()  # also puts the old primary code back
        raise ConflictError(message)
    db.commit()
    db.refresh(bc)
    return _to_barcode_out(bc)


def generate_item_barcode(
    db: Session,
    item_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    item_unit_id: uuid.UUID | None = None,
    force_new: bool = False,
) -> BarcodeOut:
    """The primary code of the unit, or a new EAN-13 of our own when it has none (or with
    ``force_new``). A product with a manufacturer's code is not relabelled by accident."""
    item = lock_item(db, item_id)
    unit = _unit_of(db, item, item_unit_id)
    if not force_new:
        existing = _primary_of(db, item_id, item_unit_id)
        if existing is not None:
            db.commit()  # nothing changed: gives the item lock back
            return _to_barcode_out(existing, item=item)
    while True:
        value = build_internal(next_sequence_numbers(db, prefix=INTERNAL_COUNTER)[0])
        if db.scalar(select(InventoryItem.id).where(func.lower(InventoryItem.sku) == value)):
            continue
        if db.scalar(select(Barcode.id).where(Barcode.scan_key == value).limit(1)):
            continue
        bc = _store_item_code(
            db,
            item,
            unit,
            value=value,
            kind=BarcodeKind.INTERNAL,
            symbology="EAN13",
            make_primary=force_new,
            actor_id=actor_id,
            auto_generated=True,
        )
        if bc is not None:
            break
    db.commit()
    db.refresh(bc)
    return _to_barcode_out(bc, item=item)


def _item_code_locked(db: Session, barcode_id: uuid.UUID) -> tuple[Barcode, InventoryItem] | None:
    """An item code with its item locked; None for a serial or shipment code."""
    item_id = db.scalar(select(Barcode.item_id).where(Barcode.id == barcode_id))
    if item_id is None:
        return None
    item = lock_item(db, item_id)
    bc = db.scalar(
        select(Barcode)
        .where(Barcode.id == barcode_id)
        .execution_options(populate_existing=True)
    )
    if bc is None:
        raise NotFoundError("Barcode not found")
    return bc, item


def set_primary_barcode(
    db: Session, barcode_id: uuid.UUID, *, actor_id: uuid.UUID
) -> BarcodeOut:
    """Make a code the one that is printed and shown for its item and unit."""
    found = _item_code_locked(db, barcode_id)
    if found is None:
        if db.get(Barcode, barcode_id) is None:
            raise NotFoundError("Barcode not found")
        raise ValidationDomainError("Only item barcodes can be primary")
    bc, item = found
    if not bc.is_active:
        raise ValidationDomainError("This barcode is switched off")
    if not bc.is_primary:
        old = _primary_of(db, item.id, bc.item_unit_id)
        if old is not None:
            old.is_primary = False
            db.flush()
        bc.is_primary = True
        db.flush()
        record_audit(
            db,
            actor_id=actor_id,
            action="barcode.set_primary",
            entity_type="barcode",
            entity_id=str(bc.id),
            details=_code_details(bc, item, bc.item_unit)
            | {"previous_primary": None if old is None else old.barcode_value},
        )
    db.commit()
    db.refresh(bc)
    return _to_barcode_out(bc, item=item)


def _delete_item_code(
    db: Session, bc: Barcode, item: InventoryItem, *, actor_id: uuid.UUID
) -> None:
    details = _code_details(bc, item, bc.item_unit)
    was_primary, unit_id, barcode_id = bc.is_primary, bc.item_unit_id, bc.id
    # Other forms of the same code that an upgrade switched off go with it.
    for row in db.scalars(
        select(Barcode).where(
            Barcode.item_id == item.id,
            Barcode.scan_key == bc.scan_key,
            or_(Barcode.id == bc.id, Barcode.is_active.is_(False)),
        )
    ).all():
        db.delete(row)
    db.flush()
    if was_primary:
        following = db.scalar(
            select(Barcode)
            .where(
                Barcode.item_id == item.id,
                Barcode.item_unit_id.is_not_distinct_from(unit_id),
                Barcode.is_active,
            )
            .order_by(
                (Barcode.barcode_kind == BarcodeKind.MANUFACTURER.value).desc(),
                Barcode.created_at.desc(),
                Barcode.id,
            )
            .limit(1)
        )
        if following is not None:
            following.is_primary = True
            details["new_primary"] = following.barcode_value
    record_audit(
        db,
        actor_id=actor_id,
        action="barcode.delete",
        entity_type="barcode",
        entity_id=str(barcode_id),
        details=details,
    )


def delete_barcode(
    db: Session,
    barcode_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> None:
    """Delete a code and audit it. A serial barcode needs the serial's location in the active
    branch, a shipment barcode the head office (404 outside the scope). The next code of the
    unit becomes the primary one."""
    found = _item_code_locked(db, barcode_id)
    if found is not None:
        _delete_item_code(db, *found, actor_id=actor_id)
        db.commit()
        return
    bc = db.get(Barcode, barcode_id)
    if bc is None:
        raise NotFoundError("Barcode not found")
    details: dict[str, Any] = {
        "barcode_value": bc.barcode_value, "target_type": bc.entity_type
    }
    if bc.shipment_id is not None:
        if scope is not None:
            require_head_office_scope(scope, db, write=True, message="Barcode not found")
        details["shipment_code"] = db.scalar(
            select(Shipment.shipment_code).where(Shipment.id == bc.shipment_id)
        )
    if bc.serial_unit_id is not None:
        su = db.get(SerialUnit, bc.serial_unit_id)
        if su is not None:
            details["serial_number"] = su.serial_number
            details["sku"] = db.scalar(
                select(InventoryItem.sku).where(InventoryItem.id == su.item_id)
            )
            try:
                _assert_serial_in_scope(db, scope, su, for_write=True)
            except NotFoundError as exc:
                raise NotFoundError("Barcode not found") from exc
    db.delete(bc)
    record_audit(
        db,
        actor_id=actor_id,
        action="barcode.delete",
        entity_type="barcode",
        entity_id=str(barcode_id),
        details=details,
    )
    db.commit()


# ------------------------------------------------------------------------------ reading


def list_barcodes(
    db: Session,
    *,
    item_id: uuid.UUID | None = None,
    serial_unit_id: uuid.UUID | None = None,
    entity_type: str | None = None,
    include_inactive: bool = False,
    scope: BranchScope | None = None,
) -> list[BarcodeOut]:
    """Barcodes; with a scope serial barcodes outside it (and shipment barcodes of the
    head-office-only shipments module while the head office is not in scope) are left out."""
    stmt = (
        select(Barcode)
        .options(
            joinedload(Barcode.item).joinedload(InventoryItem.brand_ref),
            joinedload(Barcode.item_unit),
            joinedload(Barcode.serial_unit).joinedload(SerialUnit.current_location),
        )
        .order_by(Barcode.created_at.desc())
    )
    if not include_inactive:
        stmt = stmt.where(Barcode.is_active)
    if item_id is not None:
        stmt = stmt.where(Barcode.item_id == item_id)
    if serial_unit_id is not None:
        stmt = stmt.where(Barcode.serial_unit_id == serial_unit_id)
    if entity_type:
        stmt = stmt.where(Barcode.entity_type == entity_type)
    rows = list(db.scalars(stmt).unique().all())
    if scope is not None:
        ho_visible = head_office_visible(scope, db)
        rows = [
            b
            for b in rows
            if not (
                (
                    b.serial_unit is not None
                    and not serial_visible(
                        scope,
                        b.serial_unit.current_location.branch_id
                        if b.serial_unit.current_location is not None
                        else None,
                        head_office_visible=ho_visible,
                    )
                )
                or (b.entity_type == "shipment" and not ho_visible)
            )
        ]
    return [_to_barcode_out(b) for b in rows]


# ------------------------------------------------------------------------------ scanning


@dataclass(frozen=True)
class ScanMatch:
    """What a scan stands for. ``quantity`` is in ``unit_code``; a scale label of a price also has
    the unit price that gives its total."""

    status: Literal["matched", "unknown", "invalid"]
    code: str
    kind: Literal["item", "serial_unit", "shipment"] | None = None
    source: Literal["barcode", "serial", "sku", "scale"] | None = None
    symbology: str | None = None
    message: str | None = None
    item_id: uuid.UUID | None = None
    sku: str | None = None
    item_unit_id: uuid.UUID | None = None
    unit_code: str | None = None
    unit_factor: Decimal = Decimal("1")
    unit_is_active: bool = True
    quantity: Decimal = Decimal("1")
    unit_price: Decimal | None = None
    label_total: Decimal | None = None
    serial_unit_id: uuid.UUID | None = None
    shipment_id: uuid.UUID | None = None


def _unknown(code: str) -> ScanMatch:
    message = KEYBOARD_HINT if has_bangla_letters(code) else "Barcode not found"
    return ScanMatch("unknown", code, message=message)


def _serial_match(
    db: Session, su: SerialUnit, scope: BranchScope | None, *, code: str, symbology: str,
    source: Literal["barcode", "serial"],
) -> ScanMatch | None:
    """None when the serial is in a branch the caller does not see."""
    if not _serial_in_read_scope(db, scope, su):
        return None
    sku, unit = db.execute(
        select(InventoryItem.sku, InventoryItem.unit_of_measure).where(
            InventoryItem.id == su.item_id
        )
    ).one()
    return ScanMatch(
        "matched", code, "serial_unit", source, symbology,
        item_id=su.item_id, sku=sku, unit_code=unit, serial_unit_id=su.id,
    )


def find_scan(db: Session, code: str, scope: BranchScope | None = None) -> ScanMatch:
    """Look a scanned text up: barcode, SKU, serial number, scale label, then QR text.

    Exact codes always win over scale labels. Serials outside the scope and shipments of a head
    office that is not in scope read like unknown codes.
    """
    typed = code.replace("\x00", "").strip()
    found = _find_exact(db, typed, scope)
    if found is not None:
        return found
    # JSON, semicolon and dead-key-damaged QR texts.
    stripped = _strip_accents(typed)
    candidates = [stripped] if stripped and stripped != typed else []
    for candidate in [*candidates, *extract_qr_lookup_candidates(typed)]:
        nested = _find_exact(db, candidate, scope)
        if nested is not None and nested.status == "matched":
            return nested
    return _unknown(typed)


def _find_exact(db: Session, typed: str, scope: BranchScope | None) -> ScanMatch | None:
    if not typed:
        return None
    key = scan_key(typed)
    row = db.execute(
        select(
            Barcode.barcode_value,
            Barcode.symbology,
            Barcode.entity_type,
            Barcode.item_id,
            Barcode.item_unit_id,
            Barcode.serial_unit_id,
            Barcode.shipment_id,
            InventoryItem.sku,
            InventoryItem.unit_of_measure,
            ItemUnit.unit_code,
            ItemUnit.factor_to_base,
            ItemUnit.is_active.label("unit_is_active"),
        )
        .outerjoin(InventoryItem, InventoryItem.id == Barcode.item_id)
        .outerjoin(ItemUnit, ItemUnit.id == Barcode.item_unit_id)
        .where(Barcode.scan_key == key, Barcode.is_active)
    ).one_or_none()
    if row is not None and row.item_id is not None:
        is_pack = row.item_unit_id is not None
        switched_off = is_pack and not row.unit_is_active
        return ScanMatch(
            "matched", row.barcode_value, "item", "barcode", row.symbology,
            message=(
                f"Unit '{row.unit_code}' of '{row.sku}' is switched off" if switched_off else None
            ),
            item_id=row.item_id,
            sku=row.sku,
            item_unit_id=row.item_unit_id,
            unit_code=row.unit_code if is_pack else row.unit_of_measure,
            unit_factor=row.factor_to_base if is_pack else Decimal("1"),
            unit_is_active=not switched_off,
        )
    if row is not None and row.serial_unit_id is not None:
        su = db.get(SerialUnit, row.serial_unit_id)
        if su is not None:
            return _sku_match(db, typed, not_item=su.item_id) or _serial_match(
                db, su, scope, code=row.barcode_value, symbology=row.symbology, source="barcode"
            ) or _unknown(typed)
    if row is not None and row.shipment_id is not None:
        if scope is not None and not head_office_visible(scope, db):
            return _unknown(typed)
        return ScanMatch(
            "matched", row.barcode_value, "shipment", "barcode", row.symbology,
            shipment_id=row.shipment_id,
        )

    # Serial numbers and SKUs may hold any text: as typed first, then without scanner noise.
    as_typed = typed.lower()
    forms = _text_forms(typed)
    serial_text = func.lower(SerialUnit.serial_number)
    serial = db.scalar(
        select(SerialUnit)
        .where(serial_text.in_(forms))
        .order_by((serial_text == as_typed).desc(), SerialUnit.id)
        .limit(1)
    )
    if serial is not None:
        return _sku_match(db, typed, not_item=serial.item_id) or _serial_match(
            db, serial, scope,
            code=serial.serial_number, symbology="CODE128", source="serial",
        ) or _unknown(typed)
    return _sku_match(db, typed) or _find_scale_label(db, typed, key, scope)


def _text_forms(typed: str) -> set[str]:
    return {typed.lower(), clean_scan(typed).lower()} - {""}


def _sku_match(
    db: Session, typed: str, *, not_item: uuid.UUID | None = None
) -> ScanMatch | None:
    """The item with this SKU. A serial number that is the SKU of another item (``not_item`` is
    the serial's own) must not sell that other item as the serial."""
    sku_text = func.lower(InventoryItem.sku)
    stmt = (
        select(InventoryItem.id, InventoryItem.sku, InventoryItem.unit_of_measure)
        .where(sku_text.in_(_text_forms(typed)))
        .order_by((sku_text == typed.lower()).desc(), InventoryItem.id)
        .limit(1)
    )
    if not_item is not None:
        stmt = stmt.where(InventoryItem.id != not_item)
    item = db.execute(stmt).one_or_none()
    if item is None:
        return None
    return ScanMatch(
        "matched", item.sku, "item", "sku", "CODE128",
        item_id=item.id, sku=item.sku, unit_code=item.unit_of_measure,
    )


def _scale_formats(db: Session) -> list[ScaleFormat]:
    return scale_formats(
        db.scalar(select(SystemSetting.scale_barcode_formats).where(SystemSetting.id == 1))
    )


def _find_scale_label(
    db: Session, typed: str, key: str, scope: BranchScope | None
) -> ScanMatch | None:
    if len(key) != 13 or key[0] not in "02":
        return None
    read = parse_scale(key, _scale_formats(db))
    if read is None:
        return None

    def invalid(message: str) -> ScanMatch:
        return ScanMatch("invalid", typed, source="scale", message=message)

    if not read.check_ok:
        return invalid("Check digit is wrong, scan again")
    label = f"Scale code {read.scale_code}"
    item = db.execute(
        select(
            InventoryItem.id,
            InventoryItem.sku,
            InventoryItem.unit_of_measure,
            InventoryItem.whole_units_only,
            InventoryItem.is_serialized,
        ).where(InventoryItem.scale_code == read.scale_code)
    ).one_or_none()
    if item is None:
        return invalid(f"{label} is not set on any item")
    base = item.unit_of_measure
    per_kg = UNITS_PER_KG.get(base.lower())
    if per_kg is None or item.whole_units_only or item.is_serialized:
        return invalid(f"{label}: '{item.sku}' is not sold by weight")
    if read.value <= 0:
        return invalid(f"{label}: the label shows 0, weigh '{item.sku}' again")
    unit_price = label_total = None
    if read.format.value_type == "weight":
        quantity = quantize_cost(read.value * per_kg)
    else:
        branch_id = scope.active_branch_id if scope is not None else None
        today = business_today()
        book = PriceBook.load(
            db,
            [item.id],
            tier_ids={RETAIL_TIER_ID},
            branch_ids=[] if branch_id is None else [branch_id],
            on_date=today,
        )
        listed = book.resolve(
            item.id, None, tier_id=RETAIL_TIER_ID, branch_id=branch_id, on_date=today
        )
        if listed is None:
            return invalid(f"{label}: set a price per {base} for '{item.sku}' first")
        line = price_label_line(read.value, listed.price)
        if line is None:
            return invalid(f"{label}: the label price is too low for '{item.sku}'")
        quantity, unit_price = line
        label_total = read.value
    return ScanMatch(
        "matched", key, "item", "scale", "EAN13",
        item_id=item.id, sku=item.sku, unit_code=base,
        quantity=quantity, unit_price=unit_price, label_total=label_total,
    )


def resolve_barcode(
    db: Session,
    code: str,
    *,
    scope: BranchScope | None = None,
    can_read_items: bool = True,
    can_read_shipments: bool = True,
) -> BarcodeResolveResponse:
    """``find_scan`` with the detail the screens show. Stock covers the scope only. A shipment the
    caller may not read is an unknown code; without ``items:read`` the item is only what a line
    needs."""
    match = find_scan(db, code, scope)
    if match.shipment_id is not None and not can_read_shipments:
        match = _unknown(code.replace("\x00", "").strip())
    shipment = None
    if match.shipment_id is not None:
        from app.services.shipment_service import get_shipment_detail

        shipment = get_shipment_detail(db, match.shipment_id).model_dump(mode="json")
    serial = None
    if match.serial_unit_id is not None:
        su = db.get(SerialUnit, match.serial_unit_id)
        serial = get_serial_detail(db, su.serial_number) if su is not None else None
    if serial is not None and not can_read_shipments:
        serial.shipment_history = []
    if serial is not None and not can_read_items:
        serial.parent_serials, serial.parent_chain, serial.child_tree = [], [], []
    item: ItemWithStockOut | ScanItemOut | None = None
    if match.item_id is not None:
        item = get_item_with_stock(db, match.item_id, scope=scope)
        if not can_read_items:
            item = ScanItemOut.model_validate(item)
    has_item = match.item_id is not None and match.unit_code is not None
    return BarcodeResolveResponse(
        status=match.status,
        barcode_value=match.code,
        entity_type=match.kind,
        symbology=match.symbology,
        source=match.source,
        message=match.message,
        item=item,
        unit=(
            ScanUnitOut(
                unit_code=match.unit_code,
                unit_factor=match.unit_factor,
                is_active=match.unit_is_active,
            )
            if has_item and match.unit_code is not None
            else None
        ),
        quantity=match.quantity if has_item else None,
        unit_price=match.unit_price,
        label_total=match.label_total,
        serial=serial,
        shipment=shipment,
    )


# ------------------------------------------------------------------------------- labels


def label_data(
    db: Session, targets: Sequence[LabelTarget], *, scope: BranchScope | None = None
) -> list[LabelOut]:
    """Texts of price labels, in the order asked for: the primary code of the item and unit, and
    today's retail price in the active branch (head office in "All branches")."""
    ids = {t.item_id for t in targets}
    items = {i.id: i for i in db.scalars(select(InventoryItem).where(InventoryItem.id.in_(ids)))}
    units = {u.id: u for u in db.scalars(select(ItemUnit).where(ItemUnit.item_id.in_(ids)))}
    codes = {
        (bc.item_id, bc.item_unit_id): bc
        for bc in db.scalars(
            select(Barcode).where(Barcode.item_id.in_(ids), Barcode.is_primary)
        )
    }
    branch_id = scope.active_branch_id if scope is not None else None
    today = business_today()
    book = PriceBook.load(
        db,
        ids,
        tier_ids={RETAIL_TIER_ID},
        branch_ids=[] if branch_id is None else [branch_id],
        on_date=today,
    )
    out: list[LabelOut] = []
    for target in targets:
        item = items.get(target.item_id)
        if item is None:
            raise NotFoundError("Inventory item not found")
        unit = None
        if target.item_unit_id is not None:
            unit = units.get(target.item_unit_id)
            if unit is None or unit.item_id != item.id:
                raise NotFoundError("Unit not found")
        bc = codes.get((item.id, target.item_unit_id))
        price = book.resolve(
            item.id,
            None if unit is None else Pack(unit.unit_code, unit.factor_to_base),
            tier_id=RETAIL_TIER_ID,
            branch_id=branch_id,
            on_date=today,
        )
        out.append(
            LabelOut(
                item_id=item.id,
                item_unit_id=target.item_unit_id,
                sku=item.sku,
                name=item.name,
                name_bn=item.name_bn,
                base_unit=item.unit_of_measure,
                whole_units_only=item.whole_units_only,
                unit_code=item.unit_of_measure if unit is None else unit.unit_code,
                unit_factor=Decimal("1") if unit is None else unit.factor_to_base,
                barcode_value=None if bc is None else bc.barcode_value,
                symbology=None if bc is None else bc.symbology,
                price=None if price is None else price.price,
            )
        )
    return out


def log_label_reprint(
    db: Session,
    *,
    barcode_value: str,
    label_size: str,
    copies: int,
    reason: str | None,
    actor_id: uuid.UUID,
) -> None:
    record_audit(
        db,
        actor_id=actor_id,
        action="label.reprint",
        entity_type="barcode",
        entity_id=barcode_value.strip(),
        details={"label_size": label_size, "copies": copies, "reason": reason},
    )
    db.commit()
