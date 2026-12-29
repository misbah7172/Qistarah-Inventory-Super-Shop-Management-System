import { Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import {
  batchBody,
  batchKey,
  batchLabel,
  countPost,
  errorText,
  newKey,
  NoConnectionError,
} from "@/features/stock-counts/countApi";
import type { CountMode } from "@/features/stock-counts/countDraft";
import { ApiError } from "@/lib/api";
import { tracksBatches } from "@/lib/batches";
import { toScaled, unitKey, type LineUnit } from "@/lib/units";
import type { CountBatch, CountItem, CountScanResult, StockCountDetail } from "@/types/api";

interface PaperRow {
  id: string;
  item: CountItem;
  unit: LineUnit;
  quantity: string;
  batch: CountBatch | null;
  mode: CountMode | null;
}

/** The server takes at most this many items in one request. */
const ITEMS_PER_REQUEST = 100;

const isNumber = (quantity: string) => toScaled(quantity, 4) !== null;

/** Typing a printed sheet: times once, then code, quantity, Enter for every row. */
export function PaperEntry({
  count,
  onSaved,
  onDirtyChange,
}: {
  count: StockCountDetail;
  onSaved: () => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [started, setStarted] = useState("");
  const [finished, setFinished] = useState("");
  const [code, setCode] = useState("");
  const [item, setItem] = useState<CountItem | null>(null);
  const [unit, setUnit] = useState<LineUnit>(null);
  const [batch, setBatch] = useState<string>("");
  const [newBatch, setNewBatch] = useState({ no: "", expiry: "" });
  const [quantity, setQuantity] = useState("");
  const [rows, setRows] = useState<PaperRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "success" | "destructive"; text: string } | null>(
    null
  );
  const codeRef = useRef<HTMLInputElement>(null);
  const quantityRef = useRef<HTMLInputElement>(null);
  // The same rows sent again after an error are the same request.
  const lastRequest = useRef({ body: "", key: "" });

  const dirty = rows.length > 0;
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);

  const units: LineUnit[] = item ? [null, ...item.units] : [null];
  const fail = (text: string) => setMessage({ kind: "destructive", text });

  const findItem = async () => {
    const typed = code.trim();
    if (!typed) return;
    setBusy(true);
    setMessage(null);
    try {
      const found = await countPost<CountScanResult>(count, "/scan", { code: typed });
      if (found.status !== "matched" || !found.item) {
        fail(`${typed}: ${found.message ?? "Unknown code"}`);
        return;
      }
      setItem(found.item);
      setUnit(
        found.item.units.find(
          (u) => u.unit_code === found.unit_code && Number(found.unit_factor) !== 1
        ) ?? null
      );
      setBatch("");
      setNewBatch({ no: "", expiry: "" });
      window.setTimeout(() => quantityRef.current?.focus(), 0);
    } catch (err) {
      fail(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const addRow = () => {
    if (!item) return;
    if (!isNumber(quantity)) return fail("Enter the quantity. For none, enter 0");
    let chosen: CountBatch | null = null;
    if (tracksBatches(item)) {
      if (batch === "new") {
        if (item.track_batch && !newBatch.no.trim()) return fail("Enter the batch number");
        if (item.track_expiry && !newBatch.expiry) return fail("Enter the expiry date");
        chosen = {
          batch_id: null,
          batch_no: newBatch.no.trim(),
          expiry_date: newBatch.expiry || null,
          mfg_date: null,
          is_placeholder: false,
        };
      } else {
        chosen = item.batches.find((b) => batchKey(b) === batch) ?? null;
      }
      if (!chosen) return fail("Choose the batch");
    }
    const earlier = rows.find((r) => r.item.item_id === item.item_id);
    setRows((all) => [
      { id: newKey(), item, unit, quantity: quantity.trim(), batch: chosen, mode: earlier?.mode ?? null },
      ...all,
    ]);
    setMessage(null);
    setItem(null);
    setCode("");
    setQuantity("");
    window.setTimeout(() => codeRef.current?.focus(), 0);
  };

  const save = async () => {
    if (!started || !finished) return fail("Enter when the counting of this sheet started and finished");
    setBusy(true);
    setMessage(null);
    let left = [...rows].reverse();
    let done = 0;
    try {
      while (left.length > 0) {
        const ids = [...new Set(left.map((r) => r.item.item_id))].slice(0, ITEMS_PER_REQUEST);
        const now = left.filter((r) => ids.includes(r.item.item_id));
        const body = {
          source: "paper",
          started_at: started,
          finished_at: finished,
          items: ids.map((id) => {
            const parts = now.filter((r) => r.item.item_id === id);
            const mode = parts[0].mode;
            return {
              item_id: id,
              ...(mode ? { mode } : {}),
              parts: parts.map((r) => ({
                ...(r.unit
                  ? { entry: { ...r.unit, quantity: r.quantity } }
                  : { quantity: r.quantity }),
                ...(r.batch ? { batch: batchBody(r.batch, r.item.track_batch) } : {}),
              })),
            };
          }),
        };
        const text = JSON.stringify(body);
        if (lastRequest.current.body !== text) lastRequest.current = { body: text, key: newKey() };
        await countPost(count, "/entries", body, lastRequest.current.key);
        done += ids.length;
        left = left.filter((r) => !ids.includes(r.item.item_id));
        setRows([...left].reverse());
      }
      setMessage({ kind: "success", text: `Saved ${done} item${done === 1 ? "" : "s"}.` });
      setStarted("");
      setFinished("");
    } catch (err) {
      const hint =
        err instanceof ApiError && err.code === "already_counted"
          ? " Use the last column of that row."
          : "";
      const text =
        err instanceof NoConnectionError
          ? "No connection. Your rows are still here; press Save again"
          : errorText(err);
      fail(`${text}.${hint}${done > 0 ? ` ${done} items before it are saved.` : ""}`);
    } finally {
      setBusy(false);
      if (done > 0) onSaved();
    }
  };

  const setMode = (itemId: string, mode: CountMode | null) =>
    setRows((all) => all.map((r) => (r.item.item_id === itemId ? { ...r, mode } : r)));

  return (
    <div className="space-y-3">
      <Card>
        <CardContent className="space-y-4 p-4">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label htmlFor="paper-start">Counting started (time on the sheet)</Label>
              <Input
                id="paper-start"
                type="datetime-local"
                className="h-11"
                value={started}
                onChange={(e) => {
                  setStarted(e.target.value);
                  if (!finished) setFinished(e.target.value);
                }}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="paper-end">Counting finished</Label>
              <Input
                id="paper-end"
                type="datetime-local"
                className="h-11"
                value={finished}
                onChange={(e) => setFinished(e.target.value)}
              />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">
            The times matter: sales after the counting are taken into account, and an item that was
            sold during it must be counted again. Bangladesh time.
          </p>

          <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-48 flex-1 space-y-1">
              <Label htmlFor="paper-code">Product code</Label>
              <Input
                id="paper-code"
                ref={codeRef}
                className="h-11 font-mono"
                autoComplete="off"
                value={code}
                onChange={(e) => {
                  setCode(e.target.value);
                  setItem(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void findItem();
                  }
                }}
              />
            </div>
            {item && tracksBatches(item) && (
              <div className="min-w-44 space-y-1">
                <Label htmlFor="paper-batch">Batch</Label>
                <Select
                  id="paper-batch"
                  className="h-11"
                  value={batch}
                  onChange={(e) => setBatch(e.target.value)}
                >
                  <option value="">Choose...</option>
                  {item.batches.map((b) => (
                    <option key={batchKey(b)} value={batchKey(b)}>
                      {batchLabel(b)}
                    </option>
                  ))}
                  <option value="new">Other batch...</option>
                </Select>
              </div>
            )}
            {item && batch === "new" && (
              <>
                {item.track_batch && (
                  <Input
                    aria-label="Batch number"
                    placeholder="Batch number"
                    className="h-11 w-40"
                    maxLength={64}
                    value={newBatch.no}
                    onChange={(e) => setNewBatch({ ...newBatch, no: e.target.value })}
                  />
                )}
                <Input
                  aria-label="Expiry date"
                  type="date"
                  className="h-11 w-40"
                  value={newBatch.expiry}
                  onChange={(e) => setNewBatch({ ...newBatch, expiry: e.target.value })}
                />
              </>
            )}
            <div className="w-32 space-y-1">
              <Label htmlFor="paper-quantity">Quantity</Label>
              <Input
                id="paper-quantity"
                ref={quantityRef}
                inputMode="decimal"
                autoComplete="off"
                className="h-11 font-mono"
                disabled={!item}
                value={quantity}
                onChange={(e) => setQuantity(e.target.value.replace(",", "."))}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    addRow();
                  }
                }}
              />
            </div>
            {units.length > 1 ? (
              <Select
                aria-label="Unit"
                className="h-11 w-32"
                value={unitKey(unit)}
                onChange={(e) =>
                  setUnit(units.find((u) => unitKey(u) === e.target.value) ?? null)
                }
              >
                {units.map((u) => (
                  <option key={unitKey(u)} value={unitKey(u)}>
                    {u ? `${u.unit_code} (${Number(u.unit_factor)})` : item?.unit_of_measure}
                  </option>
                ))}
              </Select>
            ) : (
              <span className="pb-3 text-sm text-muted-foreground">{item?.unit_of_measure}</span>
            )}
            <Button className="h-11" variant="outline" disabled={busy} onClick={() => (item ? addRow() : void findItem())}>
              {item ? "Add row" : "Find"}
            </Button>
          </div>
          {item && (
            <p className="text-sm">
              <strong>{item.name}</strong> <span className="font-mono">{item.sku}</span>
            </p>
          )}
        </CardContent>
      </Card>

      {message && (
        <Alert role="status" variant={message.kind}>
          {message.text}
        </Alert>
      )}

      {rows.length > 0 && (
        <Card>
          <CardContent className="space-y-2 p-4">
            {rows.map((r) => (
              <div
                key={r.id}
                className="flex flex-wrap items-center gap-2 border-b pb-2 text-sm last:border-0"
              >
                <div className="min-w-40 flex-1">
                  <span className="font-mono">{r.item.sku}</span> {r.item.name}
                  {r.batch && (
                    <div className="text-xs text-muted-foreground">{batchLabel(r.batch)}</div>
                  )}
                </div>
                <Input
                  aria-label={`Quantity of ${r.item.sku}`}
                  inputMode="decimal"
                  className="h-10 w-24 text-right font-mono"
                  value={r.quantity}
                  onChange={(e) => {
                    const next = e.target.value.replace(",", ".");
                    setRows((all) => all.map((x) => (x.id === r.id ? { ...x, quantity: next } : x)));
                  }}
                />
                <span className="w-16">{r.unit?.unit_code ?? r.item.unit_of_measure}</span>
                <Select
                  aria-label={`${r.item.sku}: first count, more, or count again`}
                  className="h-10 w-44"
                  value={r.mode ?? ""}
                  onChange={(e) =>
                    setMode(r.item.item_id, (e.target.value || null) as CountMode | null)
                  }
                >
                  <option value="">First count</option>
                  <option value="add">Add (another place)</option>
                  <option value="replace">Count again (replace)</option>
                </Select>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label={`Remove ${r.item.sku}`}
                  onClick={() => setRows((all) => all.filter((x) => x.id !== r.id))}
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              </div>
            ))}
            <Button
              className="h-12 w-full text-base"
              disabled={busy || rows.some((r) => !isNumber(r.quantity))}
              onClick={() => void save()}
            >
              {busy ? "Saving..." : `Save ${rows.length} row${rows.length === 1 ? "" : "s"}`}
            </Button>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
