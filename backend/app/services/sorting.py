"""The ``sort`` parameter of the lists that arrive page by page: ``sku`` or ``-sku``."""

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from sqlalchemy.sql.elements import UnaryExpression

from app.core.exceptions import ForbiddenError, ValidationDomainError


def split_sort(
    sort: str | None,
    allowed: Iterable[str],
    *,
    cost_keys: frozenset[str] = frozenset(),
    can_see_costs: bool = True,
) -> tuple[str, bool] | None:
    """Column and "descending". The order of a list also tells its values, so a cost column needs
    ``costs:read``."""
    if not sort:
        return None
    key = sort.removeprefix("-")
    if key not in allowed:
        raise ValidationDomainError("This list cannot be sorted by that column")
    if key in cost_keys and not can_see_costs:
        raise ForbiddenError("Permission 'costs:read' required to sort by this column")
    return key, sort.startswith("-")


def order_by_sort(
    sort: str | None,
    columns: Mapping[str, Any],
    *,
    cost_keys: frozenset[str] = frozenset(),
    can_see_costs: bool = True,
) -> list[UnaryExpression[Any]]:
    """Order of the chosen column, empty values last. Add a unique column behind it, otherwise a
    row can be on two pages."""
    chosen = split_sort(sort, columns, cost_keys=cost_keys, can_see_costs=can_see_costs)
    if chosen is None:
        return []
    column = columns[chosen[0]]
    return [(column.desc() if chosen[1] else column.asc()).nulls_last()]


def sort_rows[T](
    rows: list[T],
    sort: str | None,
    values: Mapping[str, Callable[[T], Any]],
    *,
    cost_keys: frozenset[str] = frozenset(),
    can_see_costs: bool = True,
) -> list[T]:
    """The same for rows that are already in memory; equal rows keep their order."""
    chosen = split_sort(sort, values, cost_keys=cost_keys, can_see_costs=can_see_costs)
    if chosen is None:
        return rows
    value = values[chosen[0]]
    filled = [r for r in rows if value(r) is not None]
    empty = [r for r in rows if value(r) is None]
    return sorted(filled, key=value, reverse=chosen[1]) + empty
