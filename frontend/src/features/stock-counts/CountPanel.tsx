import { Check, RotateCcw, Trash2 } from "lucide-react";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";

import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import { formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  batchKey,
  batchLabel,
  countGet,
  countPost,
  errorText,
  newKey,
  NoConnectionError,
  secondsSince,
  shopTime,
} from "@/features/stock-counts/countApi";
import {
  addQuantity,
  chooseBatch,
  draftBatches,
  draftParts,
  draftProblem,
  draftSummary,
  draftTotal,
  draftUnits,
  isTyped,
  NO_BATCH,
  noneInOtherBatches,
  openDraft,
  setQuantity,
  type CountDraft,
  type CountMode,
} from "@/features/stock-counts/countDraft";
import { QuantityField } from "@/features/stock-counts/QuantityField";
import { ApiError } from "@/lib/api";
import { tracksBatches } from "@/lib/batches";
import { useScan, type ScanMessage } from "@/lib/scan";
import { formatQuantity, unitKey } from "@/lib/units";
import type { CountBatch, CountItem, CountScanResult, StockCountDetail } from "@/types/api";

/** An entry on its way to the server. It stays here until the server has it. */
interface Unsaved {
  key: string;
  draft: CountDraft;
  busy: boolean;
  error: string | null;
  /** Counted before by somebody: the user must say whether this is more, or a new count. */
  asksMode: boolean;
}

export interface CountPanelHandle {
  open: (itemId: string, mode?: CountMode) => void;
}

interface CountPanelProps {
  count: StockCountDetail;
  onSaved: () => void;
  onDirtyChange: (dirty: boolean) => void;
}

