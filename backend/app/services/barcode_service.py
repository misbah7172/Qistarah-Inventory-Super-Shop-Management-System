"""Barcode assignment, unified resolution, and label reprint audit service."""

import json
import re
import unicodedata
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.models.barcode import Barcode
from app.models.catalogue import InventoryItem
from app.models.manufacturing import SerialUnit
from app.schemas.barcode import BarcodeCreateRequest, BarcodeOut, BarcodeResolveResponse
from app.services.audit_service import record_audit
from app.services.branch_guard import (
    assert_location_in_scope,
    head_office_visible,
    require_head_office_scope,
)
from app.services.catalogue_service import get_item_with_stock
from app.services.manufacturing_service import get_serial_detail, serial_visible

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
QST_CODE_RE = re.compile(
    r"\b(QST-(?:ITM|GDS|CMP|CM|FD|FM|SHP|BATCH|SUB)-[A-Za-z0-9_-]+)\b", re.IGNORECASE
)
KV_PREFIX_RE = re.compile(r"^([A-Za-z\u00C0-\u024F_ -]{2,32}?)\s*([:=])\s*(.+)$")
KV_ENTRY_RE = re.compile(
    r"(?:^|[\{\s,;])([A-Za-z\u00C0-\u024F_ -]{2,32}?)\s*[:=]\s*\"?([^\{\}\r\n,;\"=]+)\"?"
)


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
    """Extract barcode/serial/SKU candidates from JSON, semicolon KV, or mangled QR text."""
    clean = raw.strip()
    if not clean:
        return []

    found_by_key: dict[str, list[str]] = {}
    ordered_candidates: list[str] = []

    def add_candidate(key_norm: str, val: str) -> None:
        v = val.strip().strip('"').strip("'").strip()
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
        except json.JSONDecodeError:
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

    for match in KV_ENTRY_RE.finditer(clean):
        raw_k, raw_v = match.group(1), match.group(2)
        norm_k = _strip_accents(raw_k).lower().strip().replace("-", "_").replace(" ", "_")
        add_candidate(norm_k, raw_v)

    for key in QR_IDENTITY_KEYS:
        for val in found_by_key.get(key, []):
            if val not in ordered_candidates:
                ordered_candidates.append(val)

    for qst_match in QST_CODE_RE.finditer(clean):
        tok = qst_match.group(1).strip()
        if tok not in ordered_candidates and tok != clean:
            ordered_candidates.append(tok)

    return ordered_candidates


def build_item_qr_payload(item: InventoryItem, barcode_value: str) -> str:
    """Build quote-free QR text with item details so USB/BT scanners avoid dead keys."""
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

    return ";".join(f"{k}={_sanitize_qr_value(v)}" for k, v in pairs if _sanitize_qr_value(v))


def _to_barcode_out(bc: Barcode, item: InventoryItem | None = None) -> BarcodeOut:
    out = BarcodeOut.model_validate(bc)
    target_item = item or bc.item
    if bc.entity_type == "item" and target_item is not None:
        out.qr_payload = build_item_qr_payload(target_item, bc.barcode_value)
    return out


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


def create_barcode(
    db: Session,
    payload: BarcodeCreateRequest,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> BarcodeOut:
    clean_val = payload.barcode_value.strip()
    item_obj: InventoryItem | None = None
    if payload.entity_type == "item":
        if payload.item_id is None or payload.serial_unit_id is not None:
            raise ValidationDomainError("Item barcode must specify item_id only")
        item_obj = db.get(InventoryItem, payload.item_id)
        if item_obj is None:
            raise NotFoundError("Inventory item not found")
    elif payload.entity_type == "serial_unit":
        if payload.serial_unit_id is None or payload.item_id is not None:
            raise ValidationDomainError("Serial barcode must specify serial_unit_id only")
        su = db.get(SerialUnit, payload.serial_unit_id)
        if su is None:
            raise NotFoundError(SERIAL_NOT_FOUND)
        _assert_serial_in_scope(db, scope, su, for_write=True)

    existing = db.scalar(
        select(Barcode).where(func.lower(Barcode.barcode_value) == clean_val.lower())
    )
    if existing is not None:
        raise ConflictError(f"Barcode '{clean_val}' is already registered")

    bc = Barcode(
        barcode_value=clean_val,
        symbology=payload.symbology,
        entity_type=payload.entity_type,
        item_id=payload.item_id,
        serial_unit_id=payload.serial_unit_id,
        is_active=True,
        created_by=actor_id,
    )
    db.add(bc)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="barcode.create",
        entity_type="barcode",
        entity_id=str(bc.id),
        details={"barcode_value": clean_val, "target_type": payload.entity_type},
    )
    db.commit()
    db.refresh(bc)
    return _to_barcode_out(bc, item=item_obj)


