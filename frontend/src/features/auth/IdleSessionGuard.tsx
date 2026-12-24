import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { AUTH_QUERY_KEY, signOut } from "@/features/auth/session";

const LAST_ACTIVITY_KEY = "qistarah.lastActivity";
const LAST_KEEP_ALIVE_KEY = "qistarah.lastKeepAlive";

const WARNING_MS = 60_000;
/** The server records activity once a minute, so sign out here that much earlier: the browser
 *  always acts before the server and the user sees the warning. */
const SERVER_MARGIN_MS = 60_000;
/** Must stay well below the shortest allowed timeout (5 minutes). */
const KEEP_ALIVE_MS = 120_000;
const ACTIVITY_WRITE_MS = 1_000;

/** Times shared by all tabs of this browser; falls back to this tab's memory. */
const memory = new Map<string, number>();

function readTime(key: string): number {
  const own = memory.get(key) ?? 0;
  try {
    const shared = Number(window.localStorage.getItem(key));
    if (Number.isFinite(shared)) return Math.max(shared, own);
  } catch {
    // Storage unavailable.
  }
  return own;
}

function writeTime(key: string, value: number): void {
  memory.set(key, value);
  try {
    window.localStorage.setItem(key, String(value));
  } catch {
    // Storage unavailable: this tab only.
  }
}

/** A time in the future means the computer's clock was set back: start counting from now. */
function readPastTime(key: string, now: number): number {
  const value = readTime(key);
  if (value <= now) return value;
  writeTime(key, now);
  return now;
}

/**
 * Signs the user out after `idleTimeoutMinutes` without pointer or keyboard activity in any tab,
 * with a one-minute warning. Only real activity counts: background requests do not. While the
 * user is active (e.g. typing in a long form) it keeps the server session alive.
 */
export function IdleSessionGuard({ idleTimeoutMinutes }: { idleTimeoutMinutes: number }) {
  const queryClient = useQueryClient();
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const warningShown = useRef(false);
  const signedOut = useRef(false);
  const limitMs = idleTimeoutMinutes * 60_000 - SERVER_MARGIN_MS;

  const keepAlive = useCallback(() => {
    writeTime(LAST_KEEP_ALIVE_KEY, Date.now());
    // GET /auth/me; a 401 here ends the session through the shared handler.
    void queryClient.refetchQueries({ queryKey: AUTH_QUERY_KEY });
  }, [queryClient]);

  /** Returns false once the time is up (and signs out). */
  const check = useCallback((): boolean => {
    if (signedOut.current) return false;
    const now = Date.now();
    const lastActivity = readPastTime(LAST_ACTIVITY_KEY, now);
    const left = limitMs - (now - lastActivity);
    if (left <= 0) {
      signedOut.current = true;
      signOut(queryClient, "idle");
      return false;
    }
    warningShown.current = left <= WARNING_MS;
    setSecondsLeft(warningShown.current ? Math.ceil(left / 1000) : null);
    const lastKeepAlive = readPastTime(LAST_KEEP_ALIVE_KEY, now);
    if (lastActivity > lastKeepAlive && now - lastKeepAlive >= KEEP_ALIVE_MS) keepAlive();
    return true;
  }, [keepAlive, limitMs, queryClient]);

  useEffect(() => {
    // Opening or reloading a page is activity.
    writeTime(LAST_ACTIVITY_KEY, Date.now());
  }, []);

  useEffect(() => {
    let lastWrite = 0;
    let pointer: { x: number; y: number } | null = null;

    const onActivity = (event: Event) => {
      if (!event.isTrusted) return;
      if (event instanceof PointerEvent && event.type === "pointermove") {
        // Browsers also send moves when the page changes under a pointer that is not moving.
        const moved =
          pointer !== null && (pointer.x !== event.screenX || pointer.y !== event.screenY);
        pointer = { x: event.screenX, y: event.screenY };
        if (!moved) return;
      }
      const now = Date.now();
      if (now - lastWrite < ACTIVITY_WRITE_MS) return;
      lastWrite = now;
      // After sleep the timer may not have run yet: too late means signed out, not extended.
      // While the warning is open only "Stay signed in" counts.
      if (!check() || warningShown.current) return;
      writeTime(LAST_ACTIVITY_KEY, now);
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") check();
    };

    const events = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"] as const;
    const options = { capture: true, passive: true };
    for (const name of events) window.addEventListener(name, onActivity, options);
    document.addEventListener("visibilitychange", onVisible);
    const timer = window.setInterval(check, 1_000);
    return () => {
      for (const name of events) window.removeEventListener(name, onActivity, options);
      document.removeEventListener("visibilitychange", onVisible);
      window.clearInterval(timer);
    };
  }, [check]);

  const staySignedIn = () => {
    if (!check()) return;
    writeTime(LAST_ACTIVITY_KEY, Date.now());
    warningShown.current = false;
    setSecondsLeft(null);
    keepAlive();
  };

  return (
    <Dialog open={secondsLeft !== null} onOpenChange={(open) => !open && staySignedIn()}>
      <DialogContent className="no-print max-w-sm">
        <DialogHeader>
          <DialogTitle>Are you still there?</DialogTitle>
          <DialogDescription>
            You will be signed out in {secondsLeft ?? 0} seconds because there was no activity.
            Anything you have not saved will be lost.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button autoFocus onClick={staySignedIn}>
            Stay signed in
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
