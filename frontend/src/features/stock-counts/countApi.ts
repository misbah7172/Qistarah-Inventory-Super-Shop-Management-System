import { apiRequest } from "@/lib/api";
import { BRANCH_HEADER } from "@/lib/branch";
import type { CountBatch, StockCount, StockCountStatus } from "@/types/api";

export const COUNT_PERMISSION = "stock:count";
export const APPROVE_COUNT_PERMISSION = "stock:count_approve";

export const STATUS_LABELS: Record<StockCountStatus, string> = {
  counting: "Counting",
  submitted: "Waiting for approval",
  posted: "Approved",
  cancelled: "Cancelled",
};

export const STATUS_VARIANTS = {
  counting: "default",
  submitted: "warning",
  posted: "success",
  cancelled: "secondary",
} as const;

/** The shop's tablets may use plain http, where `crypto.randomUUID` does not exist. */
export function newKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`;
}

/** The request did not reach the server, or its answer got lost. */
export class NoConnectionError extends Error {
  constructor() {
    super("No connection");
    this.name = "NoConnectionError";
  }
}

/** `fetch` reports a lost connection as a TypeError with a technical text. */
export async function connected<T>(request: Promise<T>): Promise<T> {
  try {
    return await request;
  } catch (err) {
    throw err instanceof TypeError ? new NoConnectionError() : err;
  }
}

type CountRef = Pick<StockCount, "id" | "branch_id">;

/** Calls belong to the branch of the count, also when another branch is chosen meanwhile. */
export function branchHeaders(count: CountRef): Record<string, string> {
  return { [BRANCH_HEADER]: count.branch_id };
}

export function countGet<T>(count: CountRef, path: string): Promise<T> {
  return connected(
    apiRequest<T>(`/stock-counts/${count.id}${path}`, { headers: branchHeaders(count) })
  );
}

export function countPost<T>(
  count: CountRef,
  path: string,
  body?: unknown,
  key?: string
): Promise<T> {
  return connected(
    apiRequest<T>(`/stock-counts/${count.id}${path}`, {
      method: "POST",
      headers: { ...branchHeaders(count), ...(key ? { "Idempotency-Key": key } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  );
}

/**
 * A moment for measuring how long counting took. Some tablets stop one of the two clocks while
 * they sleep, so the longer time counts: too long only means "count again", too short would hide
 * a sale.
 */
export interface Stamp {
  steady: number;
  wall: number;
}

export function stamp(): Stamp {
  return { steady: performance.now(), wall: Date.now() };
}

export function secondsSince(start: Stamp): number {
  const ms = Math.max(performance.now() - start.steady, Date.now() - start.wall, 0);
  return Math.min(Math.ceil(ms) / 1000, 86_400);
}

/** Date and time in the shop (Asia/Dhaka), whatever the clock zone of the device is. */
export function shopTime(value: string | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleString(undefined, {
    timeZone: "Asia/Dhaka",
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function batchKey(b: Pick<CountBatch, "batch_id" | "batch_no" | "expiry_date" | "mfg_date">) {
  return b.batch_id ?? `new|${b.batch_no}|${b.expiry_date ?? ""}|${b.mfg_date ?? ""}`;
}

/** Batch of a request: the known one, or the typed fields of a new one. */
export function batchBody(b: CountBatch, trackBatch: boolean): Record<string, string> {
  if (b.batch_id) return { batch_id: b.batch_id };
  return {
    ...(trackBatch ? { batch_no: b.batch_no } : {}),
    ...(b.expiry_date ? { expiry_date: b.expiry_date } : {}),
    ...(b.mfg_date ? { mfg_date: b.mfg_date } : {}),
  };
}

export function batchLabel(b: Pick<CountBatch, "batch_no" | "expiry_date">): string {
  const number = b.batch_no || "New batch";
  return b.expiry_date ? `${number} (exp. ${b.expiry_date})` : number;
}

export const errorText = (err: unknown): string =>
  err instanceof Error ? err.message : "Something went wrong";
