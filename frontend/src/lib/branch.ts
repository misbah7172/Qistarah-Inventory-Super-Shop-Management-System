import type { QueryClient } from "@tanstack/react-query";

import type { AuthMeResponse } from "@/types/api";

/** Per-tab active branch (sessionStorage), sent to the API as `X-Branch-Id`. */
export const ACTIVE_BRANCH_STORAGE_KEY = "qistarah.activeBranch";
export const BRANCH_HEADER = "X-Branch-Id";
export const ALL_BRANCHES = "all";

export function getActiveBranch(): string | null {
  try {
    return window.sessionStorage.getItem(ACTIVE_BRANCH_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setActiveBranch(value: string | null): void {
  try {
    if (value) {
      window.sessionStorage.setItem(ACTIVE_BRANCH_STORAGE_KEY, value);
    } else {
      window.sessionStorage.removeItem(ACTIVE_BRANCH_STORAGE_KEY);
    }
  } catch {
    // sessionStorage unavailable: the server falls back to the user's default branch.
  }
}

/** Drop a stored branch the user can no longer use, so requests fall back to the default. */
export function reconcileActiveBranch(me: AuthMeResponse): void {
  const stored = getActiveBranch();
  if (!stored) return;
  if (stored === ALL_BRANCHES) {
    if (!me.can_view_all_branches) setActiveBranch(null);
    return;
  }
  if (!me.branches.some((b) => b.id === stored)) setActiveBranch(null);
}

/** Switch the active branch and discard all branch-dependent cached data. */
export function switchActiveBranch(queryClient: QueryClient, value: string): void {
  setActiveBranch(value);
  const notAuth = (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== "auth";
  queryClient.removeQueries({ type: "inactive", predicate: notAuth });
  void queryClient.resetQueries({ type: "active", predicate: notAuth });
}
