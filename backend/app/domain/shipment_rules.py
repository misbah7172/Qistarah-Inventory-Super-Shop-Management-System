"""Shipment lifecycle transition state machine and validation rules."""

from app.core.exceptions import ValidationDomainError
from app.domain.enums import ShipmentStatus

ALLOWED_SHIPMENT_TRANSITIONS: dict[ShipmentStatus, frozenset[ShipmentStatus]] = {
    ShipmentStatus.DRAFT: frozenset({ShipmentStatus.PREPARED, ShipmentStatus.CANCELLED}),
    ShipmentStatus.PREPARED: frozenset({ShipmentStatus.DISPATCHED, ShipmentStatus.CANCELLED}),
    ShipmentStatus.DISPATCHED: frozenset(
        {
            ShipmentStatus.IN_TRANSIT,
            ShipmentStatus.OUT_FOR_DELIVERY,
            ShipmentStatus.DELIVERED,
        }
    ),
    ShipmentStatus.IN_TRANSIT: frozenset(
        {
            ShipmentStatus.OUT_FOR_DELIVERY,
            ShipmentStatus.DELIVERY_FAILED,
            ShipmentStatus.DELIVERED,
        }
    ),
    ShipmentStatus.OUT_FOR_DELIVERY: frozenset(
        {
            ShipmentStatus.DELIVERED,
            ShipmentStatus.DELIVERY_FAILED,
        }
    ),
    ShipmentStatus.DELIVERY_FAILED: frozenset(
        {
            ShipmentStatus.OUT_FOR_DELIVERY,
            ShipmentStatus.RETURNED,
        }
    ),
    ShipmentStatus.DELIVERED: frozenset({ShipmentStatus.RETURNED}),
    ShipmentStatus.RETURNED: frozenset(),
    ShipmentStatus.CANCELLED: frozenset(),
}


def validate_shipment_transition(
    current: ShipmentStatus | str, target: ShipmentStatus | str
) -> tuple[ShipmentStatus, ShipmentStatus]:
    """Validate and return (current_enum, target_enum) or raise ValidationDomainError."""
    cur_status = ShipmentStatus(current)
    tgt_status = ShipmentStatus(target)
    if cur_status == tgt_status:
        raise ValidationDomainError(f"Shipment is already in '{cur_status.value}' status")
    if tgt_status not in ALLOWED_SHIPMENT_TRANSITIONS[cur_status]:
        allowed = ", ".join(sorted(s.value for s in ALLOWED_SHIPMENT_TRANSITIONS[cur_status]))
        raise ValidationDomainError(
            f"Invalid shipment transition '{cur_status.value}' -> '{tgt_status.value}'. "
            f"Allowed next statuses: [{allowed or 'none'}]"
        )
    return cur_status, tgt_status
