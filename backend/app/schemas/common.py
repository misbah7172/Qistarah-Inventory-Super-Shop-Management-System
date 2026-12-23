"""Shared pagination and response schemas."""

from pydantic import BaseModel


class PaginatedResponse[T](BaseModel):
    """Standard paginated list response."""

    items: list[T]
    total: int
    page: int
    page_size: int
