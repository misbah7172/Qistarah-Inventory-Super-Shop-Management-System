"""Document attachments: upload, WebP optimization, monthly vendor/client folders.

Storage layout (relative to ATTACHMENTS_DIR)::

    2026-12/vendors/<vendor-or-payee>/QST-BILL-000012_1a2b3c4d.webp
    2026-12/clients/<customer>/QST-INV-000040_5e6f7a8b.pdf

The month is the document date (bill / expense / invoice date). Images are re-encoded to WebP
(EXIF rotation applied, long edge capped, metadata stripped); PDFs are stored unchanged. Access is
checked per document type: bills -> payables, expenses -> expenses, sales invoices -> sales.
"""

import hashlib
import io
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationDomainError
from app.domain.branch_scope import BranchScope
from app.domain.enums import AttachmentEntityType, AttachmentPartyType
from app.domain.permissions import PermissionHolder, has_permission
from app.models.attachments import DocumentAttachment
from app.models.auth import User
from app.models.payables import Expense, VendorBill
from app.models.sales import SalesInvoice
from app.models.shipment import Recipient
from app.schemas.attachments import AttachmentOut, FolderMonthOut, FolderPartyOut
from app.services.audit_service import record_audit
from app.services.branch_guard import can_access_branch

# Invoice photos stay readable at this size while shrinking phone pictures a lot.
MAX_IMAGE_EDGE = 2400
WEBP_QUALITY = 82
# Refuse decompression bombs well before they exhaust memory.
Image.MAX_IMAGE_PIXELS = 60_000_000
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF", "MPO"}
MAX_ATTACHMENTS_PER_DOCUMENT = 20

READ_PERMISSION = {
    AttachmentEntityType.VENDOR_BILL: "payables:read",
    AttachmentEntityType.EXPENSE: "expenses:read",
    AttachmentEntityType.SALES_INVOICE: "sales:read",
}
WRITE_PERMISSION = {
    AttachmentEntityType.VENDOR_BILL: "payables:write",
    AttachmentEntityType.EXPENSE: "expenses:write",
    AttachmentEntityType.SALES_INVOICE: "sales:write",
}
PARTY_FOLDER = {AttachmentPartyType.VENDOR: "vendors", AttachmentPartyType.CLIENT: "clients"}


@dataclass(frozen=True)
class _EntityInfo:
    number: str
    doc_date: date
    party_type: AttachmentPartyType
    party_id: uuid.UUID | None
    party_name: str


@dataclass(frozen=True)
class _StoredFile:
    data: bytes
    content_type: str
    extension: str
    width: int | None
    height: int | None


def _root() -> Path:
    return get_settings().attachments_dir


def readable_entity_types(role: PermissionHolder) -> list[AttachmentEntityType]:
    return [t for t, perm in READ_PERMISSION.items() if has_permission(role, perm)]


def _require(role: PermissionHolder, entity_type: AttachmentEntityType, *, write: bool) -> None:
    perm = (WRITE_PERMISSION if write else READ_PERMISSION)[entity_type]
    if not has_permission(role, perm):
        raise ForbiddenError(f"Permission '{perm}' is required for this document")


# Branch-scoped document types (Phase 1 parts 2b and 2c): every attachable document type.
_BRANCH_MODELS: dict[
    AttachmentEntityType, type[VendorBill] | type[Expense] | type[SalesInvoice]
] = {
    AttachmentEntityType.VENDOR_BILL: VendorBill,
    AttachmentEntityType.EXPENSE: Expense,
    AttachmentEntityType.SALES_INVOICE: SalesInvoice,
}
_NOT_FOUND = {
    AttachmentEntityType.VENDOR_BILL: "Vendor bill not found",
    AttachmentEntityType.EXPENSE: "Expense not found",
    AttachmentEntityType.SALES_INVOICE: "Sales invoice not found",
}


