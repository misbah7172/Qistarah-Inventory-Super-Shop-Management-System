"""Cost redaction (Phase 1 part 3b, permission ``costs:read``).

Cost prices, stock values, COGS, margins and purchase-price variances are only serialized for
users holding ``costs:read`` (separate from ``inventory:read``). For everyone else those fields
are ``None`` (JSON ``null``, empty CSV cell): never 0, so a client cannot mistake "hidden" for
"free". Users without ``costs:read`` may not set cost fields either (403).

How it is applied:
- JSON responses of the stock / item / sales / purchasing routers go through
  ``app.api.redaction.cost_redacting_route``: after the endpoint has serialized its response the
  route walks the JSON and nulls every key in the router's field set, so list, detail, mutation,
  idempotent-replay and nested payloads (barcode resolve, quick sale, PO detail) are covered.
- CSV exports, report rows and Pydantic outputs call ``redact_costs`` explicitly before
  rendering.
- Writes call ``assert_can_write_costs`` on the request model.

GL statements (P&L, balance sheet, trial balance, account ledger, journals) are not redacted:
``accounting:read`` exposes the whole ledger, including COGS and inventory accounts, so a role
that should not see costs must not hold ``accounting:read``.

Payables are cost-gated at the permission level instead of field-redacted: vendor bill lines and
totals are the purchase price, bill discrepancy notes quote receipt costs, purchase-return costs
are WAC, supplier-invoice attachments show prices, recurring templates hold bill lines, AP aging
and purchases-by-vendor sum bills, and PO advance caps quote the order total. The codes in
``app.domain.permissions.COST_BEARING_PERMISSIONS`` (``payables:read|write|post|
override_discrepancy``, ``purchase_returns:write``, ``purchase_orders:advance``,
``recurring:read|write``) may only be held together with ``costs:read``: ``role_service``
rejects (422) a role created or saved with one of them but without ``costs:read``, and the
phase-29 migration revoked them from system roles lacking ``costs:read`` (viewer:
``payables:read``). A new endpoint showing vendor prices under another permission must add that
permission to the set (and to the frontend ``COST_BEARING_PERMISSIONS`` in ``lib/costs.ts``).
"""

from collections.abc import Iterable
from copy import deepcopy
from typing import Any

from pydantic import BaseModel

from app.core.exceptions import ForbiddenError
from app.domain.permissions import PermissionHolder, has_permission

COSTS_PERMISSION = "costs:read"

# Output keys that carry cost-type data, wherever they appear in a payload.
INVENTORY_COST_FIELDS: frozenset[str] = frozenset(
    {
        # audit details of a stock adjustment request
        "estimated_cost_impact",
        # items, balances, movements, receipts
        "unit_cost",
        "total_cost",
        "line_cost",
        "stock_value",
        "total_stock_value",
        # maker-checker stock adjustments
        "unit_cost_snapshot",
        "line_cost_impact",
        "total_cost_impact",
        # transfers and their reconciliation (in-transit is valued at cost)
        "line_dispatched_value",
        "total_dispatched_value",
        "total_received_value",
        "total_shortfall_value",
        "in_transit_gl_balance",
        "in_transit_subledger_value",
        "gl_variance",
        "interbranch_clearing_total",
        "interbranch_clearing_by_branch",
        # sales COGS and margins
        "cogs_unit_cost",
        "cogs_total",
        "total_cogs",
        "total_cogs_restored",
        "total_shrinkage_loss",
        "cogs",
        "gross_profit",
        "margin_percent",
        "gross_margin",
        "unit_cogs",
        "sni_gl_balance",
        "sni_variance",
        "uninvoiced_shipments_cogs",
        # BOM / manufacturing cost estimates
        "child_unit_cost",
        "estimated_unit_cost",
        "estimated_total_cost",
        "estimated_cost",
        # report columns
        "warehouse_unit_cost",
        "warehouse_stock_value",
        "loose_stock_value",
        "loose_value",
        "embedded_value",
        "total_physical_value",
        "open_value",
        # stock below zero: the cost difference when goods arrive; adjustments by reason
        "held_unit_cost",
        "incoming_unit_cost",
        "settlement_amount",
        "cost_value",
        # stock take: value of what is missing, of what is extra, and of what was not counted
        "loss_value",
        "gain_value",
        "net_value",
        "uncounted_value",
        # service subscriptions: what we pay the provider
        "recurring_cost",
        # purchase-price variance and inventory cost on bills / purchase returns
        "expected_unit_cost",
        "ppv_amount",
        "price_variance_amount",
        "inventory_reval_amount",
        "inventory_unit_cost",
        # minimum selling prices: close to the cost (phase 34). The reason is free text that
        # may quote the minimum.
        "min_price",
        "min_price_snapshot",
        "min_price_override_reason",
        "expected_min_price",
        "central_min_price",
        "old_min_price",
        "min_price_part",
        "min_line_total",
        "effective_min_price",
    }
)

