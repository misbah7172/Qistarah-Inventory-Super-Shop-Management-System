import { useAuth } from "@/features/auth/useAuth";

/**
 * Cost redaction (Phase 1 part 3b). Cost prices, stock values, COGS and margins are only
 * sent by the API to users holding `costs:read`; for everyone else those fields are `null`.
 * Use this to hide cost columns, inputs and totals (and to leave cost fields out of
 * requests, which the API rejects with 403 without `costs:read`). Never derive a margin or a
 * total from fields that can be hidden.
 */
export const COSTS_PERMISSION = "costs:read";

export function useCanSeeCosts(): boolean {
  const { hasPermission } = useAuth();
  return hasPermission(COSTS_PERMISSION);
}

/** Keys the API nulls without `costs:read` (mirrors backend `INVENTORY_COST_FIELDS`). */
export const COST_FIELDS: ReadonlySet<string> = new Set([
  "unit_cost",
  "total_cost",
  "line_cost",
  "stock_value",
  "total_stock_value",
  "unit_cost_snapshot",
  "line_cost_impact",
  "total_cost_impact",
  "estimated_cost_impact",
  "line_dispatched_value",
  "total_dispatched_value",
  "total_received_value",
  "total_shortfall_value",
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
  "child_unit_cost",
  "estimated_unit_cost",
  "estimated_total_cost",
  "estimated_cost",
  "warehouse_unit_cost",
  "warehouse_stock_value",
  "loose_stock_value",
  "loose_value",
  "embedded_value",
  "total_physical_value",
  "open_value",
  "recurring_cost",
  "min_price",
  "min_price_snapshot",
  "min_price_override_reason",
  "expected_min_price",
  "central_min_price",
  "old_min_price",
  "min_price_part",
  "min_line_total",
  "held_unit_cost",
  "incoming_unit_cost",
  "settlement_amount",
  "cost_value",
  "loss_value",
  "gain_value",
  "net_value",
  "uncounted_value",
  "effective_min_price",
]);

/**
 * Permissions whose screens show vendor purchase prices without field redaction (vendor bills,
 * purchase returns, recurring templates, PO advances, minimum prices). A role may only hold them together with
 * `costs:read`; the API rejects such a role with 422. Mirrors backend
 * `app.domain.permissions.COST_BEARING_PERMISSIONS`.
 */
export const COST_BEARING_PERMISSIONS: ReadonlySet<string> = new Set([
  "payables:read",
  "payables:write",
  "payables:post",
  "payables:override_discrepancy",
  "purchase_returns:write",
  "purchase_orders:advance",
  "recurring:read",
  "recurring:write",
  "prices:write",
  "prices:manage",
]);

/** Cost-bearing codes in `codes` when `costs:read` is missing (else empty), sorted. */
export function costBearingWithoutCosts(codes: ReadonlySet<string>): string[] {
  if (codes.has(COSTS_PERMISSION)) return [];
  return [...codes].filter((c) => COST_BEARING_PERMISSIONS.has(c)).sort();
}
