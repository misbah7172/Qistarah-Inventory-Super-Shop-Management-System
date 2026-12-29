import { useQuery, type QueryClient } from "@tanstack/react-query";
import { useRef } from "react";

import { useAuth } from "@/features/auth/useAuth";
import { connected, newKey, NoConnectionError } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import { BRANCH_HEADER } from "@/lib/branch";
import { toScaled } from "@/lib/units";
import type { CurrentDrawer, PaymentMode } from "@/types/api";

export const OPEN_DRAWER = "pos:open_drawer";
export const CLOSE_DRAWER = "pos:close_drawer";
export const DAY_CLOSE = "pos:day_close";

const DRAWER_KEY = ["cash", "current-drawer"];

/** The open cash drawer of the signed-in person. */
export function useCurrentDrawer() {
  const { hasPermission } = useAuth();
  return useQuery({
    queryKey: DRAWER_KEY,
    queryFn: () => connected(apiRequest<CurrentDrawer>("/drawer-sessions/current")),
    enabled: hasPermission(OPEN_DRAWER),
    // The shop day ends while the page is open.
    refetchInterval: 60_000,
  });
}

/** Account of the own open drawer, for account lists (see `moneyAccounts`). */
export function useOwnDrawerAccount(): string | null {
  return useCurrentDrawer().data?.session?.cash_account_id ?? null;
}

export function usePaymentModes(includeInactive = false) {
  return useQuery({
    queryKey: ["cash", "payment-modes", includeInactive],
    queryFn: () =>
      connected(apiRequest<PaymentMode[]>(`/payment-modes?include_inactive=${includeInactive}`)),
  });
}

/** Everything a cash move or a closing changes on other pages. */
export function refreshCash(queryClient: QueryClient): Promise<unknown> {
  return Promise.all(
    [["cash"], ["accounting"], ["banking"]].map((queryKey) =>
      queryClient.invalidateQueries({ queryKey })
    )
  );
}

/**
 * Sends requests that move cash. A repeat of the same request after a lost connection keeps its
 * key, so the server books it once; `branchId` is the branch the drawer belongs to.
 */
export function useCashPost() {
  const last = useRef<{ request: string; key: string } | null>(null);
  return async <T,>(path: string, body: unknown, branchId?: string): Promise<T> => {
    const request = `${path} ${JSON.stringify(body)}`;
    if (last.current?.request !== request) last.current = { request, key: newKey() };
    const result = await connected(
      apiRequest<T>(path, {
        method: "POST",
        headers: {
          "Idempotency-Key": last.current.key,
          ...(branchId ? { [BRANCH_HEADER]: branchId } : {}),
        },
        body: JSON.stringify(body),
      })
    );
    last.current = null;
    return result;
  };
}

export function errorText(error: Error): string {
  return error instanceof NoConnectionError
    ? "No connection. We do not know if it was saved. Press the button again; it will not be saved twice."
    : error.message;
}

/** Taka with at most two decimals, as a whole number of paisa; null when it is not an amount. */
export function paisa(value: string): bigint | null {
  const amount = toScaled(value, 2);
  return amount !== null && amount < 1_000_000_000_000n ? amount : null;
}

/** "2026-12-30" -> "30 Dec 2026", without a time zone in between. */
export function dayText(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", {
    timeZone: "UTC",
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}
