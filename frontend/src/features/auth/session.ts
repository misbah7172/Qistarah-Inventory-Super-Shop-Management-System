import type { QueryClient } from "@tanstack/react-query";

import { useSyncExternalStore } from "react";

import {
  ApiError,
  apiRequest,
  bumpSessionEpoch,
  CODE_PASSWORD_CHANGE_REQUIRED,
  getSessionEpoch,
  setAuthFailureHandler,
} from "@/lib/api";
import { reconcileActiveBranch, setActiveBranch } from "@/lib/branch";
import type { AuthMeResponse } from "@/types/api";

export const AUTH_QUERY_KEY = ["auth", "me"] as const;

/** Why the user was signed out, shown on the login page. */
export type SignOutReason = "idle" | "replaced" | "ended";

export const SIGN_OUT_MESSAGES: Record<SignOutReason, string> = {
  idle: "You were signed out because there was no activity. Please sign in again.",
  replaced: "You were signed out because your account signed in on another device.",
  ended: "Your session has ended. Please sign in again.",
};

const REASON_KEY = "qistarah.signOutReason";
/** Tells the browser's other tabs (they share the cookies) that somebody signed in or out. */
const SESSION_EVENT_KEY = "qistarah.session";
/** Set from the moment the user signs out until the server confirms it; survives a reload. */
const SIGN_OUT_PENDING_KEY = "qistarah.signOutPending";
const SIGN_OUT_TIMEOUT_MS = 10_000;

type SessionEvent =
  | { type: "ended"; reason: SignOutReason | null }
  | { type: "started"; userId: string };

function toReason(value: unknown): SignOutReason | null {
  return value === "idle" || value === "replaced" || value === "ended" ? value : null;
}

export function reasonFromCode(code: string | null | undefined): SignOutReason {
  if (code === "session_idle") return "idle";
  if (code === "session_replaced") return "replaced";
  return "ended";
}

export function getSignOutReason(): SignOutReason | null {
  try {
    return toReason(window.sessionStorage.getItem(REASON_KEY));
  } catch {
    return null;
  }
}

export function setSignOutReason(reason: SignOutReason | null): void {
  try {
    if (reason) window.sessionStorage.setItem(REASON_KEY, reason);
    else window.sessionStorage.removeItem(REASON_KEY);
  } catch {
    // Storage unavailable: the login page just shows no reason.
  }
}

// ------------------------------------------------------------------ session state of this tab

function signedInUserId(queryClient: QueryClient): string | null {
  return queryClient.getQueryData<AuthMeResponse | null>(AUTH_QUERY_KEY)?.user.id ?? null;
}

/** Drop everything loaded for the previous user, including their branch choice. */
function clearUserData(queryClient: QueryClient): void {
  setActiveBranch(null);
  queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== "auth" });
  queryClient.getMutationCache().clear();
}

/** Sign this tab out; ProtectedRoute then shows the login page. */
function clearSignedInState(queryClient: QueryClient, reason: SignOutReason | null): void {
  bumpSessionEpoch();
  setSignOutReason(reason);
  clearUserData(queryClient);
  queryClient.setQueryData(AUTH_QUERY_KEY, null);
}

/** The cookies now belong to somebody else: a reload also drops half-filled forms. */
function reloadForOtherUser(queryClient: QueryClient): void {
  clearSignedInState(queryClient, null);
  window.location.reload();
}

function broadcast(event: SessionEvent): void {
  try {
    // `at` makes every value different, so the other tabs always get the event.
    window.localStorage.setItem(SESSION_EVENT_KEY, JSON.stringify({ ...event, at: Date.now() }));
  } catch {
    // Other tabs find out on their next /auth/me.
  }
}

/** Sign out in this tab and in the browser's other tabs (the server session is over). */
export function endSession(queryClient: QueryClient, reason: SignOutReason | null): void {
  clearSignedInState(queryClient, reason);
  broadcast({ type: "ended", reason });
}

/** Store a fresh sign-in (login or password change). The same user keeps their loaded data. */
export function startSession(queryClient: QueryClient, me: AuthMeResponse): void {
  bumpSessionEpoch();
  setSignOutReason(null);
  setSignOutPending(false);
  if (signedInUserId(queryClient) !== me.user.id) clearUserData(queryClient);
  queryClient.setQueryData(AUTH_QUERY_KEY, me);
  broadcast({ type: "started", userId: me.user.id });
}

