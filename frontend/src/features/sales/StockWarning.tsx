import { useQueries } from "@tanstack/react-query";

import { formatNumber } from "@/components/common/StockStatusBadge";
import { useAuth } from "@/features/auth/useAuth";
import { apiRequest } from "@/lib/api";
import type { Balance, ItemWithStock } from "@/types/api";

export interface SoldQuantity {
  item: ItemWithStock | undefined;
  /** In the base unit. */
  quantity: number;
}

export interface StockProblem {
  allowed: boolean;
  text: string;
}

/**
 * Items of a sale that need more stock than the location has, per item id. Only a warning: the
 * API decides with the stock at the moment of posting.
 */
export function useStockProblems(
  lines: SoldQuantity[],
  locationId: string
): Map<string, StockProblem> {
  const canRead = useAuth().hasPermission("inventory:read");
  const sold = new Map<string, { item: ItemWithStock; quantity: number }>();
  for (const { item, quantity } of lines) {
    if (!item || item.item_type === "service") continue;
    const seen = sold.get(item.id);
    sold.set(item.id, { item, quantity: (seen?.quantity ?? 0) + quantity });
  }
  const entries = [...sold.values()];
  const results = useQueries({
    queries: entries.map(({ item }) => ({
      queryKey: ["items", "stock-of", item.id],
      queryFn: () => apiRequest<Balance[]>(`/inventory/balances?item_id=${item.id}`),
      enabled: canRead,
      staleTime: 15_000,
    })),
  });

  const problems = new Map<string, StockProblem>();
  entries.forEach(({ item, quantity }, i) => {
    const balances = results[i]?.data;
    if (!balances) return;
    // No location chosen: the main warehouse, else the only one with this item.
    const balance = locationId
      ? balances.find((b) => b.location_id === locationId)
      : (balances.find((b) => b.location_code === "MAIN") ??
        (balances.length === 1 ? balances[0] : undefined));
    if (!balance && !locationId && balances.length > 0) return;
    const available = Number(balance?.quantity_available ?? 0);
    const reserved = Number(balance?.quantity_reserved ?? 0);
    const expired = Number(balance?.quantity_expired ?? 0);
    const left = available - quantity;
    if (left >= 0) return;
    // Reserved stock is never sold below zero; the flag is missing on some lookups.
    const allowed = item.negative_stock_allowed === true && reserved === 0;
    problems.set(item.id, {
      allowed,
      text: allowed
        ? `Stock will go below zero (${formatNumber(left)} ${item.unit_of_measure})`
        : `Not enough stock: ${formatNumber(available)} ${item.unit_of_measure} available here${
            expired > 0
              ? `. ${formatNumber(expired)} ${item.unit_of_measure} are expired and cannot be sold`
              : ""
          }`,
    });
  });
  return problems;
}

export function StockWarning({ problem }: { problem: StockProblem | undefined }) {
  if (!problem) return null;
  return (
    <div className={`text-xs ${problem.allowed ? "text-amber-700" : "text-destructive"}`}>
      {problem.text}
    </div>
  );
}
