import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Factory,
  Printer,
  QrCode,
  RotateCcw,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { LocationSelectField } from "@/components/common/QuickAddSelects";
import { formatCurrency, formatItemType, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import {
  LabelPrintDialog,
  type PrintableLabelItem,
} from "@/features/scanner/LabelPrintDialog";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { serialDetailUrl } from "@/lib/serialUtils";
import type {
  AssemblyBatch,
  AssemblyPreview,
  ItemWithStock,
  Location,
  PaginatedResponse,
  SerialDetail,
} from "@/types/api";

function summarizeConsumptions(batch: AssemblyBatch): string {
  const totals = new Map<string, number>();
  for (const c of batch.consumptions) {
    totals.set(c.consumed_sku, (totals.get(c.consumed_sku) ?? 0) + Number(c.quantity_consumed));
  }
  return Array.from(totals.entries())
    .map(([sku, qty]) => `${formatNumber(String(qty))}× ${sku}`)
    .join(", ");
}

function makeIdempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `qst-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function ManufacturingPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const [mode, setMode] = useState<"custom_module" | "finished_device">("custom_module");
  const [outputItemId, setOutputItemId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [quantity, setQuantity] = useState("1");
  const [notes, setNotes] = useState("");
  const [selectedSerials, setSelectedSerials] = useState<Record<string, string[]>>({});
  const [serialScanInput, setSerialScanInput] = useState("");
  const [serialScanFeedback, setSerialScanFeedback] = useState<{
    kind: "success" | "destructive";
    text: string;
  } | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState(makeIdempotencyKey);
  const [preview, setPreview] = useState<AssemblyPreview | null>(null);
  const [lastCreatedBatch, setLastCreatedBatch] = useState<AssemblyBatch | null>(null);
  const [printLabels, setPrintLabels] = useState<PrintableLabelItem[] | null>(null);
  const [reverseBatchTarget, setReverseBatchTarget] = useState<AssemblyBatch | null>(null);
  const [reverseBatchErr, setReverseBatchErr] = useState<string | null>(null);
  const canReverseBatch = hasPermission("stock:reverse");

  const itemsQuery = useQuery({
    queryKey: ["items", "for-mfg", mode],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>(
        `/items?item_type=${mode}&page=1&page_size=200`
      ),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });

  const batchesQuery = useQuery({
    queryKey: ["batches", mode],
    queryFn: () =>
      apiRequest<AssemblyBatch[]>(
        mode === "custom_module" ? "/manufacturing/batches" : "/assemblies/batches"
      ),
  });

  const previewEndpoint =
    mode === "custom_module" ? "/manufacturing/preview" : "/assemblies/preview";
  const executeEndpoint =
    mode === "custom_module" ? "/manufacturing/execute" : "/assemblies/execute";

  const previewMut = useMutation<AssemblyPreview, ApiError>({
    mutationFn: () =>
      apiRequest<AssemblyPreview>(previewEndpoint, {
        method: "POST",
        body: JSON.stringify({
          output_item_id: outputItemId,
          quantity: Number(quantity),
          location_id: locationId || null,
        }),
      }),
    onSuccess: (data) => {
      setPreview(data);
      setSelectedSerials({});
      setSerialScanInput("");
      setSerialScanFeedback(null);
      setLastCreatedBatch(null);
      setIdempotencyKey(makeIdempotencyKey());
    },
  });

  const executeMut = useMutation<AssemblyBatch, ApiError>({
    mutationFn: () =>
      apiRequest<AssemblyBatch>(executeEndpoint, {
        method: "POST",
        headers: { "Idempotency-Key": idempotencyKey },
        body: JSON.stringify({
          output_item_id: outputItemId,
          quantity: Number(quantity),
          location_id: locationId || null,
          consumed_serials: selectedSerials,
          notes: notes.trim() || null,
        }),
      }),
    onSuccess: (batch) => {
      setLastCreatedBatch(batch);
      setPreview(null);
      setNotes("");
      setSelectedSerials({});
      setSerialScanInput("");
      setSerialScanFeedback(null);
      setIdempotencyKey(makeIdempotencyKey());
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["batches"] });
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
      queryClient.invalidateQueries({ queryKey: ["serials"] });
    },
  });

  const reverseBatchMut = useMutation<AssemblyBatch, ApiError, AssemblyBatch>({
    mutationFn: (batch) => {
      const base = batch.batch_type === "custom_module" ? "/manufacturing" : "/assemblies";
      return apiRequest<AssemblyBatch>(`${base}/batches/${batch.id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reason: "Reversed from Manufacturing History" }),
      });
    },
    onSuccess: () => {
      setReverseBatchTarget(null);
      setReverseBatchErr(null);
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["batches"] });
      queryClient.invalidateQueries({ queryKey: ["bom-accounting"] });
      queryClient.invalidateQueries({ queryKey: ["serials"] });
    },
    onError: (err) => setReverseBatchErr(err.message),
  });

  const canExecute =
    mode === "custom_module"
      ? hasPermission("manufacturing:execute")
      : hasPermission("assembly:execute");

  const toggleSerialSelection = (itemId: string, serial: string, maxRequired: number) => {
    setSelectedSerials((prev) => {
      const current = prev[itemId] ?? [];
      if (current.includes(serial)) {
        return { ...prev, [itemId]: current.filter((s) => s !== serial) };
      }
      if (current.length >= maxRequired) {
        return prev;
      }
      return { ...prev, [itemId]: [...current, serial] };
    });
  };

  const handleSerialBarcodeAttach = async (rawCode: string) => {
    const code = rawCode.trim();
    if (!code || !preview) return;
    setSerialScanFeedback(null);
    const low = code.toLowerCase();

    for (const req of preview.requirements) {
      if (!req.is_serialized) continue;
      const matchedSn = req.available_serials.find((sn) => sn.toLowerCase() === low);
      if (matchedSn) {
        const current = selectedSerials[req.child_item_id] ?? [];
        const maxNeeded = Number(req.required_quantity);
        if (current.includes(matchedSn)) {
          setSerialScanFeedback({
            kind: "destructive",
            text: `Serial ${matchedSn} is already selected for ${req.child_sku}.`,
          });
          return;
        }
        if (current.length >= maxNeeded) {
          setSerialScanFeedback({
            kind: "destructive",
            text: `All ${maxNeeded} required serial(s) for ${req.child_sku} are already selected.`,
          });
          return;
        }
        setSelectedSerials((prev) => ({
          ...prev,
          [req.child_item_id]: [...(prev[req.child_item_id] ?? []), matchedSn],
        }));
        setSerialScanFeedback({
          kind: "success",
          text: `Attached ${matchedSn} to ${req.child_sku} (${current.length + 1}/${maxNeeded}).`,
        });
        setSerialScanInput("");
        return;
      }
    }

    try {
      const info = await apiRequest<SerialDetail>(
        `/serials/lookup?serial_number=${encodeURIComponent(code)}`
      );
      if (info.status !== "in_stock") {
        const owner = info.root_machine_serial || info.parent_serial_number;
        setSerialScanFeedback({
          kind: "destructive",
          text: owner
            ? `Serial ${info.serial_number} (${info.item_sku}) is already attached to ${owner} and cannot be used here.`
            : `Serial ${info.serial_number} (${info.item_sku}) is unavailable (status: ${info.status}).`,
        });
      } else {
        setSerialScanFeedback({
          kind: "destructive",
          text: `Serial ${info.serial_number} belongs to ${info.item_sku} at ${info.location_code ?? "unknown"}, which is not required at this build location.`,
        });
      }
    } catch {
      setSerialScanFeedback({
        kind: "destructive",
        text: `Serial '${code}' is not an available unattached serial for this BOM.`,
      });
    }
  };

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Manufacturing &amp; Assembly</h1>
      </div>

      <Tabs
        value={mode}
        onValueChange={(v) => {
          setMode(v as "custom_module" | "finished_device");
          setOutputItemId("");
          setPreview(null);
          setLastCreatedBatch(null);
          setSelectedSerials({});
        }}
      >
        <TabsList>
          <TabsTrigger value="custom_module">Build Custom Modules</TabsTrigger>
          <TabsTrigger value="finished_device">Assemble Finished Machines</TabsTrigger>
        </TabsList>

        <TabsContent value={mode} className="space-y-4">
          {canExecute && (
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2">
                  <Factory className="h-4 w-4" />
                  {mode === "custom_module"
                    ? "New Custom Module Batch"
                    : "New Finished Machine Assembly"}
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                {(previewMut.isError || executeMut.isError) && (
                  <Alert variant="destructive">
                    {previewMut.error?.message || executeMut.error?.message}
                  </Alert>
                )}

                {lastCreatedBatch && (
                  <Alert variant="success">
                    <div className="space-y-1">
                      <div className="flex items-center gap-2 font-medium">
                        <CheckCircle2 className="h-4 w-4" />
                        Batch {lastCreatedBatch.batch_code} completed (
                        {formatNumber(lastCreatedBatch.output_quantity)} × {lastCreatedBatch.output_sku})
                      </div>
                      {lastCreatedBatch.output_serials.length > 0 && (
                        <div className="space-y-2 pt-1">
                          <div className="flex flex-wrap gap-1.5">
                            {lastCreatedBatch.output_serials.map((su) => (
                              <Link key={su.id} to={serialDetailUrl(su.serial_number)}>
                                <Badge variant="outline" className="font-mono hover:bg-accent">
                                  {su.serial_number}
                                </Badge>
                              </Link>
                            ))}
                          </div>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              setPrintLabels(
                                lastCreatedBatch.output_serials.map((su) => ({
                                  title: lastCreatedBatch.output_name,
                                  subtitle: `Batch ${lastCreatedBatch.batch_code}`,
                                  code: su.serial_number,
                                  sku: lastCreatedBatch.output_sku,
                                }))
                              )
                            }
                          >
                            <Printer className="h-3.5 w-3.5" />
                            Print Labels ({lastCreatedBatch.output_serials.length})
                          </Button>
                        </div>
                      )}
                    </div>
                  </Alert>
                )}

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
                  <div className="space-y-1.5 sm:col-span-2">
                    <Label>Output Item</Label>
                    <Select
                      value={outputItemId}
                      onChange={(e) => {
                        setOutputItemId(e.target.value);
                        setPreview(null);
                        setSelectedSerials({});
                      }}
                    >
                      <option value="">Select item to build...</option>
                      {(itemsQuery.data?.items ?? []).map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.sku} — {item.name}
                        </option>
                      ))}
                    </Select>
                  </div>

                  <div className="space-y-1.5">
                    <Label>Build Quantity</Label>
                    <Input
                      type="number"
                      min="1"
                      step="1"
                      value={quantity}
                      onChange={(e) => {
                        setQuantity(e.target.value);
                        setPreview(null);
                        setSelectedSerials({});
                      }}
                    />
                  </div>

                  <div className="space-y-1.5">
                    <Label>Location</Label>
                    <LocationSelectField
                      value={locationId}
                      onChange={(val) => {
                        setLocationId(val);
                        setPreview(null);
                      }}
                      locations={locationsQuery.data ?? []}
                      emptyLabel="Default (MAIN)"
                    />
                  </div>
                </div>

                <Button
                  type="button"
                  variant="outline"
                  disabled={!outputItemId || Number(quantity) <= 0 || previewMut.isPending}
                  onClick={() => previewMut.mutate()}
                >
                  {previewMut.isPending ? "Checking Stock..." : "Preview Requirements"}
                </Button>

                {preview && (
                  <div className="space-y-4 rounded-md border p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h3 className="text-sm font-semibold">
                          Preview: {preview.quantity} × {preview.output_sku} (BOM v{preview.bom_version})
                        </h3>
                        <p className="text-xs text-muted-foreground">
                          Location: {preview.location_code} • Est. Unit Cost:{" "}
                          <span className="font-mono font-medium text-foreground">
                            {formatCurrency(preview.estimated_unit_cost, symbol)}
                          </span>{" "}
                          • Total Build Cost:{" "}
                          <span className="font-mono font-medium text-foreground">
                            {formatCurrency(preview.estimated_total_cost, symbol)}
                          </span>
                        </p>
                      </div>
                      <Badge variant={preview.can_execute ? "success" : "destructive"}>
                        {preview.can_execute ? "Stock Ready" : "Shortage Detected"}
                      </Badge>
                    </div>

                    {preview.requirements.some((r) => r.is_serialized) && (
                      <div className="space-y-2 rounded-md border bg-muted/30 p-2.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <QrCode className="h-4 w-4 text-primary" />
                          <Input
                            className="h-8 max-w-sm flex-1 bg-background font-mono text-xs"
                            placeholder="Scan component/module serial number to attach..."
                            value={serialScanInput}
                            onChange={(e) => setSerialScanInput(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") {
                                e.preventDefault();
                                void handleSerialBarcodeAttach(serialScanInput);
                              }
                            }}
                          />
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-8 text-xs"
                            disabled={!serialScanInput.trim()}
                            onClick={() => void handleSerialBarcodeAttach(serialScanInput)}
                          >
                            Attach Serial
                          </Button>
                        </div>
                        {serialScanFeedback && (
                          <p
                            className={`text-xs ${
                              serialScanFeedback.kind === "success"
                                ? "text-emerald-700"
                                : "text-destructive"
                            }`}
                          >
                            {serialScanFeedback.text}
                          </p>
                        )}
                      </div>
                    )}

                    {preview.errors.length > 0 && (
                      <Alert variant="destructive">
                        <ul className="list-disc space-y-1 pl-4 text-xs">
                          {preview.errors.map((err, i) => (
                            <li key={i}>{err}</li>
                          ))}
                        </ul>
                      </Alert>
                    )}

                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>Required Item</TableHead>
                          <TableHead className="text-right">Per Unit</TableHead>
                          <TableHead className="text-right">Required</TableHead>
                          <TableHead className="text-right">Available Loose</TableHead>
                          <TableHead className="text-right">Remaining After</TableHead>
                          <TableHead className="text-right">Line Cost</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {preview.requirements.map((req) => (
                          <TableRow key={req.child_item_id}>
                            <TableCell>
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-medium">{req.child_name}</span>
                                <Badge variant="outline" className="text-[10px]">
                                  {formatItemType(req.child_item_type)}
                                </Badge>
                              </div>
                              <div className="font-mono text-xs text-muted-foreground">
                                {req.child_sku}
                              </div>
                              {req.is_serialized && req.available_serials.length > 0 && (
                                <div className="mt-2 space-y-1">
                                  <div className="text-xs font-medium text-muted-foreground">
                                    Serials: picked {(selectedSerials[req.child_item_id] ?? []).length} /{" "}
                                    {formatNumber(req.required_quantity)} (leave 0 picked for FIFO auto-pick):
                                  </div>
                                  <div className="flex flex-wrap gap-1">
                                    {req.available_serials.map((sn) => {
                                      const picked = (
                                        selectedSerials[req.child_item_id] ?? []
                                      ).includes(sn);
                                      return (
                                        <button
                                          key={sn}
                                          type="button"
                                          onClick={() =>
                                            toggleSerialSelection(
                                              req.child_item_id,
                                              sn,
                                              Number(req.required_quantity)
                                            )
                                          }
                                          className={`rounded border px-1.5 py-0.5 font-mono text-[11px] ${
                                            picked
                                              ? "border-primary bg-primary text-primary-foreground"
                                              : "border-border bg-card hover:bg-accent"
                                          }`}
                                        >
                                          {sn}
                                        </button>
                                      );
                                    })}
                                  </div>
                                </div>
                              )}
                            </TableCell>
                            <TableCell className="text-right font-mono">
                              {formatNumber(req.quantity_per_unit)}
                            </TableCell>
                            <TableCell className="text-right font-mono font-semibold">
                              {formatNumber(req.required_quantity)} {req.unit_of_measure}
                            </TableCell>
                            <TableCell className="text-right font-mono">
                              {formatNumber(req.available_loose_quantity)}
                            </TableCell>
                            <TableCell className="text-right font-mono">
                              {Number(req.shortage_quantity) > 0 ? (
                                <span className="inline-flex items-center gap-1 text-destructive">
                                  <AlertTriangle className="h-3.5 w-3.5" />
                                  Short {formatNumber(req.shortage_quantity)}
                                </span>
                              ) : (
                                formatNumber(req.remaining_after)
                              )}
                            </TableCell>
                            <TableCell className="text-right font-mono text-xs">
                              {formatCurrency(req.line_cost, symbol)}
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>

                    <div className="space-y-1.5">
                      <Label>Build Notes (optional)</Label>
                      <Textarea
                        placeholder="Operator notes, work order reference..."
                        value={notes}
                        onChange={(e) => setNotes(e.target.value)}
                      />
                    </div>

                    <div className="flex justify-end">
                      <Button
                        disabled={!preview.can_execute || executeMut.isPending}
                        onClick={() => executeMut.mutate()}
                      >
                        {executeMut.isPending
                          ? "Executing Build..."
                          : `Confirm & Build ${preview.quantity} Unit(s)`}
                      </Button>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader>
              <CardTitle>
                {mode === "custom_module"
                  ? "Custom Module Manufacturing History"
                  : "Finished Machine Assembly History"}
              </CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Batch Code</TableHead>
                    <TableHead>Output Item</TableHead>
                    <TableHead className="text-right">Qty</TableHead>
                    <TableHead className="text-right">Build Cost</TableHead>
                    <TableHead>Consumed Modules &amp; Components</TableHead>
                    <TableHead>Output Serials</TableHead>
                    <TableHead>Performed By</TableHead>
                    <TableHead>Timestamp</TableHead>
                    {canReverseBatch && <TableHead className="text-right">Action</TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(batchesQuery.data ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell
                        colSpan={canReverseBatch ? 9 : 8}
                        className="py-8 text-center text-muted-foreground"
                      >
                        No batches recorded yet.
                      </TableCell>
                    </TableRow>
                  ) : (
                    batchesQuery.data?.map((b) => (
                      <TableRow key={b.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          <div>{b.batch_code}</div>
                          {b.status === "reversed" && (
                            <Badge variant="destructive" className="mt-0.5 text-[10px]">
                              reversed
                            </Badge>
                          )}
                        </TableCell>
                        <TableCell>
                          <div className="font-medium">{b.output_name}</div>
                          <div className="font-mono text-xs text-muted-foreground">
                            {b.output_sku}
                          </div>
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {formatNumber(b.output_quantity)}
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          <div>{formatCurrency(b.total_cost, symbol)}</div>
                          {b.unit_cost !== null && (
                            <div className="text-[11px] text-muted-foreground">
                              {formatCurrency(b.unit_cost, symbol)}/u
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="text-xs text-muted-foreground">
                          <div>{summarizeConsumptions(b) || "—"}</div>
                          {b.consumptions.some((c) => Boolean(c.consumed_serial_number)) && (
                            <div className="mt-1 flex flex-wrap gap-1">
                              {b.consumptions
                                .filter((c) => Boolean(c.consumed_serial_number))
                                .map((c) => (
                                  <Link
                                    key={c.id}
                                    to={serialDetailUrl(c.consumed_serial_number!)}
                                  >
                                    <Badge
                                      variant="secondary"
                                      className="font-mono text-[10px] hover:bg-accent"
                                    >
                                      {c.consumed_serial_number}
                                    </Badge>
                                  </Link>
                                ))}
                            </div>
                          )}
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-wrap gap-1">
                            {b.output_serials.map((s) => (
                              <Link key={s.id} to={serialDetailUrl(s.serial_number)}>
                                <Badge variant="outline" className="font-mono text-[11px] hover:bg-accent">
                                  {s.serial_number}
                                </Badge>
                              </Link>
                            ))}
                            {b.output_serials.length === 0 && (
                              <span className="text-xs text-muted-foreground">Non-serialized</span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell className="text-xs">{b.performed_by_username}</TableCell>
                        <TableCell data-sort={b.created_at} className="text-xs text-muted-foreground">
                          {new Date(b.created_at).toLocaleString()}
                        </TableCell>
                        {canReverseBatch && (
                          <TableCell className="text-right">
                            {b.status === "completed" && (
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive hover:text-destructive"
                                onClick={() => {
                                  setReverseBatchErr(null);
                                  setReverseBatchTarget(b);
                                }}
                                title="Reverse batch & restore consumed parts"
                              >
                                <RotateCcw className="h-3.5 w-3.5" />
                                Reverse
                              </Button>
                            )}
                          </TableCell>
                        )}
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      <LabelPrintDialog
        open={Boolean(printLabels)}
        onOpenChange={(o) => !o && setPrintLabels(null)}
        labels={printLabels ?? []}
      />

      <ConfirmDeleteDialog
        open={Boolean(reverseBatchTarget)}
        onOpenChange={(o) => !o && setReverseBatchTarget(null)}
        title={`Reverse Batch — ${reverseBatchTarget?.batch_code ?? ""}`}
        description="Reverse this batch? Consumed components/modules and serials will be restored to stock, and output units deducted."
        confirmLabel="Reverse Batch"
        error={reverseBatchErr}
        isDeleting={reverseBatchMut.isPending}
        onConfirm={() => reverseBatchTarget && reverseBatchMut.mutate(reverseBatchTarget)}
      />
    </div>
  );
}
