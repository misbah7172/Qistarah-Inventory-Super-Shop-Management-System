import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { apiRequest } from "@/lib/api";
import type { LineUnit } from "@/lib/units";
import type { PriceTier, ResolvedPrice } from "@/types/api";

/** Prices change at midnight in Dhaka, wherever the browser is. "2026-12-26". */
export function businessToday(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Dhaka",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

/** "100.0000" -> "100", without going through a float. */
export function trimDecimal(value: string | null | undefined): string {
  if (!value) return "";
  return value.includes(".") ? value.replace(/\.?0+$/, "") : value;
}

export function usePriceTiers(enabled = true) {
  return useQuery({
    queryKey: ["prices", "tiers"],
    queryFn: () => apiRequest<PriceTier[]>("/price-tiers"),
    enabled,
    staleTime: 60_000,
  });
}

export interface ListPrices {
  /** Price list entry for an item in a unit; undefined while loading or when there is none. */
  find: (itemId: string, unit: LineUnit) => ResolvedPrice | undefined;
  /** Prices of the current items, customer and day are still on their way. */
  pending: boolean;
}

/** Items per request; the API takes at most 200. */
const BATCH = 200;

/** What the customer pays for the items in the active branch, per unit. */
export function useListPrices(
  itemIds: string[],
  { customerId, onDate, enabled = true }: { customerId?: string; onDate?: string; enabled?: boolean }
): ListPrices {
  const ids = [...new Set(itemIds.filter(Boolean))].sort();
  const active = enabled && ids.length > 0;
  const query = useQuery({
    queryKey: ["prices", "resolve", customerId ?? "", onDate ?? "", ids],
    queryFn: async () => {
      const found = new Map<string, ResolvedPrice[]>();
      for (let start = 0; start < ids.length; start += BATCH) {
        const rows = await apiRequest<ResolvedPrice[]>("/prices/resolve", {
          method: "POST",
          body: JSON.stringify({
            item_ids: ids.slice(start, start + BATCH),
            customer_id: customerId || null,
            on_date: onDate || null,
          }),
        });
        rows.forEach((row) => found.set(row.item_id, [...(found.get(row.item_id) ?? []), row]));
      }
      return found;
    },
    enabled: active,
    placeholderData: keepPreviousData,
  });
  return {
    find: (itemId, unit) =>
      query.data
        ?.get(itemId)
        ?.find((row) =>
          unit
            ? !row.is_base_unit &&
              row.unit_code === unit.unit_code &&
              // A saved line can have an older factor than the price list.
              Number(row.unit_factor) === Number(unit.unit_factor)
            : row.is_base_unit
        ),
    pending: active && (query.isPending || query.isPlaceholderData),
  };
}

/** "1.5" -> 15000n; null when it is not a plain number with up to 4 decimals. */
function tenThousandths(value: string): bigint | null {
  const match = /^(\d*)(?:\.(\d*?)0*)?$/.exec(value.trim());
  if (!match || !(match[1] || match[2]) || (match[2] ?? "").length > 4) return null;
  return BigInt(match[1] + (match[2] ?? "").padEnd(4, "0"));
}

/**
 * Minimum of a line with a part of a pack: whole packs at the pack minimum, the rest at the
 * minimum of its pieces. Null for whole quantities (the minimum per unit says it all).
 */
export function partPackMinimum(listed: ResolvedPrice, quantity: string): string | null {
  const typed = tenThousandths(quantity);
  if (typed === null || listed.is_base_unit || listed.min_price_part === null) return null;
  const part = typed % 10_000n;
  if (part === 0n) return null;
  const whole = tenThousandths(listed.min_price ?? "0") ?? 0n;
  const rest = tenThousandths(listed.min_price_part) ?? 0n;
  // Rounded up to 4 decimals, like the server shows it.
  const total = (typed / 10_000n) * whole + (part * rest + 9_999n) / 10_000n;
  const digits = total.toString().padStart(5, "0");
  return `${digits.slice(0, -4)}.${digits.slice(-4)}`;
}

/** Request fields for selling below the minimum price; nothing without a reason. */
export function minPriceOverride(reason: string | undefined): Record<string, unknown> {
  return reason
    ? { allow_min_price_override: true, min_price_override_reason: reason }
    : {};
}
