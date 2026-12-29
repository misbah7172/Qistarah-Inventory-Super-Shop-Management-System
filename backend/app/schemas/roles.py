"""Role, permission catalogue and role-assignment schemas."""

import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import RoleDataScope

_ROLE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")

Pct = Annotated[
    Decimal, Field(ge=Decimal("0"), le=Decimal("100"), max_digits=7, decimal_places=4)
]
Amount = Annotated[Decimal, Field(ge=Decimal("0"), max_digits=14, decimal_places=4)]


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    clean = value.strip()
    return clean or None


class RoleSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str


class RoleLimitsOut(BaseModel):
    """Discount limits of a role (stored now, enforced from Phase 3)."""

    max_line_discount_pct: Decimal | None = None
    max_invoice_discount_pct: Decimal | None = None
    max_discount_amount: Decimal | None = None


class AuthRoleOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    data_scope: RoleDataScope
    is_active: bool
    limits: RoleLimitsOut


class RoleOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    name_bn: str | None
    description: str | None
    is_system: bool
    is_active: bool
    data_scope: RoleDataScope
    max_line_discount_pct: Decimal | None
    max_invoice_discount_pct: Decimal | None
    max_discount_amount: Decimal | None
    single_active_session: bool
    permissions: list[str]
    user_count: int
    created_at: datetime
    updated_at: datetime


class _RoleFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("name", check_fields=False)
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        clean = v.strip()
        if not clean:
            raise ValueError("Role name cannot be empty")
        return clean

    @field_validator("name_bn", "description", check_fields=False)
    @classmethod
    def _optional(cls, v: str | None) -> str | None:
        return _clean_optional(v)


class RoleCreateRequest(_RoleFields):
    code: str = Field(min_length=2, max_length=48)
    name: str = Field(min_length=1, max_length=128)
    name_bn: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    is_active: bool = True
    data_scope: RoleDataScope = RoleDataScope.ASSIGNED
    max_line_discount_pct: Pct | None = None
    max_invoice_discount_pct: Pct | None = None
    max_discount_amount: Amount | None = None
    single_active_session: bool = False
    permissions: list[str] = Field(default_factory=list)

    @field_validator("code")
    @classmethod
    def _code(cls, v: str) -> str:
        clean = v.strip().lower()
        if not _ROLE_CODE_RE.match(clean):
            raise ValueError(
                "Role code must start with a letter and contain only a-z, 0-9 and '_'"
            )
        return clean


class RoleUpdateRequest(_RoleFields):
    """Partial update; the code of a role cannot change. Nullable fields may be cleared."""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    name_bn: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None
    data_scope: RoleDataScope | None = None
    max_line_discount_pct: Pct | None = None
    max_invoice_discount_pct: Pct | None = None
    max_discount_amount: Amount | None = None
    single_active_session: bool | None = None
    permissions: list[str] | None = None


class PermissionDefOut(BaseModel):
    code: str
    module: str
    action: str
    label_en: str
    label_bn: str
    sensitive: bool


class PermissionModuleOut(BaseModel):
    module: str
    permissions: list[PermissionDefOut]
