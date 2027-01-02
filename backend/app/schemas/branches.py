"""Branch master and user-branch assignment schemas."""

import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.prices import PriceConflictOut

_CODE_RE = re.compile(r"^[A-Z0-9_-]+$")


def _clean_code(value: str, label: str) -> str:
    clean = value.strip().upper()
    if not clean:
        raise ValueError(f"{label} cannot be empty")
    if not _CODE_RE.match(clean):
        raise ValueError(f"{label} may contain only letters, digits, '-' and '_'")
    return clean


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    clean = value.strip()
    return clean or None


class BranchCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=128)
    name_bn: str | None = Field(default=None, max_length=128)
    address: str | None = Field(default=None, max_length=2000)
    phone: str | None = Field(default=None, max_length=48)
    invoice_prefix: str | None = Field(default=None, max_length=16)
    vat_bin: str | None = Field(default=None, max_length=32)
    price_lock: bool = False
    is_head_office: bool = False
    is_active: bool = True

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        return _clean_code(v, "Branch code")

    @field_validator("invoice_prefix")
    @classmethod
    def _prefix(cls, v: str | None) -> str | None:
        clean = _clean_optional(v)
        return None if clean is None else _clean_code(clean, "Invoice prefix")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        clean = v.strip()
        if not clean:
            raise ValueError("Branch name cannot be empty")
        return clean

    @field_validator("name_bn", "address", "phone", "vat_bin")
    @classmethod
    def _optional(cls, v: str | None) -> str | None:
        return _clean_optional(v)


class BranchUpdateRequest(BaseModel):
    """Partial update; nullable text fields may be cleared by sending ``null``."""

    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(default=None, min_length=1, max_length=16)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    name_bn: str | None = Field(default=None, max_length=128)
    address: str | None = Field(default=None, max_length=2000)
    phone: str | None = Field(default=None, max_length=48)
    invoice_prefix: str | None = Field(default=None, max_length=16)
    vat_bin: str | None = Field(default=None, max_length=32)
    price_lock: bool | None = None
    is_head_office: bool | None = None
    is_active: bool | None = None

    @field_validator("code")
    @classmethod
    def _code(cls, v: str | None) -> str | None:
        return None if v is None else _clean_code(v, "Branch code")

    @field_validator("invoice_prefix")
    @classmethod
    def _prefix(cls, v: str | None) -> str | None:
        clean = _clean_optional(v)
        return None if clean is None else _clean_code(clean, "Invoice prefix")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        clean = v.strip()
        if not clean:
            raise ValueError("Branch name cannot be empty")
        return clean

    @field_validator("name_bn", "address", "phone", "vat_bin")
    @classmethod
    def _optional(cls, v: str | None) -> str | None:
        return _clean_optional(v)


class BranchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    name_bn: str | None
    address: str | None
    phone: str | None
    invoice_prefix: str | None
    vat_bin: str | None
    logo_id: uuid.UUID | None
    price_lock: bool
    is_head_office: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime


class BranchUpdateOut(BranchOut):
    """After switching the price lock off: prices of the branch below the head-office minimum."""

    conflicts: list[PriceConflictOut] = Field(default_factory=list)
    other_conflicts: int = 0


class BranchSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    is_head_office: bool


class UserBranchAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    default_branch_id: uuid.UUID


class UserBranchAssignmentOut(BaseModel):
    user_id: uuid.UUID
    branch_ids: list[uuid.UUID]
    default_branch_id: uuid.UUID | None
    branches: list[BranchSummaryOut]