/** Counting with a scanner or by hand: one item at a time, saved when the next one is scanned. */
export const CountPanel = forwardRef<CountPanelHandle, CountPanelProps>(function CountPanel(
  { count, onSaved, onDirtyChange },
  ref
) {
  const [draft, setDraft] = useState<CountDraft | null>(null);
  const [unsaved, setUnsaved] = useState<Unsaved[]>([]);
  const [saved, setSaved] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const scanRef = useRef<HTMLInputElement>(null);

  const dirty = isTyped(draft) || unsaved.length > 0;
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);

  const send = async (entry: Unsaved) => {
    const { key, draft: d } = entry;
    const update = (change: Partial<Unsaved>) =>
      setUnsaved((all) => all.map((u) => (u.key === key ? { ...u, ...change } : u)));
    update({ busy: true, error: null });
    try {
      await countPost(
        count,
        "/entries",
        {
          source: "live",
          items: [
            {
              item_id: d.item.item_id,
              ...(d.mode ? { mode: d.mode } : {}),
              age_seconds: secondsSince(d.start),
              parts: draftParts(d),
            },
          ],
        },
        key
      );
      setUnsaved((all) => all.filter((u) => u.key !== key));
      setSaved(`Saved ${d.item.sku}: ${draftSummary(d)}`);
      onSaved();
    } catch (err) {
      update({
        busy: false,
        error:
          err instanceof NoConnectionError
            ? "No connection. Your count is still here; press Try again."
            : errorText(err),
        asksMode: err instanceof ApiError && err.code === "already_counted",
      });
    }
  };

  const queue = (d: CountDraft) => {
    const entry: Unsaved = { key: newKey(), draft: d, busy: true, error: null, asksMode: false };
    setSaved(null);
    // "PAN +1 pcs" is about the scan, not about the saving that starts now.
    scan.notify(null);
    setUnsaved((all) => [...all, entry]);
    void send(entry);
  };

  /** Saves the open item; false when something is missing. */
  const save = (d: CountDraft): boolean => {
    const problem = draftProblem(d);
    setError(problem);
    if (problem) return false;
    queue(d);
    setDraft(null);
    scanRef.current?.focus();
    return true;
  };

  /** A new request with another choice is another request, so it gets its own key. */
  const chooseMode = (entry: Unsaved, mode: CountMode) => {
    setUnsaved((all) => all.filter((u) => u.key !== entry.key));
    queue({ ...entry.draft, mode });
  };

  const scan = useScan<CountScanResult>({
    resolve: (code) => countPost<CountScanResult>(count, "/scan", { code }),
    onScan: (result, code): ScanMessage => {
      const { item } = result;
      if (result.status !== "matched" || !item) {
        return { kind: "destructive", text: `${code}: ${result.message ?? "Unknown code"}` };
      }
      const isOpen = draft?.item.item_id === item.item_id;
      if (draft && !isOpen && isTyped(draft)) {
        const problem = draftProblem(draft);
        if (problem) {
          return {
            kind: "destructive",
            text: `Finish ${draft.item.sku} first (${problem}), then scan ${code} again.`,
          };
        }
        queue(draft);
      }
      const isBase = !result.unit_factor || Number(result.unit_factor) === 1;
      const unit = isBase
        ? null
        : { unit_code: result.unit_code ?? "", unit_factor: result.unit_factor ?? "1" };
      const base = isOpen && draft ? draft : openDraft(item);
      const next = addQuantity(base, unitKey(unit), result.quantity ?? "1");
      if (!next) {
        return { kind: "destructive", text: `${item.sku}: correct the quantity, then scan again.` };
      }
      setError(null);
      setSaved(null);
      setDraft(next);
      const added = `${formatNumber(result.quantity ?? "1")} ${unit?.unit_code ?? item.unit_of_measure}`;
      const waits = tracksBatches(item) && next.batch === NO_BATCH;
      return {
        kind: "success",
        text: `${item.sku} +${added}${waits ? ". Now choose the batch" : ""}`,
      };
    },
  });

  const open = async (itemId: string, mode?: CountMode) => {
    if (draft && isTyped(draft) && !save(draft)) return;
    setSaved(null);
    scan.notify(null);
    try {
      const item = await countGet<CountItem>(count, `/items/${itemId}`);
      setError(null);
      setDraft(openDraft(item, mode ?? null));
    } catch (err) {
      setError(errorText(err));
    }
  };
  useImperativeHandle(ref, () => ({ open: (itemId, mode) => void open(itemId, mode) }));

  return (
    <div className="space-y-3">
      <ScanBox
        scan={scan}
        inputRef={scanRef}
        autoFocus
        label="Scan a barcode or type a product code"
        buttonText="Open"
      />
      <ScanNotice scan={scan} />
      {saved && (
        <Alert role="status" variant="success">
          {saved}
        </Alert>
      )}
      {error && <Alert variant="destructive">{error}</Alert>}

      {unsaved.map((u) => (
        <UnsavedEntry
          key={u.key}
          entry={u}
          onRetry={() => {
            scan.notify(null);
            void send(u);
          }}
          onChoose={(mode) => chooseMode(u, mode)}
          onEdit={
            isTyped(draft)
              ? undefined
              : () => {
                  setUnsaved((all) => all.filter((x) => x.key !== u.key));
                  setDraft(u.draft);
                }
          }
          onRemove={() => setUnsaved((all) => all.filter((x) => x.key !== u.key))}
        />
      ))}

      {draft ? (
        <OpenItem
          count={count}
          draft={draft}
          onChange={(next) => {
            setError(null);
            setDraft(next);
          }}
          onSave={() => save(draft)}
          onScan={scan.submit}
          onClear={() => {
            setError(null);
            setDraft(null);
            scanRef.current?.focus();
          }}
          onItemChanged={onSaved}
        />
      ) : (
        <Card>
          <CardContent className="py-12 text-center text-sm text-muted-foreground">
            Scan the first product. Scan every piece, or scan one and type the quantity.
            <br />
            An item is saved when you press Enter or scan the next product.
          </CardContent>
        </Card>
      )}
    </div>
  );
});

function UnsavedEntry({
  entry,
  onRetry,
  onChoose,
  onEdit,
  onRemove,
}: {
  entry: Unsaved;
  onRetry: () => void;
  onChoose: (mode: CountMode) => void;
  onEdit?: () => void;
  onRemove: () => void;
}) {
  const { draft, busy, error, asksMode } = entry;
  return (
    <Alert variant={error ? "destructive" : "warning"} className="space-y-2">
      <div>
        <strong>{draft.item.sku}</strong> {draftSummary(draft)} —{" "}
        {busy ? "saving..." : "NOT saved yet"}
      </div>
      {error && <div>{error}</div>}
      {!busy && (
        <div className="flex flex-wrap gap-2">
          {asksMode ? (
            <>
              <Button className="h-11" onClick={() => onChoose("add")}>
                Add (another place)
              </Button>
              <Button className="h-11" variant="outline" onClick={() => onChoose("replace")}>
                Count again (replace)
              </Button>
            </>
          ) : (
            <Button className="h-11" onClick={onRetry}>
              <RotateCcw className="h-4 w-4" />
              Try again
            </Button>
          )}
          {onEdit && (
            <Button className="h-11" variant="outline" onClick={onEdit}>
              Change
            </Button>
          )}
          <Button className="h-11" variant="ghost" onClick={onRemove}>
            <Trash2 className="h-4 w-4" />
            Remove
          </Button>
        </div>
      )}
    </Alert>
  );
}