def _assert_entity_in_scope(
    db: Session,
    scope: BranchScope,
    entity_type: AttachmentEntityType,
    entity_id: uuid.UUID,
    *,
    for_write: bool = False,
    by_access: bool = False,
) -> None:
    """Attachments follow their document's branch: outside the scope they are 404.

    ``by_access`` checks only that the user may access the document's branch (not that it is
    the active one): file downloads come from ``<img src>`` / links that cannot send the
    ``X-Branch-Id`` header.
    """
    model = _BRANCH_MODELS.get(entity_type)
    if model is None:
        return
    if for_write:
        scope.require_write_branch()
    branch_id = db.scalar(select(model.branch_id).where(model.id == entity_id))
    visible = (
        branch_id is not None and can_access_branch(scope, branch_id)
        if by_access
        else scope.is_visible(branch_id)
    )
    if not visible:
        raise NotFoundError(_NOT_FOUND[entity_type])


def _visible_entities_clause(scope: BranchScope) -> ColumnElement[bool]:
    """Attachment rows whose document is inside the scope (for folder listings)."""
    parts: list[ColumnElement[bool]] = []
    for entity_type, model in _BRANCH_MODELS.items():
        ids = scope.filter(select(model.id), model.branch_id)
        parts.append(
            and_(
                DocumentAttachment.entity_type == entity_type.value,
                DocumentAttachment.entity_id.in_(ids),
            )
        )
    parts.append(
        DocumentAttachment.entity_type.not_in([t.value for t in _BRANCH_MODELS])
    )
    return or_(*parts)


def _recipient_name(db: Session, recipient_id: uuid.UUID | None) -> str | None:
    if recipient_id is None:
        return None
    rec = db.get(Recipient, recipient_id)
    return rec.name if rec else None


def _resolve_entity(
    db: Session, entity_type: AttachmentEntityType, entity_id: uuid.UUID
) -> _EntityInfo:
    if entity_type == AttachmentEntityType.VENDOR_BILL:
        bill = db.get(VendorBill, entity_id)
        if bill is None:
            raise NotFoundError("Vendor bill not found")
        return _EntityInfo(
            number=bill.bill_number,
            doc_date=bill.bill_date,
            party_type=AttachmentPartyType.VENDOR,
            party_id=bill.vendor_id,
            party_name=_recipient_name(db, bill.vendor_id) or "Unknown vendor",
        )
    if entity_type == AttachmentEntityType.EXPENSE:
        exp = db.get(Expense, entity_id)
        if exp is None:
            raise NotFoundError("Expense not found")
        return _EntityInfo(
            number=exp.expense_number,
            doc_date=exp.expense_date,
            party_type=AttachmentPartyType.VENDOR,
            party_id=exp.vendor_id,
            party_name=_recipient_name(db, exp.vendor_id) or exp.payee_name,
        )
    inv = db.get(SalesInvoice, entity_id)
    if inv is None:
        raise NotFoundError("Sales invoice not found")
    return _EntityInfo(
        number=inv.invoice_number,
        doc_date=inv.invoice_date,
        party_type=AttachmentPartyType.CLIENT,
        party_id=inv.customer_id,
        party_name=_recipient_name(db, inv.customer_id) or "Unknown client",
    )


def _slug(value: str, *, max_len: int = 60) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
    return cleaned[:max_len].rstrip("-._") or "unnamed"


def _optimize(data: bytes) -> _StoredFile:
    """PDF -> unchanged; image -> WebP (rotated upright, capped size, metadata dropped)."""
    if data[:5] == b"%PDF-":
        return _StoredFile(data, "application/pdf", "pdf", None, None)
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            probe.verify()
        if fmt not in ALLOWED_IMAGE_FORMATS:
            raise UnidentifiedImageError(fmt)
        with Image.open(io.BytesIO(data)) as opened:
            opened.seek(0)  # first frame of GIF/TIFF
            img = ImageOps.exif_transpose(opened)
            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            )
            img = img.convert("RGBA" if has_alpha else "RGB")
            img.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="WEBP", quality=WEBP_QUALITY, method=6)
            return _StoredFile(out.getvalue(), "image/webp", "webp", img.width, img.height)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValidationDomainError(
            "Unsupported file: upload a photo/scan (JPG, PNG, WebP, GIF, BMP, TIFF) or a PDF"
        ) from exc


