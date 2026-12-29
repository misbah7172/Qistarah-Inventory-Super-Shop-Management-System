"""Authentication and user management schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.branches import BranchSummaryOut
from app.schemas.roles import AuthRoleOut, RoleSummaryOut


class LoginRequest(BaseModel):
    identifier: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=255)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    email: str
    full_name: str
    role: RoleSummaryOut
    is_active: bool
    created_at: datetime
    updated_at: datetime


class AuthMeResponse(BaseModel):
    user: UserOut
    permissions: list[str]
    role: AuthRoleOut
    # Active branches the user may work in, their default, and whether "All branches" is allowed.
    branches: list[BranchSummaryOut] = Field(default_factory=list)
    default_branch_id: uuid.UUID | None = None
    can_view_all_branches: bool = False
    must_change_password: bool
    idle_timeout_minutes: int


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=255)
    new_password: str = Field(min_length=8, max_length=128)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    email: str = Field(min_length=5, max_length=255)
    full_name: str = Field(min_length=2, max_length=128)
    password: str = Field(min_length=8, max_length=128)
    role_id: uuid.UUID


class UserUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=128)
    role_id: uuid.UUID | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)
