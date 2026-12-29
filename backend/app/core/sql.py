"""Small query helpers."""

from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, String, any_, bindparam
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import NullType


def in_array(column: Any, values: Iterable[Any]) -> ColumnElement[bool]:
    """``column = ANY(array)``: one parameter however many values there are, for the bulk lookups
    of imports. An ``IN`` list has one parameter per value, and PostgreSQL takes 65,535."""
    # ``func.lower`` and ``func.upper`` have no type of their own.
    kind = String() if isinstance(column.type, NullType) else column.type
    array = bindparam(None, list(values), type_=ARRAY(kind), unique=True)
    return column == any_(array)  # type: ignore[no-any-return]