def generate_item_barcode(
    db: Session, item_id: uuid.UUID, *, actor_id: uuid.UUID
) -> BarcodeOut:
    item = db.get(InventoryItem, item_id)
    if item is None:
        raise NotFoundError("Inventory item not found")

    existing = db.scalar(
        select(Barcode)
        .where(
            Barcode.item_id == item_id,
            Barcode.entity_type == "item",
            Barcode.is_active.is_(True),
        )
        .order_by(Barcode.created_at.desc())
    )
    if existing is not None:
        return _to_barcode_out(existing, item=item)

    candidate = f"QST-ITM-{item.sku}"
    collision = db.scalar(
        select(Barcode).where(func.lower(Barcode.barcode_value) == candidate.lower())
    )
    if collision is not None:
        candidate = f"QST-ITM-{item.sku}-{str(item.id)[:6].upper()}"

    bc = Barcode(
        barcode_value=candidate,
        symbology="CODE128",
        entity_type="item",
        item_id=item.id,
        is_active=True,
        created_by=actor_id,
    )
    db.add(bc)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="barcode.create",
        entity_type="barcode",
        entity_id=str(bc.id),
        details={"barcode_value": candidate, "target_type": "item", "auto_generated": True},
    )
    db.commit()
    db.refresh(bc)
    return _to_barcode_out(bc, item=item)


def list_barcodes(
    db: Session,
    *,
    item_id: uuid.UUID | None = None,
    serial_unit_id: uuid.UUID | None = None,
    entity_type: str | None = None,
    scope: BranchScope | None = None,
) -> list[BarcodeOut]:
    """Barcodes; with a scope serial barcodes outside it (and shipment barcodes of the
    head-office-only shipments module while the head office is not in scope) are left out."""
    stmt = (
        select(Barcode)
        .options(
            joinedload(Barcode.item),
            joinedload(Barcode.serial_unit).joinedload(SerialUnit.current_location),
        )
        .order_by(Barcode.created_at.desc())
    )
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
                (b.serial_unit is not None and not _serial_in_read_scope(db, scope, b.serial_unit))
                or (b.entity_type == "shipment" and not ho_visible)
            )
        ]
    return [_to_barcode_out(b) for b in rows]