/** Query function of `AUTH_QUERY_KEY`: who is signed in according to the cookies. */
export async function fetchSession(queryClient: QueryClient): Promise<AuthMeResponse | null> {
  // The user asked to sign out: never bring that session back, even if it still exists.
  if (isSignOutPending()) return null;
  const epoch = getSessionEpoch();
  const me = await apiRequest<AuthMeResponse>("/auth/me");
  // Signed out (or in again) meanwhile: keep the newer state, not this late answer.
  if (epoch !== getSessionEpoch()) {
    return queryClient.getQueryData<AuthMeResponse | null>(AUTH_QUERY_KEY) ?? null;
  }
  const previous = signedInUserId(queryClient);
  if (previous !== null && previous !== me.user.id) {
    reloadForOtherUser(queryClient);
    return null;
  }
  reconcileActiveBranch(me);
  return me;
}

// ------------------------------------------------------------------ signing out on the server

/** `sending`: waiting for the server; `failed`: it may still consider the user signed in. */
export type SignOutStatus = "none" | "sending" | "failed";

let sending = false;
let pendingInMemory = false;
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

function isSignOutPending(): boolean {
  try {
    return window.localStorage.getItem(SIGN_OUT_PENDING_KEY) !== null;
  } catch {
    return pendingInMemory;
  }
}

function setSignOutPending(pending: boolean): void {
  pendingInMemory = pending;
  try {
    if (pending) window.localStorage.setItem(SIGN_OUT_PENDING_KEY, "1");
    else window.localStorage.removeItem(SIGN_OUT_PENDING_KEY);
  } catch {
    // Storage unavailable: remembered until the page is reloaded.
  }
  notify();
}

export function useSignOutStatus(): SignOutStatus {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => (sending ? "sending" : isSignOutPending() ? "failed" : "none")
  );
}

/** Ask the server to end the session; also the "Try again" action after a failure. */
export async function sendSignOut(): Promise<void> {
  if (sending) return;
  sending = true;
  setSignOutPending(true);
  try {
    await apiRequest<void>("/auth/logout", {
      method: "POST",
      keepalive: true,
      signal: AbortSignal.timeout(SIGN_OUT_TIMEOUT_MS),
    });
    setSignOutPending(false);
  } catch (error) {
    // 401: the session was already over. Anything else leaves the sign-out pending.
    if (error instanceof ApiError && error.status === 401) setSignOutPending(false);
  } finally {
    sending = false;
    notify();
  }
}

/** Sign out: the screen is cleared at once, whether or not the server can be reached. */
export function signOut(queryClient: QueryClient, reason: SignOutReason | null): void {
  void sendSignOut();
  endSession(queryClient, reason);
}

// ------------------------------------------------------------------ events

/** React to 401 / password_change_required from any API call and to the other tabs. */
export function installSessionHandlers(queryClient: QueryClient): () => void {
  setAuthFailureHandler((error: ApiError) => {
    // Not signed in (first load, or already handled): ProtectedRoute shows the login page.
    if (signedInUserId(queryClient) === null) return;
    if (error.code === CODE_PASSWORD_CHANGE_REQUIRED) {
      queryClient.setQueryData<AuthMeResponse | null>(AUTH_QUERY_KEY, (me) =>
        me ? { ...me, must_change_password: true } : me
      );
      return;
    }
    endSession(queryClient, reasonFromCode(error.code));
  });

  const onStorage = (event: StorageEvent) => {
    if (event.key === SIGN_OUT_PENDING_KEY) notify();
    if (event.key !== SESSION_EVENT_KEY || !event.newValue) return;
    let message: { type?: unknown; reason?: unknown; userId?: unknown };
    try {
      message = JSON.parse(event.newValue) as typeof message;
    } catch {
      return;
    }
    const current = signedInUserId(queryClient);
    if (message.type === "ended") {
      if (current !== null) clearSignedInState(queryClient, toReason(message.reason));
    } else if (message.type === "started") {
      if (current !== null && current !== message.userId) {
        reloadForOtherUser(queryClient);
      } else {
        // Same user (keeps open forms), or this tab shows the login page: just look again.
        void queryClient.refetchQueries({ queryKey: AUTH_QUERY_KEY });
      }
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    setAuthFailureHandler(null);
    window.removeEventListener("storage", onStorage);
  };
}