# Vendor advances (PO prepayments): the amounts are capped by the order total and applied
# against bills, so paid / applied / refunded / available reveal the PO cost (e.g. a fully
# applied advance equals the billed total). Hidden from purchase_orders:read holders without
# costs:read (paying an advance, ``purchase_orders:advance``, requires costs:read).
VENDOR_ADVANCE_COST_FIELDS: frozenset[str] = frozenset(
    {"amount", "amount_applied", "amount_refunded", "amount_available"}
)

# Purchase orders: the line price IS the item's purchase cost, so the line and order totals,
# the amount still due and the settlement position (advances paid / applied / available /
# refunded and bills settled, from which the total can be derived) are hidden too.
PURCHASE_ORDER_COST_FIELDS: frozenset[str] = (
    INVENTORY_COST_FIELDS
    | VENDOR_ADVANCE_COST_FIELDS
    | {
        "line_total",
        "amount_due",
        "advance_paid",
        "advance_refunded",
        "advance_applied",
        "advance_available",
        "bills_settled",
    }
)

# Audit details keep the key names of their document. Some of them say only together with the
# kind of the record that they are a purchase or stock value ("total" of a bill, not of a sale).
AUDIT_COST_FIELDS: frozenset[str] = INVENTORY_COST_FIELDS | {"shortfall_value", "total_value"}
AUDIT_ENTITY_COST_FIELDS: dict[str, frozenset[str]] = {
    "journal_entry": frozenset({"total_debit", "total_credit"}),
    "opening_import_batch": frozenset({"total"}),
    "purchase_return": frozenset({"total_amount"}),
    "vendor_advance": frozenset({"amount"}),
    "vendor_bill": frozenset({"total"}),
    "vendor_payment": frozenset({"total_amount"}),
}

# Request fields a user without costs:read may not send with a value.
COST_INPUT_FIELDS: frozenset[str] = frozenset({"unit_cost", "recurring_cost"})

def can_see_costs(user: PermissionHolder | None) -> bool:
    """True when the user (or role) holds ``costs:read``."""
    return has_permission(user, COSTS_PERMISSION)


def redact_value(value: Any, fields: frozenset[str] = INVENTORY_COST_FIELDS) -> Any:
    """Return ``value`` with every key in ``fields`` set to None (recursively, in place for
    dicts / models). Works on Pydantic models, dicts and lists of either."""
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            if name in fields:
                # Out schemas declare these fields Optional; bypass assignment validation.
                object.__setattr__(value, name, None)
            else:
                redact_value(getattr(value, name), fields)
        return value
    if isinstance(value, dict):
        for key in list(value):
            if key in fields:
                value[key] = None
            else:
                redact_value(value[key], fields)
        return value
    if isinstance(value, list | tuple):
        for element in value:
            redact_value(element, fields)
    return value


def redact_costs[T](
    data: T,
    user: PermissionHolder | None,
    fields: Iterable[str] | None = None,
) -> T:
    """Null cost fields of ``data`` unless ``user`` holds ``costs:read``."""
    if can_see_costs(user):
        return data
    field_set = frozenset(fields) if fields is not None else INVENTORY_COST_FIELDS
    return redact_value(data, field_set)  # type: ignore[no-any-return]


def redact_audit_details(
    details: dict[str, Any], entity_type: str, user: PermissionHolder | None
) -> dict[str, Any]:
    """Audit details as ``user`` may see them; the stored ones are never changed."""
    fields = AUDIT_COST_FIELDS | AUDIT_ENTITY_COST_FIELDS.get(entity_type, frozenset())
    return redact_costs(deepcopy(details), user, fields)


def _sent_cost_fields(model: BaseModel, fields: frozenset[str], prefix: str = "") -> list[str]:
    found: list[str] = []
    for name in sorted(model.model_fields_set):
        value = getattr(model, name)
        if name in fields and value is not None:
            found.append(f"{prefix}{name}")
        elif isinstance(value, BaseModel):
            found.extend(_sent_cost_fields(value, fields, f"{prefix}{name}."))
        elif isinstance(value, list):
            for index, element in enumerate(value):
                if isinstance(element, BaseModel):
                    found.extend(_sent_cost_fields(element, fields, f"{prefix}{name}[{index}]."))
    return found


def assert_can_write_costs(
    payload: BaseModel,
    user: PermissionHolder | None,
    fields: Iterable[str] | None = None,
) -> None:
    """403 when a user without ``costs:read`` sends a cost field with a non-null value."""
    if can_see_costs(user):
        return
    field_set = frozenset(fields) if fields is not None else COST_INPUT_FIELDS
    sent = _sent_cost_fields(payload, field_set)
    if sent:
        raise ForbiddenError(
            "Permission 'costs:read' is required to set cost prices "
            f"({', '.join(sent)}); leave cost fields out"
        )


def require_costs_permission(user: PermissionHolder | None, what: str) -> None:
    """403 unless the user holds ``costs:read`` (for actions that are all about costs)."""
    if not can_see_costs(user):
        raise ForbiddenError(f"Permission 'costs:read' is required to {what}")
