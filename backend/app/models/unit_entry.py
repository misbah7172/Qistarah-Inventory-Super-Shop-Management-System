"""Columns for a document line typed in a pack unit (carton, dozen).

Every ``quantity*``, ``unit_price`` and ``unit_cost`` column of a line stays per base unit; these
columns only remember what was typed, for display, printing and the edit form. All NULL = the
line was entered in the base unit. The CHECK makes the database refuse a line whose base
quantity is not exactly the typed quantity times the unit's factor.
"""

from decimal import Decimal

from sqlalchemy import CheckConstraint, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column


class EnteredQuantity:
    """Unit code, factor (a snapshot: later factor edits do not change it) and quantity."""

    entered_unit_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    unit_factor: Mapped[Decimal | None] = mapped_column(Numeric(14, 6), nullable=True)
    entered_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)


class EnteredPrice(EnteredQuantity):
    entered_unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)


class EnteredCost(EnteredQuantity):
    """Purchase orders and receipts: the price is the item's cost (hidden without costs:read)."""

    entered_unit_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)


def entry_checks(base_quantity: str, price: str | None = None) -> tuple[CheckConstraint, ...]:
    checks = [
        CheckConstraint(
            "num_nonnulls(entered_unit_code, unit_factor, entered_quantity) IN (0, 3)",
            name="entry_complete",
        ),
        CheckConstraint(
            f"entered_quantity IS NULL OR (unit_factor > 0 "
            f"AND {base_quantity} = entered_quantity * unit_factor)",
            name="entry_matches_base",
        ),
    ]
    if price is not None:
        checks.append(
            CheckConstraint(
                f"({price} IS NULL) = (entered_unit_code IS NULL) AND ({price} IS NULL "
                f"OR {price} >= 0)",
                name="entry_price",
            )
        )
    return tuple(checks)