def resolve_barcode(
    db: Session, code: str, *, _depth: int = 0, scope: BranchScope | None = None
) -> BarcodeResolveResponse:
    """Resolve scanned code across barcodes table, serial numbers, SKUs, and QR payloads."""
    clean = code.strip()
    if not clean:
        return BarcodeResolveResponse(status="unknown", barcode_value=code)

    bc = db.scalar(
        select(Barcode).where(
            func.lower(Barcode.barcode_value) == clean.lower(),
            Barcode.is_active.is_(True),
        )
    )
    if bc is not None:
        if bc.entity_type == "item" and bc.item_id is not None:
            return BarcodeResolveResponse(
                status="matched",
                barcode_value=bc.barcode_value,
                entity_type="item",
                symbology=bc.symbology,
                item=get_item_with_stock(db, bc.item_id, scope=scope),
            )
        if bc.entity_type == "serial_unit" and bc.serial_unit_id is not None:
            su = db.get(SerialUnit, bc.serial_unit_id)
            if su is not None and not _serial_in_read_scope(db, scope, su):
                return BarcodeResolveResponse(status="unknown", barcode_value=code)
            if su is not None:
                return BarcodeResolveResponse(
                    status="matched",
                    barcode_value=bc.barcode_value,
                    entity_type="serial_unit",
                    symbology=bc.symbology,
                    item=get_item_with_stock(db, su.item_id, scope=scope),
                    serial=get_serial_detail(db, su.serial_number),
                )
        if bc.entity_type == "shipment":
            if scope is not None and not head_office_visible(scope, db):
                return BarcodeResolveResponse(status="unknown", barcode_value=code)
            shipment_data = _resolve_shipment_hook(db, bc)
            if shipment_data is not None:
                return BarcodeResolveResponse(
                    status="matched",
                    barcode_value=bc.barcode_value,
                    entity_type="shipment",
                    symbology=bc.symbology,
                    shipment=shipment_data,
                )

    # Fallback: direct serial_number or SKU lookup
    su_direct = db.scalar(
        select(SerialUnit).where(func.lower(SerialUnit.serial_number) == clean.lower())
    )
    if su_direct is not None and not _serial_in_read_scope(db, scope, su_direct):
        return BarcodeResolveResponse(status="unknown", barcode_value=code)
    if su_direct is not None:
        return BarcodeResolveResponse(
            status="matched",
            barcode_value=su_direct.serial_number,
            entity_type="serial_unit",
            symbology="CODE128",
            item=get_item_with_stock(db, su_direct.item_id, scope=scope),
            serial=get_serial_detail(db, su_direct.serial_number),
        )

    item_direct = db.scalar(
        select(InventoryItem).where(func.lower(InventoryItem.sku) == clean.lower())
    )
    if item_direct is not None:
        return BarcodeResolveResponse(
            status="matched",
            barcode_value=item_direct.sku,
            entity_type="item",
            symbology="CODE128",
            item=get_item_with_stock(db, item_direct.id, scope=scope),
        )

    # Support JSON, semicolon KV, and dead-key-corrupted QR payloads
    if _depth == 0:
        stripped = _strip_accents(clean)
        if stripped and stripped != clean:
            nested = resolve_barcode(db, stripped, _depth=1, scope=scope)
            if nested.status == "matched":
                return nested
        for candidate in extract_qr_lookup_candidates(clean):
            nested = resolve_barcode(db, candidate, _depth=1, scope=scope)
            if nested.status == "matched":
                return nested

    return BarcodeResolveResponse(status="unknown", barcode_value=clean)


def _resolve_shipment_hook(db: Session, bc: Barcode) -> dict[str, Any] | None:
    """Resolve shipment summary when scanning a shipment barcode via /api/barcodes/resolve."""
    if bc.shipment_id is None:
        return None
    from app.services.shipment_service import get_shipment_detail

    detail = get_shipment_detail(db, bc.shipment_id)
    return detail.model_dump(mode="json")


def delete_barcode(
    db: Session,
    barcode_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    scope: BranchScope | None = None,
) -> None:
    """Delete a registered barcode entry and record an audit event. With a scope a serial
    barcode needs the serial's location in the active branch (404 outside the scope)."""
    bc = db.get(Barcode, barcode_id)
    if bc is None:
        raise NotFoundError("Barcode not found")
    if bc.serial_unit_id is not None:
        su = db.get(SerialUnit, bc.serial_unit_id)
        if su is not None:
            try:
                _assert_serial_in_scope(db, scope, su, for_write=True)
            except NotFoundError as exc:
                raise NotFoundError("Barcode not found") from exc
    val = bc.barcode_value
    db.delete(bc)
    record_audit(
        db,
        actor_id=actor_id,
        action="barcode.delete",
        entity_type="barcode",
        entity_id=str(barcode_id),
        details={"barcode_value": val},
    )
    db.commit()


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
