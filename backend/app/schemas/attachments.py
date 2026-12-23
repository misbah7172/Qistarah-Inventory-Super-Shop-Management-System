"""Schemas for uploaded document attachments and the monthly folder browser."""

import uuid
from datetime import datetime

from pydantic import BaseModel

from app.domain.enums import AttachmentEntityType, AttachmentPartyType


class AttachmentOut(BaseModel):
    id: uuid.UUID
    entity_type: AttachmentEntityType
    entity_id: uuid.UUID
    document_number: str
    party_type: AttachmentPartyType
    party_id: uuid.UUID | None
    party_name: str
    period: str
    original_filename: str
    content_type: str
    size_bytes: int
    original_size_bytes: int
    width: int | None
    height: int | None
    # Same-origin URL served with the session cookie (use directly in <img src> / links).
    file_url: str
    uploaded_by_username: str
    uploaded_at: datetime


class FolderPartyOut(BaseModel):
    party_name: str
    file_count: int


class FolderMonthOut(BaseModel):
    """One month folder: its `vendors/` and `clients/` sub-folders."""

    period: str
    vendors: list[FolderPartyOut]
    clients: list[FolderPartyOut]
