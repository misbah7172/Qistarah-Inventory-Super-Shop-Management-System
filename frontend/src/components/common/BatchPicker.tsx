import { useQuery } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";

import { formatNumber } from "@/components/common/StockStatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/features/auth/useAuth";
import { apiRequest } from "@/lib/api";
import {
  BATCH_STATUS_LABELS,
  chosenProblem,
  chosenTotal,
  daysLeft,
  daysLeftText,
  fillInOrder,
  newTypedBatch,
  typedProgress,
  type BatchFlags,
  type ChosenBatches,
  type TypedBatch,
} from "@/lib/batches";
import { quantityInUnit, type LineUnit } from "@/lib/units";
import type { BatchQuantity, BatchStatus, BatchStock, PaginatedResponse } from "@/types/api";

/** Stock of an item per batch at one location. The key starts with "items": stock changes refresh it. */
export function useItemBatches(itemId: string, locationId: string, enabled = true) {
  const canRead = useAuth().hasPermission("inventory:read");
  return useQuery({
    queryKey: ["items", "batches", itemId, locationId],
    queryFn: () =>
      apiRequest<PaginatedResponse<BatchStock>>(
        `/inventory/batches?item_id=${itemId}&location_id=${locationId}&page_size=200`
      ),
    enabled: enabled && canRead && Boolean(itemId && locationId),
    staleTime: 15_000,
  });
}

export function BatchStatusBadge({ status }: { status: BatchStatus }) {
  const variant =
    status === "expired" ? "destructive" : status === "soon" ? "warning" : "secondary";
  return <Badge variant={variant}>{BATCH_STATUS_LABELS[status]}</Badge>;
}

/** Batches of a saved line: "LOT-7A (exp. 2027-03-31): 3". */
export function BatchSummary({
  batches,
  label = "Batches",
  unit,
}: {
  batches: BatchQuantity[] | undefined;
  label?: string;
  unit?: string;
}) {
  if (!batches?.length) return null;
  return (
    <div className="text-[11px] text-muted-foreground">
      {label}:{" "}
      {batches
        .map(
          (b) =>
            `${b.batch_no}${b.expiry_date ? ` (exp. ${b.expiry_date})` : ""}: ${formatNumber(b.quantity)}`
        )
        .join(", ")}
      {unit ? ` ${unit}` : ""}
    </div>
  );
}

interface BatchEntryProps {
  rows: TypedBatch[];
  flags: BatchFlags;
  /** Quantity of the line in `unit`. */
  quantity: string;
  unit: string;
  onChange: (rows: TypedBatch[]) => void;
}

/** Batch numbers and dates of goods that come in. */
export function BatchEntry({ rows, flags, quantity, unit, onChange }: BatchEntryProps) {
  const shown = rows.length > 0 ? rows : [newTypedBatch()];
  const update = (index: number, patch: Partial<TypedBatch>) =>
    onChange(shown.map((r, i) => (i === index ? { ...r, ...patch } : r)));
  return (
    <div className="space-y-1.5">
      {shown.map((row, index) => {
        const days = row.expiry_date ? daysLeft(row.expiry_date) : null;
        return (
          <div key={index} className="flex flex-wrap items-end gap-2">
            {flags.track_batch && (
              <label className="space-y-0.5 text-[11px] text-muted-foreground">
                Batch no. *
                <Input
                  className="h-8 w-36 font-mono text-xs"
                  maxLength={64}
                  value={row.batch_no}
                  onChange={(e) => update(index, { batch_no: e.target.value })}
                />
              </label>
            )}
            <label className="space-y-0.5 text-[11px] text-muted-foreground">
              Expiry date{flags.track_expiry ? " *" : ""}
              <Input
                type="date"
                min="2000-01-01"
                max="2099-12-31"
                className="h-8 w-36 text-xs"
                value={row.expiry_date}
                onChange={(e) => update(index, { expiry_date: e.target.value })}
              />
            </label>
            <label className="space-y-0.5 text-[11px] text-muted-foreground">
              Made on
              <Input
                type="date"
                min="2000-01-01"
                max="2099-12-31"
                className="h-8 w-36 text-xs"
                value={row.mfg_date}
                onChange={(e) => update(index, { mfg_date: e.target.value })}
              />
            </label>
            <label className="space-y-0.5 text-[11px] text-muted-foreground">
              Quantity ({unit})
              <Input
                type="number"
                min="0"
                step="any"
                className="h-8 w-24 text-right font-mono text-xs"
                placeholder={shown.length === 1 ? quantity : ""}
                value={row.quantity}
                onChange={(e) => update(index, { quantity: e.target.value })}
              />
            </label>
            {shown.length > 1 && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                aria-label="Remove batch"
                onClick={() => onChange(shown.filter((_, i) => i !== index))}
              >
                <Trash2 className="h-3.5 w-3.5 text-destructive" />
              </Button>
            )}
            {days !== null && Number.isFinite(days) && (
              <span
                className={`pb-2 text-[11px] ${days < 0 ? "text-destructive" : "text-muted-foreground"}`}
              >
                {daysLeftText(days)}
              </span>
            )}
          </div>
        );
      })}
      <div className="flex items-center gap-3 text-[11px] text-muted-foreground">
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="h-7 text-xs"
          onClick={() => {
            // The empty quantity of a single row means "all"; with two rows it must be written.
            const first =
              shown.length === 1 && !shown[0].quantity ? [{ ...shown[0], quantity }] : shown;
            onChange([...first, newTypedBatch()]);
          }}
        >
          <Plus className="h-3 w-3" />
          Add batch
        </Button>
        {typedProgress(shown, quantity, unit)}
      </div>
    </div>
  );
}

