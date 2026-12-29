import { formatNumber } from "@/components/common/StockStatusBadge";
import { useAuth } from "@/features/auth/useAuth";
import { baseQuantity, fromScaled, quantityInUnit, toScaled, type LineUnit } from "@/lib/units";
import type { BatchQuantity, BatchStatus } from "@/types/api";

/** Move goods between batches, and receive batches without a purchase order. */
export const BATCHES_PERMISSION = "stock:batches";
/** Correct a number or date, move goods to a later date, switch tracking (Owner, Super Admin). */
export const CORRECT_BATCHES_PERMISSION = "stock:batch_correct";
export const ALL_BRANCHES_PERMISSION = "branches:all";

export interface BatchFlags {
  track_batch: boolean;
  track_expiry: boolean;
}

export function tracksBatches(item: BatchFlags | null | undefined): boolean {
  return Boolean(item && (item.track_batch || item.track_expiry));
}

/** May this user receive the item without a purchase order? The server checks the same. */
export function useCanReceive(): (item: BatchFlags | null | undefined) => boolean {
  const { hasPermission } = useAuth();
  return (item) =>
    hasPermission("stock:receive") && (!tracksBatches(item) || hasPermission(BATCHES_PERMISSION));
}

/** Batch typed for goods that come in. An empty quantity on the only row is the whole line. */
export interface TypedBatch {
  batch_no: string;
  expiry_date: string;
  mfg_date: string;
  quantity: string;
}

export function newTypedBatch(): TypedBatch {
  return { batch_no: "", expiry_date: "", mfg_date: "", quantity: "" };
}

/** Quantity per batch id in the unit of the line; null = the system chooses. */
export type ChosenBatches = Record<string, string> | null;

function sum(quantities: string[]): string | null {
  let total = 0n;
  for (const quantity of quantities) {
    const scaled = toScaled(quantity || "0", 4);
    if (scaled === null) return null;
    total += scaled;
  }
  return fromScaled(total, 4);
}

const same = (a: string | null, b: string) =>
  a !== null && toScaled(a, 4) !== null && toScaled(a, 4) === toScaled(b || "0", 4);

function typedQuantities(rows: TypedBatch[], lineQuantity: string): string[] {
  return rows.length === 1 && !rows[0].quantity.trim()
    ? [lineQuantity]
    : rows.map((r) => r.quantity.trim());
}

/** "3 of 5 carton entered". */
export function typedProgress(rows: TypedBatch[], lineQuantity: string, unit: string): string {
  const total = sum(typedQuantities(rows, lineQuantity));
  return `${total === null ? "?" : formatNumber(total)} of ${formatNumber(lineQuantity || 0)} ${unit} entered`;
}

/** What is missing before the line can be saved; null when it is complete. */
export function typedProblem(
  rows: TypedBatch[],
  flags: BatchFlags,
  lineQuantity: string
): string | null {
  if (!tracksBatches(flags) || !(Number(lineQuantity) > 0)) return null;
  if (rows.length === 0) return "Enter the batch";
  if (flags.track_batch && rows.some((r) => !r.batch_no.trim())) return "Enter the batch number";
  if (flags.track_expiry && rows.some((r) => !r.expiry_date)) return "Enter the expiry date";
  if (!same(sum(typedQuantities(rows, lineQuantity)), lineQuantity)) {
    return "The batch quantities do not add up to the line";
  }
  return null;
}

/** `batches` of a request line for goods that come in; undefined for items without tracking. */
export function typedBody(
  rows: TypedBatch[],
  flags: BatchFlags,
  lineQuantity: string
): Record<string, string>[] | undefined {
  if (!tracksBatches(flags)) return undefined;
  const quantities = typedQuantities(rows, lineQuantity);
  return rows.map((r, i) => ({
    ...(flags.track_batch ? { batch_no: r.batch_no.trim() } : {}),
    ...(r.expiry_date ? { expiry_date: r.expiry_date } : {}),
    ...(r.mfg_date ? { mfg_date: r.mfg_date } : {}),
    quantity: quantities[i],
  }));
}

export function chosenTotal(chosen: ChosenBatches): string | null {
  return sum(Object.values(chosen ?? {}));
}

export function chosenProblem(chosen: ChosenBatches, lineQuantity: string): string | null {
  if (chosen === null || same(chosenTotal(chosen), lineQuantity)) return null;
  return "The chosen batches do not add up to the line";
}

/** `batches` of a request line when the user chose them; undefined = the system chooses. */
export function chosenBody(chosen: ChosenBatches): Record<string, string>[] | undefined {
  if (chosen === null) return undefined;
  const rows = Object.entries(chosen).filter(([, quantity]) => Number(quantity) > 0);
  return rows.map(([batch_id, quantity]) => ({ batch_id, quantity }));
}

/** Batches of a saved line as a choice in the unit of the line. */
export function savedChoice(batches: BatchQuantity[], unit: LineUnit): ChosenBatches {
  if (batches.length === 0) return null;
  return Object.fromEntries(
    batches.map((b) => [b.batch_id ?? "", quantityInUnit(b.quantity, unit) ?? ""])
  );
}

/** Fill the line from the first batches; what does not fit stays missing. */
export function fillInOrder(
  batches: BatchQuantity[],
  lineQuantity: string,
  unit: LineUnit
): Record<string, string> {
  let left = baseQuantity(lineQuantity, unit);
  const out: Record<string, string> = {};
  for (const batch of batches) {
    if (left <= 0 || !batch.batch_id) break;
    const part = quantityInUnit(Math.min(left, Number(batch.quantity)), unit);
    if (part === null) break;
    out[batch.batch_id] = part;
    left = Math.round((left - Number(batch.quantity)) * 10_000) / 10_000;
  }
  return out;
}

/** The local date of the shop (Asia/Dhaka) as YYYY-MM-DD, moved by `days`. */
export function shopDate(days = 0): string {
  return new Date(Date.now() + 6 * 3_600_000 + days * 86_400_000).toISOString().slice(0, 10);
}

export function daysLeft(expiryDate: string): number {
  return Math.round((Date.parse(expiryDate) - Date.parse(shopDate())) / 86_400_000);
}

/** "expired 3 days ago", "last day is today", "12 days left". */
export function daysLeftText(days: number): string {
  if (days < 0) return `expired ${-days} day${days === -1 ? "" : "s"} ago`;
  if (days === 0) return "last day is today";
  return `${days} day${days === 1 ? "" : "s"} left`;
}

export const BATCH_STATUS_LABELS: Record<BatchStatus, string> = {
  expired: "Expired",
  soon: "Expires soon",
  ok: "OK",
  no_date: "No date",
};
