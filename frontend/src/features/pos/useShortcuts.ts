import { useEffect, useLayoutEffect, useRef } from "react";

/** Keys like "F4" or "Ctrl+Enter" for a whole page. They rest while a dialog is open. */
export function useShortcuts(keys: Record<string, (() => void) | undefined>): void {
  const latest = useRef(keys);
  useLayoutEffect(() => {
    latest.current = keys;
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey || e.metaKey || e.shiftKey) return;
      const action = latest.current[(e.ctrlKey ? "Ctrl+" : "") + e.key];
      if (!action || document.querySelector('[role="dialog"]')) return;
      e.preventDefault(); // F3 and F6 also mean something to the browser.
      if (!e.repeat) action();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
