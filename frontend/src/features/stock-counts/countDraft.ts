import { batchBody, batchKey, batchLabel, stamp, type Stamp } from "@/features/stock-counts/countApi";
import { formatNumber } from "@/components/common/StockStatusBadge";
import { tracksBatches } from "@/lib/batches";
import { fromScaled, toScaled, unitKey, type LineUnit } from "@/lib/units";
import type { CountBatch, CountItem } from "@/types/api";

/** Quantities of an item with batches before a batch is chosen. */
export const NO_BATCH = "";

export type CountMode = "add" | "replace";

/** What is typed or scanned for one item and not saved yet. */
export interface CountDraft {
  item: CountItem;
  /** Batch key -> unit key -> quantity as typed. Items without batches use `NO_BATCH`. */
  quantities: Record<string, Record<string, string>>;
  /** The batch that scans and the fields belong to. */
  batch: string;
  newBatches: CountBatch[];
  mode: CountMode | null;
  /** When the first piece was counted. */
  start: Stamp;
}

export function openDraft(item: CountItem, mode: CountMode | null = null): CountDraft {
  return { item, quantities: {}, batch: NO_BATCH, newBatches: [], mode, start: stamp() };
}

export function draftUnits(item: CountItem): LineUnit[] {
  return [null, ...item.units];
}

export function draftBatches(draft: CountDraft): CountBatch[] {
  return [...draft.item.batches, ...draft.newBatches];
}

export function setQuantity(
  draft: CountDraft,
  batch: string,
  unit: string,
  quantity: string
): CountDraft {
  return {
    ...draft,
    quantities: {
      ...draft.quantities,
      [batch]: { ...draft.quantities[batch], [unit]: quantity },
    },
  };
}

/** Adds a scan to what is there; null when the field holds something that is not a number. */
export function addQuantity(draft: CountDraft, unit: string, quantity: string): CountDraft | null {
  const current = toScaled(draft.quantities[draft.batch]?.[unit]?.trim() || "0", 4);
  const added = toScaled(quantity, 4);
  if (current === null || added === null) return null;
  return setQuantity(draft, draft.batch, unit, fromScaled(current + added, 4));
}

/** Choosing a batch gives it what was scanned before. */
export function chooseBatch(draft: CountDraft, key: string): CountDraft {
  const waiting = draft.quantities[NO_BATCH] ?? {};
  let next: CountDraft = { ...draft, batch: key };
  for (const [unit, quantity] of Object.entries(waiting)) {
    if (quantity.trim()) next = addQuantity(next, unit, quantity) ?? next;
  }
  const quantities = { ...next.quantities };
  delete quantities[NO_BATCH];
  return { ...next, quantities };
}

interface Typed {
  batch: string;
  unit: LineUnit;
  quantity: string;
}

function typedQuantities(draft: CountDraft): Typed[] {
  const units = draftUnits(draft.item);
  return Object.entries(draft.quantities).flatMap(([batch, fields]) =>
    units
      .map((unit) => ({ batch, unit, quantity: fields[unitKey(unit)]?.trim() ?? "" }))
      .filter((t) => t.quantity !== "")
  );
}

export const isTyped = (draft: CountDraft | null): boolean =>
  draft !== null && typedQuantities(draft).length > 0;

/** Base units (10 decimals); null when something is not a number. */
function baseTotal(rows: Typed[]): bigint | null {
  let total = 0n;
  for (const { quantity, unit } of rows) {
    const q = toScaled(quantity, 4);
    const factor = unit ? toScaled(unit.unit_factor, 6) : 1_000_000n;
    if (q === null || factor === null) return null;
    total += q * factor;
  }
  return total;
}

/** "41 pcs": what the draft adds up to, or only one batch of it. */
export function draftTotal(draft: CountDraft, batch?: string): string | null {
  const rows = typedQuantities(draft).filter((t) => batch === undefined || t.batch === batch);
  if (rows.length === 0) return null;
  const total = baseTotal(rows);
  return `${total === null ? "?" : formatNumber(fromScaled(total, 10))} ${draft.item.unit_of_measure}`;
}

/** What is missing before the draft can be saved. */
export function draftProblem(draft: CountDraft): string | null {
  const rows = typedQuantities(draft);
  if (rows.length === 0) return "Enter a quantity. For none, enter 0";
  if (tracksBatches(draft.item) && rows.some((r) => r.batch === NO_BATCH)) return "Choose the batch";
  const total = baseTotal(rows);
  if (total === null) return "Enter quantities as numbers with at most 4 decimals";
  if (draft.item.whole_units_only && rows.some((r) => (baseTotal([r]) ?? 0n) % 10_000_000_000n)) {
    return `'${draft.item.sku}' is counted in whole ${draft.item.unit_of_measure}`;
  }
  return null;
}

/** `parts` of the request. */
export function draftParts(draft: CountDraft): Record<string, unknown>[] {
  const batches = new Map(draftBatches(draft).map((b) => [batchKey(b), b]));
  return typedQuantities(draft).map(({ batch, unit, quantity }) => {
    const found = batches.get(batch);
    return {
      ...(unit ? { entry: { ...unit, quantity } } : { quantity }),
      ...(found ? { batch: batchBody(found, draft.item.track_batch) } : {}),
    };
  });
}

/** 0 for every batch that has no quantity yet. */
export function noneInOtherBatches(draft: CountDraft): CountDraft {
  return draftBatches(draft).reduce((next, b) => {
    const key = batchKey(b);
    return draftTotal(next, key) === null ? setQuantity(next, key, "", "0") : next;
  }, draft);
}

/** Batches as text for messages: "A (exp. 2027-01-31): 5 pcs". */
export function draftSummary(draft: CountDraft): string {
  const batches = draftBatches(draft)
    .map((b) => ({ label: batchLabel(b), total: draftTotal(draft, batchKey(b)) }))
    .filter((b) => b.total !== null);
  return batches.length > 0
    ? batches.map((b) => `${b.label}: ${b.total}`).join(", ")
    : (draftTotal(draft) ?? "");
}
