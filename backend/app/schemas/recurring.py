"""Schemas for ERP Phase 5b recurring transaction templates."""

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field

from app.domain.enums import RecurringFrequency, RecurringTemplateStatus, RecurringTemplateType


class RecurringTemplateCreateRequest(BaseModel):
    name: str = Field(min_length=3, max_length=160)
    template_type: RecurringTemplateType
    frequency: RecurringFrequency
    interval_count: int = Field(default=1, ge=1, le=366)
    start_date: date
    end_date: date | None = None
    max_occurrences: int | None = Field(default=None, ge=1, le=10000)
    due_in_days: int | None = Field(default=None, ge=0, le=365)
    notes: str | None = Field(default=None, max_length=1000)
    # Body of the target create request (journal entry / vendor bill / sales invoice).
    # Dates and post_immediately are set by the scheduler; drafts are never auto-posted.
    payload: dict[str, Any]


class RecurringTemplateUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=3, max_length=160)
    frequency: RecurringFrequency | None = None
    interval_count: int | None = Field(default=None, ge=1, le=366)
    end_date: date | None = None
    max_occurrences: int | None = Field(default=None, ge=1, le=10000)
    due_in_days: int | None = Field(default=None, ge=0, le=365)
    next_run_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    payload: dict[str, Any] | None = None
    status: RecurringTemplateStatus | None = None


class RecurringRunOut(BaseModel):
    id: uuid.UUID
    # Branch of the template (Phase 1); runs generate drafts in this branch.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    template_id: uuid.UUID
    template_name: str
    scheduled_date: date
    document_type: RecurringTemplateType | str
    document_id: uuid.UUID
    document_number: str
    document_status: str | None = None
    created_by_username: str | None = None
    created_at: datetime


class RecurringTemplateOut(BaseModel):
    id: uuid.UUID
    # Branch of the template (Phase 1); runs generate drafts in this branch.
    branch_id: uuid.UUID | None = None
    branch_code: str = ""
    name: str
    template_type: RecurringTemplateType | str
    frequency: RecurringFrequency | str
    interval_count: int
    start_date: date
    end_date: date | None = None
    max_occurrences: int | None = None
    due_in_days: int | None = None
    next_run_date: date | None = None
    occurrences_generated: int
    status: RecurringTemplateStatus | str
    payload: dict[str, Any]
    notes: str | None = None
    last_run_at: datetime | None = None
    last_error: str | None = None
    created_by_username: str | None = None
    created_at: datetime
    runs: list[RecurringRunOut] = Field(default_factory=list)


class RecurringRunDueRequest(BaseModel):
    as_of: date | None = None
    template_id: uuid.UUID | None = None


class RecurringRunError(BaseModel):
    template_id: uuid.UUID
    template_name: str
    scheduled_date: date
    error: str


class RecurringRunDueResult(BaseModel):
    as_of: date
    generated: list[RecurringRunOut]
    errors: list[RecurringRunError]