interface BatchChooserProps {
  /** Batches to choose from, in the order in which they leave. */
  options: BatchQuantity[];
  loading?: boolean;
  chosen: ChosenBatches;
  onChange: (next: ChosenBatches) => void;
  /** Quantity of the line in `unit`. */
  quantity: string;
  unit: LineUnit;
  baseUnit: string;
  /** Said while the system chooses. */
  automatic?: string;
}

/** "Choose batch" on a line: nothing extra until the user wants to pick. */
export function BatchChooser({
  options,
  loading = false,
  chosen,
  onChange,
  quantity,
  unit,
  baseUnit,
  automatic = "Batch: earliest expiry first",
}: BatchChooserProps) {
  if (chosen === null) {
    return (
      <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
        {automatic}
        <button
          type="button"
          className="underline hover:text-foreground"
          onClick={() => onChange(fillInOrder(options, quantity, unit))}
        >
          Choose batch
        </button>
      </div>
    );
  }
  const unitName = unit?.unit_code ?? baseUnit;
  const problem = chosenProblem(chosen, quantity);
  const known = new Set(options.map((o) => o.batch_id));
  const gone = Object.keys(chosen).filter((id) => Number(chosen[id]) > 0 && !known.has(id));
  return (
    <div className="space-y-1 rounded-md border bg-muted/20 p-2 text-xs">
      {loading && <div className="text-muted-foreground">Loading batches...</div>}
      {!loading && options.length === 0 && (
        <div className="text-muted-foreground">No batches here.</div>
      )}
      {options.map((batch) => {
        const id = batch.batch_id ?? "";
        const days = batch.expiry_date ? daysLeft(batch.expiry_date) : null;
        return (
          <label key={id} className="flex flex-wrap items-center justify-between gap-2">
            <span>
              <span className="font-mono">{batch.batch_no}</span>
              {batch.expiry_date && ` · exp. ${batch.expiry_date}`}
              {days !== null && (
                <span className={days < 0 ? "text-destructive" : "text-muted-foreground"}>
                  {" "}
                  ({daysLeftText(days)})
                </span>
              )}
              <span className="text-muted-foreground">
                {" "}
                · {formatNumber(batch.quantity)} {baseUnit}
                {unit && quantityInUnit(batch.quantity, unit) !== null
                  ? ` = ${quantityInUnit(batch.quantity, unit)} ${unit.unit_code}`
                  : ""}
              </span>
            </span>
            <Input
              type="number"
              min="0"
              step="any"
              aria-label={`Quantity of ${batch.batch_no} (${unitName})`}
              className="h-7 w-20 text-right font-mono text-xs"
              value={chosen[id] ?? ""}
              onChange={(e) => onChange({ ...chosen, [id]: e.target.value })}
            />
          </label>
        );
      })}
      {gone.length > 0 && !loading && (
        <div className="text-destructive">
          A chosen batch has no stock here any more.{" "}
          <button
            type="button"
            className="underline"
            onClick={() =>
              onChange(Object.fromEntries(Object.entries(chosen).filter(([id]) => known.has(id))))
            }
          >
            Remove it
          </button>
        </div>
      )}
      <div className="flex justify-between gap-2 text-[11px]">
        <span className={problem ? "text-destructive" : "text-muted-foreground"}>
          {formatNumber(chosenTotal(chosen) ?? 0)} of {formatNumber(quantity || 0)} {unitName}{" "}
          chosen
        </span>
        <button
          type="button"
          className="text-muted-foreground underline hover:text-foreground"
          onClick={() => onChange(null)}
        >
          Let the system choose
        </button>
      </div>
    </div>
  );
}

interface StockBatchChooserProps
  extends Omit<BatchChooserProps, "options" | "loading"> {
  itemId: string;
  locationId: string;
  /** Expired batches: a sale never shows them; a transfer or write-off can take them. */
  expired: "hide" | "show" | "only";
}

/** `BatchChooser` with the stock of one location. */
export function StockBatchChooser({
  itemId,
  locationId,
  expired,
  ...chooser
}: StockBatchChooserProps) {
  const query = useItemBatches(itemId, locationId);
  if (!locationId) {
    return (
      <div className="text-[11px] text-muted-foreground">
        {chooser.automatic ?? "Batch: earliest expiry first"}. Choose a location to pick a batch.
      </div>
    );
  }
  const options = (query.data?.items ?? []).filter((b) =>
    expired === "hide"
      ? b.status !== "expired"
      : expired === "only"
        ? b.status === "expired"
        : true
  );
  return (
    <div className="space-y-1">
      {query.isError && <div className="text-xs text-destructive">{query.error.message}</div>}
      <BatchChooser {...chooser} options={options} loading={query.isLoading} />
    </div>
  );
}
