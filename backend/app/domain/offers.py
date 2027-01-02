"""Rules of an offer and what it saves (phase 46). Pure calculation, no database.

An offer looks at all pieces of one product on a bill together, in base units. The saving is
spread over the lines by ``pos_service``, like every other discount.
"""

from collections.abc import Sequence
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

ZERO = Decimal("0")
HUNDRED = Decimal("100")
STEP = Decimal("0.0001")

Percent = Annotated[Decimal, Field(gt=0, lt=100, max_digits=5, decimal_places=2)]


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PercentRule(_Rule):
    kind: Literal["percent"]
    percent: Percent


class FixedPriceRule(_Rule):
    """This price per base unit."""

    kind: Literal["fixed_price"]
    price: Annotated[Decimal, Field(gt=0, lt=10**9, decimal_places=2)]


class BuyGetRule(_Rule):
    """Of every ``buy + free`` pieces, ``free`` cost nothing."""

    kind: Literal["buy_get"]
    buy: Annotated[int, Field(ge=1, le=1000)]
    free: Annotated[int, Field(ge=1, le=1000)]


class SlabStep(_Rule):
    from_quantity: Annotated[Decimal, Field(gt=0, lt=10**7, decimal_places=4)]
    percent: Percent


class SlabRule(_Rule):
    """The more pieces, the higher the percentage for all of them."""

    kind: Literal["slab"]
    steps: Annotated[tuple[SlabStep, ...], Field(min_length=1, max_length=10)]

    @model_validator(mode="after")
    def _rising(self) -> "SlabRule":
        for low, high in zip(self.steps, self.steps[1:], strict=False):
            if high.from_quantity <= low.from_quantity or high.percent <= low.percent:
                raise ValueError("Every step needs a larger quantity and a higher discount")
        return self


OfferRule = Annotated[
    PercentRule | FixedPriceRule | BuyGetRule | SlabRule, Field(discriminator="kind")
]
_ADAPTER: TypeAdapter[Any] = TypeAdapter(OfferRule)  # type: ignore[arg-type]

# (quantity in base units, value before every discount) of one line
Part = tuple[Decimal, Decimal]


def parse_rule(data: Any) -> OfferRule:
    rule: OfferRule = _ADAPTER.validate_python(data)
    return rule


def _money(value: Decimal) -> Decimal:
    return value.quantize(STEP, rounding=ROUND_HALF_UP)


def saving(rule: OfferRule, parts: Sequence[Part]) -> Decimal:
    """What the offer takes off these lines of one product; never more than their value."""
    quantity = sum((q for q, _ in parts), ZERO)
    value = sum((v for _, v in parts), ZERO)
    if quantity <= ZERO:
        return ZERO
    if isinstance(rule, PercentRule):
        return _money(value * rule.percent / HUNDRED)
    if isinstance(rule, FixedPriceRule):
        return sum((max(ZERO, _money(v - q * rule.price)) for q, v in parts), ZERO)
    if isinstance(rule, SlabRule):
        reached = [s.percent for s in rule.steps if quantity >= s.from_quantity]
        return _money(value * reached[-1] / HUNDRED) if reached else ZERO
    left = (quantity // (rule.buy + rule.free)) * rule.free
    total = ZERO
    # The cheapest pieces are the free ones (a carton can be cheaper per piece).
    for q, v in sorted((p for p in parts if p[0] > ZERO), key=lambda p: p[1] / p[0]):
        taken = min(left, q)
        total += v * taken / q
        left -= taken
    return min(_money(total), value)


def depends_on_quantity(rule: OfferRule) -> bool:
    """Whether fewer pieces can lose (a part of) the offer: then a return calculates again."""
    return isinstance(rule, BuyGetRule | SlabRule)


def lowest_price(rule: OfferRule, price: Decimal, size: Decimal) -> Decimal:
    """The least one unit of ``size`` base units can cost with this offer, not rounded."""
    if isinstance(rule, PercentRule):
        return price * (HUNDRED - rule.percent) / HUNDRED
    if isinstance(rule, FixedPriceRule):
        return min(price, rule.price * size)
    if isinstance(rule, SlabRule):
        return price * (HUNDRED - rule.steps[-1].percent) / HUNDRED
    return price * rule.buy / (rule.buy + rule.free)


def missing_free(rule: OfferRule, quantity: Decimal) -> int:
    """Free pieces the customer may still take with what is on the bill."""
    if not isinstance(rule, BuyGetRule):
        return 0
    over = quantity % (rule.buy + rule.free)
    return int(rule.buy + rule.free - over) if over >= rule.buy else 0


def spread(amount: Decimal, values: Sequence[Decimal]) -> list[Decimal]:
    """``amount`` in proportion to ``values``: adds up exactly, and no share is above its value."""
    total = sum(values, ZERO)
    if amount <= ZERO or total <= ZERO:
        return [ZERO for _ in values]
    shares = [(amount * v / total).quantize(STEP, rounding=ROUND_DOWN) for v in values]
    rest = amount - sum(shares, ZERO)
    # At most one step per line is left; the biggest lines take it.
    for i in sorted(range(len(values)), key=lambda i: values[i], reverse=True):
        part = min(rest, values[i] - shares[i])
        shares[i] += part
        rest -= part
    return shares
