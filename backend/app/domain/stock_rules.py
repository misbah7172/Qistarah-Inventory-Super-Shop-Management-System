"""Rules for stock adjustments by reason, and for stock below zero."""

from app.domain.enums import ItemType, StockAdjustmentReason

# These reasons only ever take stock out.
DECREASE_ONLY_REASONS: frozenset[str] = frozenset(
    {
        StockAdjustmentReason.EXPIRY.value,
        StockAdjustmentReason.LOSS.value,
        StockAdjustmentReason.SAMPLE.value,
    }
)

# Item types a sale may take below zero. The inherited assembly types never: their stock goes
# into other items at its cost. (Batch and expiry items will join the refused ones.)
NEGATIVE_STOCK_TYPES: frozenset[str] = frozenset({ItemType.GOODS.value})