def _to_out(att: DocumentAttachment, users: dict[uuid.UUID, str]) -> AttachmentOut:
    return AttachmentOut(
        id=att.id,
        entity_type=AttachmentEntityType(att.entity_type),
        entity_id=att.entity_id,
        document_number=att.document_number,
        party_type=AttachmentPartyType(att.party_type),
        party_id=att.party_id,
        party_name=att.party_name,
        period=att.period,
        original_filename=att.original_filename,
        content_type=att.content_type,
        size_bytes=att.size_bytes,
        original_size_bytes=att.original_size_bytes,
        width=att.width,
        height=att.height,
        file_url=f"/api/attachments/files/{att.id}",
        uploaded_by_username=users.get(att.uploaded_by, "unknown"),
        uploaded_at=att.uploaded_at,
    )


def _users(db: Session) -> dict[uuid.UUID, str]:
    return {u.id: u.username for u in db.scalars(select(User)).all()}


def upload_attachment(
    db: Session,
    *,
    entity_type: AttachmentEntityType,
    entity_id: uuid.UUID,
    filename: str,
    data: bytes,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder,
    scope: BranchScope,
) -> AttachmentOut:
    _require(actor_role, entity_type, write=True)
    _assert_entity_in_scope(db, scope, entity_type, entity_id, for_write=True)
    if not data:
        raise ValidationDomainError("The uploaded file is empty")
    info = _resolve_entity(db, entity_type, entity_id)
    existing = db.scalar(
        select(func.count())
        .select_from(DocumentAttachment)
        .where(
            DocumentAttachment.entity_type == entity_type.value,
            DocumentAttachment.entity_id == entity_id,
            DocumentAttachment.is_deleted.is_(False),
        )
    )
    if (existing or 0) >= MAX_ATTACHMENTS_PER_DOCUMENT:
        raise ValidationDomainError(
            f"{info.number} already has {MAX_ATTACHMENTS_PER_DOCUMENT} attachments"
        )

    stored = _optimize(data)
    att_id = uuid.uuid4()
    period = info.doc_date.strftime("%Y-%m")
    rel_path = (
        f"{period}/{PARTY_FOLDER[info.party_type]}/{_slug(info.party_name)}/"
        f"{_slug(info.number, max_len=40)}_{att_id.hex[:8]}.{stored.extension}"
    )
    target = _root() / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(stored.data)
    os.replace(tmp, target)

    try:
        att = DocumentAttachment(
            id=att_id,
            entity_type=entity_type.value,
            entity_id=entity_id,
            document_number=info.number,
            party_type=info.party_type.value,
            party_id=info.party_id,
            party_name=info.party_name[:160],
            period=period,
            original_filename=(Path(filename).name or "upload")[:255],
            content_type=stored.content_type,
            size_bytes=len(stored.data),
            original_size_bytes=len(data),
            width=stored.width,
            height=stored.height,
            storage_path=rel_path,
            sha256=hashlib.sha256(stored.data).hexdigest(),
            uploaded_by=actor_id,
        )
        db.add(att)
        record_audit(
            db,
            actor_id=actor_id,
            action="attachment.upload",
            entity_type=entity_type.value,
            entity_id=str(entity_id),
            details={
                "attachment_id": str(att_id),
                "document_number": info.number,
                "file": att.original_filename,
                "stored_as": rel_path,
                "bytes_before": len(data),
                "bytes_after": len(stored.data),
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        target.unlink(missing_ok=True)
        raise
    db.refresh(att)
    return _to_out(att, _users(db))


def list_attachments(
    db: Session,
    *,
    entity_type: AttachmentEntityType,
    entity_id: uuid.UUID,
    actor_role: PermissionHolder,
    scope: BranchScope,
) -> list[AttachmentOut]:
    _require(actor_role, entity_type, write=False)
    _assert_entity_in_scope(db, scope, entity_type, entity_id)
    rows = db.scalars(
        select(DocumentAttachment)
        .where(
            DocumentAttachment.entity_type == entity_type.value,
            DocumentAttachment.entity_id == entity_id,
            DocumentAttachment.is_deleted.is_(False),
        )
        .order_by(DocumentAttachment.uploaded_at)
    ).all()
    users = _users(db)
    return [_to_out(a, users) for a in rows]


def _get_live(db: Session, attachment_id: uuid.UUID) -> DocumentAttachment:
    att = db.get(DocumentAttachment, attachment_id)
    if att is None or att.is_deleted:
        raise NotFoundError("Attachment not found")
    return att


def get_attachment_file(
    db: Session, attachment_id: uuid.UUID, *, actor_role: PermissionHolder, scope: BranchScope
) -> tuple[Path, DocumentAttachment]:
    att = _get_live(db, attachment_id)
    entity_type = AttachmentEntityType(att.entity_type)
    _require(actor_role, entity_type, write=False)
    try:
        _assert_entity_in_scope(db, scope, entity_type, att.entity_id, by_access=True)
    except NotFoundError:
        raise NotFoundError("Attachment not found") from None
    root = _root().resolve()
    path = (root / att.storage_path).resolve()
    if root not in path.parents or not path.is_file():
        raise NotFoundError("Attachment file is missing on the server")
    return path, att


def delete_attachment(
    db: Session,
    attachment_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    actor_role: PermissionHolder,
    scope: BranchScope,
) -> None:
    """Soft delete: hidden everywhere, file kept on disk for the audit trail."""
    att = _get_live(db, attachment_id)
    entity_type = AttachmentEntityType(att.entity_type)
    _require(actor_role, entity_type, write=True)
    try:
        _assert_entity_in_scope(db, scope, entity_type, att.entity_id, for_write=True)
    except NotFoundError:
        raise NotFoundError("Attachment not found") from None
    att.is_deleted = True
    att.deleted_by = actor_id
    att.deleted_at = datetime.now(UTC)
    record_audit(
        db,
        actor_id=actor_id,
        action="attachment.delete",
        entity_type=att.entity_type,
        entity_id=str(att.entity_id),
        details={
            "attachment_id": str(att.id),
            "document_number": att.document_number,
            "file": att.original_filename,
        },
    )
    db.commit()


def list_folders(
    db: Session, *, actor_role: PermissionHolder, scope: BranchScope
) -> list[FolderMonthOut]:
    """Month folders (newest first), each with its vendors/ and clients/ sub-folders.

    Only attachments of documents inside the branch scope are counted."""
    types = [t.value for t in readable_entity_types(actor_role)]
    if not types:
        return []
    rows = db.execute(
        select(
            DocumentAttachment.period,
            DocumentAttachment.party_type,
            DocumentAttachment.party_name,
            func.count(),
        )
        .where(
            DocumentAttachment.is_deleted.is_(False),
            DocumentAttachment.entity_type.in_(types),
            _visible_entities_clause(scope),
        )
        .group_by(
            DocumentAttachment.period,
            DocumentAttachment.party_type,
            DocumentAttachment.party_name,
        )
        .order_by(DocumentAttachment.period.desc(), DocumentAttachment.party_name)
    ).all()
    months: dict[str, FolderMonthOut] = {}
    for period, party_type, party_name, count in rows:
        month = months.setdefault(period, FolderMonthOut(period=period, vendors=[], clients=[]))
        folder = month.vendors if party_type == AttachmentPartyType.VENDOR.value else month.clients
        folder.append(FolderPartyOut(party_name=party_name, file_count=int(count)))
    return list(months.values())


def browse_folder(
    db: Session,
    *,
    period: str,
    party_type: AttachmentPartyType,
    party_name: str | None,
    actor_role: PermissionHolder,
    scope: BranchScope,
) -> list[AttachmentOut]:
    if not re.fullmatch(r"\d{4}-\d{2}", period):
        raise ValidationDomainError("Month must look like 2026-12")
    types = [t.value for t in readable_entity_types(actor_role)]
    if not types:
        return []
    stmt = select(DocumentAttachment).where(
        DocumentAttachment.is_deleted.is_(False),
        DocumentAttachment.entity_type.in_(types),
        DocumentAttachment.period == period,
        DocumentAttachment.party_type == party_type.value,
        _visible_entities_clause(scope),
    )

    if party_name:
        stmt = stmt.where(DocumentAttachment.party_name == party_name)
    rows = db.scalars(
        stmt.order_by(DocumentAttachment.party_name, DocumentAttachment.uploaded_at)
    ).all()
    users = _users(db)
    return [_to_out(a, users) for a in rows]