function OpenItem({
  count,
  draft,
  onChange,
  onSave,
  onScan,
  onClear,
  onItemChanged,
}: {
  count: StockCountDetail;
  draft: CountDraft;
  onChange: (draft: CountDraft) => void;
  onSave: () => void;
  onScan: (code: string) => void;
  onClear: () => void;
  onItemChanged: () => void;
}) {
  const { item } = draft;
  const withBatches = tracksBatches(item);
  const total = draftTotal(draft);
  const wasCounted = item.counted_qty !== null || item.left_out;

  return (
    <Card>
      <CardContent className="space-y-4 p-4">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="text-xl font-semibold leading-tight">{item.name}</div>
            {item.name_bn && <div className="text-lg leading-tight">{item.name_bn}</div>}
            <div className="font-mono text-sm text-muted-foreground">{item.sku}</div>
          </div>
          <div className="flex flex-wrap gap-1">
            {!item.on_list && <Badge variant="warning">Not on the list: found here</Badge>}
            {item.needs_recount && <Badge variant="destructive">Count again</Badge>}
            {item.left_out && <Badge variant="secondary">Left out before</Badge>}
            {item.on_hand !== undefined && (
              <Badge variant="outline">
                System: {formatNumber(item.on_hand)} {item.unit_of_measure}
              </Badge>
            )}
          </div>
        </div>

        {wasCounted && (
          <Alert variant="warning" className="space-y-2">
            <div>
              {item.counted_qty !== null
                ? `Already counted: ${formatNumber(item.counted_qty)} ${item.unit_of_measure}.`
                : "This item was left out."}{" "}
              What is this count?
            </div>
            <div className="flex flex-wrap gap-2">
              {!item.left_out && (
                <Button
                  className="h-11"
                  variant={draft.mode === "add" ? "default" : "outline"}
                  onClick={() => onChange({ ...draft, mode: "add" })}
                >
                  Add (another place)
                </Button>
              )}
              <Button
                className="h-11"
                variant={draft.mode === "replace" ? "default" : "outline"}
                onClick={() => onChange({ ...draft, mode: "replace" })}
              >
                Count again (replace)
              </Button>
            </div>
          </Alert>
        )}

        {withBatches && <BatchChips draft={draft} onChange={onChange} />}

        <div className="space-y-2">
          {draftUnits(item).map((unit) => {
            const key = unitKey(unit);
            const name = unit
              ? `${unit.unit_code} (${formatNumber(unit.unit_factor)} ${item.unit_of_measure})`
              : item.unit_of_measure;
            return (
              <QuantityField
                key={`${draft.batch}/${key}`}
                label={`Quantity in ${name}`}
                unit={name}
                value={draft.quantities[draft.batch]?.[key] ?? ""}
                onChange={(q) => onChange(setQuantity(draft, draft.batch, key, q))}
                onEnter={onSave}
                onScan={onScan}
              />
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button className="h-12 flex-1 text-base" onClick={onSave}>
            <Check className="h-5 w-5" />
            Save{total ? ` ${total}` : ""}
          </Button>
          {!total && (
            <Button
              className="h-12"
              variant="outline"
              onClick={() =>
                onChange(withBatches ? noneInOtherBatches(draft) : setQuantity(draft, NO_BATCH, "", "0"))
              }
            >
              None here (0)
            </Button>
          )}
          <Button className="h-12" variant="ghost" onClick={onClear}>
            Clear
          </Button>
        </div>

        <SavedEntries
          count={count}
          item={item}
          onItem={(next) => {
            onChange({ ...draft, item: next });
            onItemChanged();
          }}
        />
      </CardContent>
    </Card>
  );
}

function BatchChips({
  draft,
  onChange,
}: {
  draft: CountDraft;
  onChange: (draft: CountDraft) => void;
}) {
  const { item } = draft;
  const [adding, setAdding] = useState(false);
  const [number, setNumber] = useState("");
  const [expiry, setExpiry] = useState("");
  const [error, setError] = useState<string | null>(null);
  const batches = draftBatches(draft);
  const blank = batches.filter((b) => draftTotal(draft, batchKey(b)) === null).length;

  const add = () => {
    if (item.track_batch && !number.trim()) return setError("Enter the batch number");
    if (item.track_expiry && !expiry) return setError("Enter the expiry date");
    const typed: CountBatch = {
      batch_id: null,
      batch_no: item.track_batch ? number.trim() : "",
      mfg_date: null,
      expiry_date: expiry || null,
      is_placeholder: false,
    };
    const key = batchKey(typed);
    const known = batches.some((b) => batchKey(b) === key);
    onChange(
      chooseBatch(known ? draft : { ...draft, newBatches: [...draft.newBatches, typed] }, key)
    );
    setAdding(false);
    setNumber("");
    setExpiry("");
    setError(null);
  };

  return (
    <div className="space-y-2">
      <Label>Batch{draft.batch === NO_BATCH ? " — choose one" : ""}</Label>
      <div className="flex flex-wrap gap-2">
        {batches.map((b) => {
          const key = batchKey(b);
          const total = draftTotal(draft, key);
          return (
            <Button
              key={key}
              className="h-auto min-h-11 flex-col gap-0 py-1"
              variant={draft.batch === key ? "default" : "outline"}
              aria-pressed={draft.batch === key}
              onClick={() => onChange(chooseBatch(draft, key))}
            >
              <span>{batchLabel(b)}</span>
              {total && <span className="font-mono text-xs">{total}</span>}
            </Button>
          );
        })}
        <Button className="h-11" variant="ghost" onClick={() => setAdding((a) => !a)}>
          + Other batch
        </Button>
        {blank > 0 && blank < batches.length && (
          <Button
            className="h-11"
            variant="ghost"
            onClick={() => onChange(noneInOtherBatches(draft))}
          >
            None of the others (0)
          </Button>
        )}
      </div>
      {adding && (
        <div className="flex flex-wrap items-end gap-2 rounded-md border p-3">
          {item.track_batch && (
            <div className="space-y-1">
              <Label htmlFor="count-batch-no">Batch number</Label>
              <Input
                id="count-batch-no"
                className="h-11"
                maxLength={64}
                value={number}
                onChange={(e) => setNumber(e.target.value)}
              />
            </div>
          )}
          <div className="space-y-1">
            <Label htmlFor="count-expiry">
              Expiry date{item.track_expiry ? "" : " (if it has one)"}
            </Label>
            <Input
              id="count-expiry"
              type="date"
              className="h-11"
              value={expiry}
              onChange={(e) => setExpiry(e.target.value)}
            />
          </div>
          <Button className="h-11" onClick={add}>
            Use this batch
          </Button>
          {error && <p className="w-full text-sm text-destructive">{error}</p>}
        </div>
      )}
    </div>
  );
}

/** What is already saved for the item. People can take back what they entered themselves. */
function SavedEntries({
  count,
  item,
  onItem,
}: {
  count: StockCountDetail;
  item: CountItem;
  onItem: (item: CountItem) => void;
}) {
  const [target, setTarget] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (item.entries.length === 0) return null;

  const takeBack = async (id: string) => {
    setBusy(true);
    setError(null);
    try {
      onItem(await countPost<CountItem>(count, `/entries/${id}/void`, { reason: reason.trim() }));
      setTarget(null);
      setReason("");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-1 border-t pt-3 text-sm">
      <div className="font-medium">Saved for this item</div>
      {item.entries.map((e) => (
        <div key={e.id} className="space-y-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className={e.voided_at ? "font-mono line-through" : "font-mono"}>
              {formatQuantity(e.quantity, item.unit_of_measure, e.entry, true)}
            </span>
            {e.batch && <span>{batchLabel(e.batch)}</span>}
            <span className="text-xs text-muted-foreground">
              {e.counted_by_username}, {shopTime(e.counted_at)}
              {e.source === "paper" ? " (paper)" : ""}
              {e.void_reason ? ` — ${e.void_reason}` : ""}
            </span>
            {e.is_mine && !e.voided_at && target !== e.id && (
              <Button variant="ghost" size="sm" onClick={() => setTarget(e.id)}>
                Take back
              </Button>
            )}
          </div>
          {target === e.id && (
            <div className="flex flex-wrap gap-2">
              <Input
                aria-label="Reason for taking the entry back"
                className="h-11 max-w-xs"
                placeholder="Reason"
                maxLength={255}
                value={reason}
                onChange={(ev) => setReason(ev.target.value)}
              />
              <Button
                className="h-11"
                variant="destructive"
                disabled={busy || reason.trim().length < 3}
                onClick={() => void takeBack(e.id)}
              >
                Take back
              </Button>
              <Button className="h-11" variant="ghost" onClick={() => setTarget(null)}>
                Keep
              </Button>
            </div>
          )}
          {target === e.id && error && <p className="text-destructive">{error}</p>}
        </div>
      ))}
    </div>
  );
}
