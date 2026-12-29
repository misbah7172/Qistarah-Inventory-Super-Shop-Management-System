import { useEffect, useRef } from "react";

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

/** The single branch requests write to: the stored tab branch, else the user's default.
 *  Returns null while "All branches" is selected (writes are rejected then). */
export function resolveWriteBranch(defaultBranchId: string | null): string | null {
  const stored = getActiveBranch();
  if (stored === ALL_BRANCHES) return null;
  return stored ?? defaultBranchId;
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

const switchListeners = new Set<() => void>();

/** Reset what a page keeps of the old branch: chosen locations, batches, counted quantities. */
export function useOnBranchSwitch(reset: () => void): void {
  const latest = useRef(reset);
  useEffect(() => {
    latest.current = reset;
  });
  useEffect(() => {
    const listener = () => latest.current();
    switchListeners.add(listener);
    return () => {
      switchListeners.delete(listener);
    };
  }, []);
}

/** Switch the active branch and discard all branch-dependent cached data. */
export function switchActiveBranch(queryClient: QueryClient, value: string): void {
  setActiveBranch(value);
  switchListeners.forEach((listener) => listener());
  const notAuth = (query: { queryKey: readonly unknown[] }) => query.queryKey[0] !== "auth";
  queryClient.removeQueries({ type: "inactive", predicate: notAuth });
  void queryClient.resetQueries({ type: "active", predicate: notAuth });
}

/** Human label of a report's branch scope (`X-Branch-Scope` header: codes or `all`). */
export function branchScopeLabel(scope: string | null | undefined): string {
  if (!scope) return "";
  return scope === ALL_BRANCHES ? "All branches" : scope.split(",").join(", ");
}
