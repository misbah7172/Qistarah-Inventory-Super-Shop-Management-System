"""Purchase order lifecycle transition validation."""

from app.core.exceptions import ValidationDomainError
from app.domain.enums import PurchaseOrderStatus

ALLOWED_PO_TRANSITIONS: dict[PurchaseOrderStatus, frozenset[PurchaseOrderStatus]] = {
    PurchaseOrderStatus.DRAFT: frozenset(
        {PurchaseOrderStatus.ORDERED, PurchaseOrderStatus.CANCELLED}
    ),
    PurchaseOrderStatus.ORDERED: frozenset(
        {
            PurchaseOrderStatus.PARTIALLY_RECEIVED,
            PurchaseOrderStatus.RECEIVED,
            PurchaseOrderStatus.CANCELLED,
        }
    ),
    PurchaseOrderStatus.PARTIALLY_RECEIVED: frozenset(
        {
            PurchaseOrderStatus.PARTIALLY_RECEIVED,
            PurchaseOrderStatus.RECEIVED,
            PurchaseOrderStatus.CANCELLED,
        }
    ),
    PurchaseOrderStatus.RECEIVED: frozenset(),
    PurchaseOrderStatus.CANCELLED: frozenset(),
}


def validate_po_transition(
    current: PurchaseOrderStatus | str, target: PurchaseOrderStatus | str
) -> tuple[PurchaseOrderStatus, PurchaseOrderStatus]:
    cur_status = PurchaseOrderStatus(current)
    tgt_status = PurchaseOrderStatus(target)
    if tgt_status not in ALLOWED_PO_TRANSITIONS[cur_status]:
        allowed = ", ".join(sorted(s.value for s in ALLOWED_PO_TRANSITIONS[cur_status]))
        raise ValidationDomainError(
            f"Invalid purchase order transition '{cur_status.value}' -> '{tgt_status.value}'. "
            f"Allowed next statuses: [{allowed or 'none'}]"
        )
    return cur_status, tgt_status
