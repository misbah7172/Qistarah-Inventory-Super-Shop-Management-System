import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { apiRequest } from "@/lib/api";
import { fromScaled, toScaled, type LineUnit } from "@/lib/units";
import type { BarcodeResolveResponse, InventoryItem, ItemWithStock } from "@/types/api";

export interface ScanMessage {
  kind: "success" | "destructive";
  text: string;
  /** Typed text that needs a choice, not a refused code: the next scan clears it. */
  hint?: boolean;
}

export interface RefusedScan {
  code: string;
  text: string;
}

export function resolveScan(code: string): Promise<BarcodeResolveResponse> {
  return apiRequest<BarcodeResolveResponse>("/barcodes/resolve", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

interface ScanOptions<T> {
  /** Looks a code up; `resolveScan` when left out. */
  resolve?: (code: string) => Promise<T>;
  /** Called once per scan, in scan order, with the state of the latest render. */
  onScan: (result: T, code: string) => ScanMessage | void;
  /** The document is being saved: a scan now would go to lines that were already sent. */
  isSaving?: () => boolean;
}

export interface Scan {
  value: string;
  setValue: (value: string) => void;
  /** Looks a code up after the ones before it, and clears the box at once. */
  submit: (code: string) => void;
  busy: boolean;
  message: ScanMessage | null;
  /** Codes that were not added. They stay until dismissed or scanned again with success, so a
   * later good scan cannot hide them. */
  refused: RefusedScan[];
  dismiss: (code: string) => void;
  /** For lines added on the same screen without a scan. */
  notify: (message: ScanMessage | null) => void;
  /** Empties the box and drops the scans that are still waiting. */
  reset: () => void;
}

/**
 * A scan box. A scanner is faster than the server, so scans wait in a queue: none is lost, and
 * each one sees the lines left by the one before it.
 */
export function useScan<T = BarcodeResolveResponse>({
  resolve,
  onScan,
  isSaving,
}: ScanOptions<T>): Scan {
  const [value, setValue] = useState("");
  const [waiting, setWaiting] = useState(0);
  const [message, setMessage] = useState<ScanMessage | null>(null);
  const [refused, setRefused] = useState<RefusedScan[]>([]);
  const tail = useRef<Promise<void>>(Promise.resolve());
  // Goes up when waiting scans must be dropped (dialog closed, page left).
  const round = useRef(0);
  const latest = useRef({ resolve, onScan, isSaving });
  useLayoutEffect(() => {
    latest.current = { resolve, onScan, isSaving };
  });
  useEffect(
    () => () => {
      round.current += 1;
    },
    []
  );

  const submit = useCallback((raw: string) => {
    const code = raw.trim();
    if (!code) return;
    const started = round.current;
    setValue("");
    setMessage(null);
    setWaiting((n) => n + 1);
    const run = async () => {
      if (started !== round.current) return;
      let next: ScanMessage | void;
      try {
        const lookup = latest.current.resolve ?? (resolveScan as (c: string) => Promise<unknown>);
        const result = (await lookup(code)) as T;
        if (started !== round.current) return;
        next = latest.current.isSaving?.()
          ? { kind: "destructive", text: `${code}: not added, the page was being saved. Scan it again.` }
          : latest.current.onScan(result, code);
      } catch (err) {
        if (started !== round.current) return;
        const reason = err instanceof Error ? err.message : "Scan failed";
        next = { kind: "destructive", text: `${code}: ${reason}. Scan it again.` };
      }
      const shown = next ?? null;
      const isRefused = shown?.kind === "destructive" && !shown.hint;
      setRefused((prev) => {
        const others = prev.filter((r) => r.code !== code);
        return isRefused ? [...others, { code, text: shown.text }] : others;
      });
      setMessage(isRefused ? null : shown);
      setWaiting((n) => Math.max(0, n - 1));
      // Let React show the new lines before the next scan reads them.
      await new Promise((done) => setTimeout(done, 0));
    };
    tail.current = tail.current.then(run);
  }, []);

  const dismiss = useCallback(
    (code: string) => setRefused((prev) => prev.filter((r) => r.code !== code)),
    []
  );

  const reset = useCallback(() => {
    round.current += 1;
    setRefused([]);
    setValue("");
    setWaiting(0);
    setMessage(null);
  }, []);

  return {
    value,
    setValue,
    submit,
    busy: waiting > 0,
    message,
    refused,
    dismiss,
    notify: setMessage,
    reset,
  };
}

/** Item lists of forms are one page; a scan can find an item that is not on it. `remember` adds
 * the item of a scan, so its line can be shown. */
export function useWithScannedItems(listed: ItemWithStock[]): {
  items: ItemWithStock[];
  remember: (item: ItemWithStock) => void;
} {
  const [scanned, setScanned] = useState<ItemWithStock[]>([]);
  const items = useMemo(
    () => [...listed, ...scanned.filter((s) => !listed.some((i) => i.id === s.id))],
    [listed, scanned]
  );
  const remember = useCallback(
    (item: ItemWithStock) => setScanned((prev) => [...prev.filter((i) => i.id !== item.id), item]),
    []
  );
  return { items, remember };
}

/** Why a scan is not an item that can be used here, or null when it is one. */
export function scanProblem(res: BarcodeResolveResponse, code: string): string | null {
  if (res.status === "invalid") return res.message ?? `${code} cannot be used`;
  if (res.status === "unknown") return `${res.message ?? "Barcode not found"}: ${code}`;
  if (!res.item) return `${code} is not an item`;
  return null;
}

/** Like `scanProblem`, for lines that cannot use a switched-off pack or an archived item. */
export function lineScanProblem(res: BarcodeResolveResponse, code: string): string | null {
  const problem = scanProblem(res, code);
  if (problem || !res.item) return problem;
  if (res.item.is_archived) return `${res.item.sku} is archived`;
  if (res.unit && !res.unit.is_active) {
    return res.message ?? `Unit '${res.unit.unit_code}' of '${res.item.sku}' is switched off`;
  }
  return null;
}

export interface ScannedQuantity {
  /** In `unit`. */
  quantity: string;
  unit: LineUnit;
}

/** What one scan adds: 1 carton, 1 piece, or the weight on a scale label. */
export function scannedQuantity(res: BarcodeResolveResponse): ScannedQuantity {
  const { unit, item } = res;
  const isBase = !unit || (unit.unit_code === item?.unit_of_measure && Number(unit.unit_factor) === 1);
  return {
    quantity: fromScaled(toScaled(res.quantity ?? "1", 4) ?? 10_000n, 4),
    unit: isBase ? null : { unit_code: unit.unit_code, unit_factor: unit.unit_factor },
  };
}

const factorOf = (unit: LineUnit) => (unit ? toScaled(unit.unit_factor, 6) : 1_000_000n);

/** Exact base quantity with 10 decimals; null for something that is not a number. */
function base10(line: ScannedQuantity): bigint | null {
  const quantity = toScaled(line.quantity || "0", 4);
  const factor = factorOf(line.unit);
  return quantity === null || factor === null ? null : quantity * factor;
}

/** Base quantity as text, or null when it needs more than 4 decimals. */
export function exactBase(line: ScannedQuantity): string | null {
  const base = base10(line);
  return base === null || base % 1_000_000n !== 0n ? null : fromScaled(base / 1_000_000n, 4);
}

/** Whether a line asks for more than `limit` base units. */
export function exceeds(line: ScannedQuantity, limit: string | number): boolean {
  const base = base10(line);
  const most = toScaled(String(limit), 4);
  return base === null || most === null || base > most * 1_000_000n;
}

/**
 * Adds a scan to a line that holds one item. The line keeps its unit when the sum fits it
 * exactly: a carton scan adds 12 to a line in pieces, or 1 to a line in cartons. Otherwise the
 * line goes to base units, but never when it has a price or cost (`priced`), which is per unit.
 * Null: cannot be added exactly.
 */
export function addScan(
  line: ScannedQuantity,
  scan: ScannedQuantity,
  priced = false
): ScannedQuantity | null {
  const current = base10(line);
  const added = base10(scan);
  if (current === null || added === null) return null;
  const total = current + added;
  const factor = factorOf(line.unit);
  if (factor && total % factor === 0n) {
    return { quantity: fromScaled(total / factor, 4), unit: line.unit };
  }
  if (priced || total % 1_000_000n !== 0n) return null;
  return { quantity: fromScaled(total / 1_000_000n, 4), unit: null };
}

/** "+1 carton (12 pcs)", "+1.25 kg": what a scan added, for messages. */
export function scanText(scan: ScannedQuantity, item: Pick<InventoryItem, "unit_of_measure">) {
  const base = item.unit_of_measure;
  return scan.unit
    ? `+${scan.quantity} ${scan.unit.unit_code} (${exactBase(scan) ?? "?"} ${base})`
    : `+${scan.quantity} ${base}`;
}

/** quantity x price with 8 decimals, rounded to 4 like the server does per line. Exact, unlike a
 * float product. */
export function lineAmount(quantity: string, price: string | null): bigint {
  const q = toScaled(quantity || "0", 4) ?? 0n;
  const p = toScaled(price || "0", 4) ?? 0n;
  return ((q * p + 5_000n) / 10_000n) * 10_000n;
}

/** Sum of `lineAmount`s (8 decimals) rounded to the cent: "125.00". */
export function toCents(amount: bigint): string {
  const cents = (amount + 500_000n) / 1_000_000n;
  const digits = cents.toString().padStart(3, "0");
  return `${digits.slice(0, -2)}.${digits.slice(-2)}`;
}

// ------------------------------------------------------------------ codes

/** Last digit of EAN-8/13, UPC-A and ITF-14 codes. */
export function checkDigitOk(digits: string): boolean {
  let sum = 0;
  for (let i = 0; i < digits.length - 1; i += 1) {
    sum += Number(digits[digits.length - 2 - i]) * (i % 2 === 0 ? 3 : 1);
  }
  return (10 - (sum % 10)) % 10 === Number(digits[digits.length - 1]);
}

const GTIN_FORMATS: Record<number, string> = { 8: "EAN8", 12: "UPCA", 13: "EAN13", 14: "ITF14" };

/** Bar type that fits a code, and whether it looks like a product number with a typing error. */
export function detectSymbology(code: string): { symbology: string; badCheckDigit: boolean } {
  const format = /^\d+$/.test(code) ? GTIN_FORMATS[code.length] : undefined;
  if (!format) return { symbology: "CODE128", badCheckDigit: false };
  const ok = checkDigitOk(code);
  return { symbology: ok ? format : "CODE128", badCheckDigit: !ok };
}

export const SYMBOLOGY_LABELS: Record<string, string> = {
  CODE128: "Code 128",
  EAN13: "EAN-13",
  EAN8: "EAN-8",
  UPCA: "UPC-A",
  ITF14: "ITF-14",
  QR: "QR",
  OTHER: "Other",
};
