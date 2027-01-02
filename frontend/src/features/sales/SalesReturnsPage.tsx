import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Banknote, CornerDownLeft, Minus, Plus, Printer, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";

import { BatchChooser, BatchSummary, StockBatchChooser } from "@/components/common/BatchPicker";
import { BranchBadge } from "@/components/common/BranchBadge";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import { LocationQuickAddSelect } from "@/components/common/QuickAddEntity";
import { UnitPicker, useItemUnits } from "@/components/common/UnitPicker";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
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
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { PrintDialog } from "@/features/prints/PrintDialog";
import { RefundDialog, ReverseRefundDialog } from "@/features/sales/RefundDialogs";
import { ApiError, apiRequest } from "@/lib/api";
import { chosenBody, chosenProblem, type ChosenBatches } from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import { businessToday } from "@/lib/prices";
import {
  entryUnit,
  formatQuantity,
  lineFields,
  maxInUnit,
  priceInUnit,
  type LineUnit,
  quantityText,
} from "@/lib/units";
import type {
  BatchQuantity,
  CustomerRefund,
  CustomerSummary,
  Location,
  PaginatedResponse,
  SalesInvoiceDetail,
  SalesInvoiceSummary,
  SalesReturnOut,
} from "@/types/api";

interface SalesReturnRowDraft {
  sales_invoice_line_id: string;
  item_sku: string;
  item_name: string;
  item_id: string;
  base_unit: string;
  is_serialized: boolean;
  tracks_batches: boolean;
  /** What of the sale can still come back; empty for a sale from before batch tracking. */
  batches_returnable: BatchQuantity[];
  batches: ChosenBatches;
  /** Base units. */
  max_qty: number;
  /** Quantity and price in `unit`. */
  qty: string;
  /** Empty: credit what was invoiced. */
  return_unit_price: string;
  /** What was charged per base unit, after discount; shown only. */
  net_unit_price: number;
  unit: LineUnit;
  condition: "good_condition" | "damaged" | "defective";
  serials_csv: string;
  shipped_serials: string[];
}

export function SalesReturnsPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canReturn = hasPermission("sales_returns:write");
  const canPrint = hasPermission("sales:print");
  const [printTarget, setPrintTarget] = useState<SalesReturnOut | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [reverseTarget, setReverseTarget] = useState<SalesReturnOut | null>(null);
  const [refundTarget, setRefundTarget] = useState<SalesReturnOut | null>(null);
  const [undoRefund, setUndoRefund] = useState<CustomerRefund | null>(null);
  const [reverseReason, setReverseReason] = useState("");

  const [customerId, setCustomerId] = useState("");
  const [invoiceId, setInvoiceId] = useState("");
  const [typedInvoice, setTypedInvoice] = useState("");
  const [invoiceSearch, setInvoiceSearch] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setInvoiceSearch(typedInvoice.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [typedInvoice]);
  const [locationId, setLocationId] = useState("");
  const [returnDate, setReturnDate] = useState(businessToday);
  const [reason, setReason] = useState("");
  const [rows, setRows] = useState<SalesReturnRowDraft[]>([]);

  const returnsQuery = useQuery({
    queryKey: ["sales", "returns"],
    queryFn: () => apiRequest<SalesReturnOut[]>("/sales/returns"),
  });

  const customersQuery = useQuery({
    queryKey: ["sales", "customers"],
    queryFn: () => apiRequest<CustomerSummary[]>("/sales/customers"),
    enabled: createOpen,
  });

  const invoicesQuery = useQuery({
    queryKey: ["sales", "invoices", "of-customer", customerId, invoiceSearch],
    queryFn: () =>
      apiRequest<PaginatedResponse<SalesInvoiceSummary>>(
        `/sales/invoices/page?${new URLSearchParams({
          customer_id: customerId,
          search: invoiceSearch,
          page_size: "200",
        }).toString()}`
      ),
    enabled: createOpen && Boolean(customerId),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: createOpen,
  });

  const loadInvoiceLines = async (id: string) => {
    setInvoiceId(id);
    if (!id) {
      setRows([]);
      return;
    }
    const detail = await apiRequest<SalesInvoiceDetail>(`/sales/invoices/${id}`);
    setLocationId(detail.location_id);
    setRows(
      detail.lines
        .filter((ln) => Number(ln.quantity_returnable) > 0)
        .map((ln) => ({
          sales_invoice_line_id: ln.id,
          item_sku: ln.item_sku,
          item_name: ln.item_name,
          item_id: ln.item_id,
          base_unit: ln.unit_of_measure,
          is_serialized: ln.is_serialized,
          tracks_batches: ln.tracks_batches,
          batches_returnable: ln.batches_returnable,
          batches: null,
          max_qty: Number(ln.quantity_returnable),
          qty: "0",
          return_unit_price: "",
          net_unit_price: Number(ln.line_total) / Number(ln.quantity),
          unit: entryUnit(ln.entry),
          condition: "good_condition",
          serials_csv: "",
          shipped_serials: ln.serial_numbers,
        }))
    );
  };

  const itemUnits = useItemUnits(
    rows.map((r) => r.item_id),
    createOpen
  );

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["sales"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["items"] });
    queryClient.invalidateQueries({ queryKey: ["movements"] });
    queryClient.invalidateQueries({ queryKey: ["serials"] });
    queryClient.invalidateQueries({ queryKey: ["cash"] });
    queryClient.invalidateQueries({ queryKey: ["banking"] });
  };

  const createMut = useMutation<SalesReturnOut, ApiError>({
    mutationFn: () =>
      apiRequest<SalesReturnOut>("/sales/returns", {
        method: "POST",
        body: JSON.stringify({
          customer_id: customerId,
          sales_invoice_id: invoiceId,
          location_id: locationId || null,
          return_date: returnDate || null,
          reason: reason.trim(),
          lines: rows
            .filter((r) => (Number(r.qty) || 0) > 0)
            .map((r) => ({
              sales_invoice_line_id: r.sales_invoice_line_id,
              ...lineFields(
                { unit: r.unit, quantity: r.qty, price: r.return_unit_price || null },
                { quantity: "quantity", price: "unit_price", basePrice: "return_unit_price" }
              ),
              condition: r.condition,
              serial_numbers: r.serials_csv
                .split(",")
                .map((s) => s.trim())
                .filter(Boolean),
              batches: chosenBody(r.batches),
            })),
        }),
      }),
    onSuccess: () => {
      setCreateOpen(false);
      invalidateAll();
    },
  });

  const reverseMut = useMutation<SalesReturnOut, ApiError>({
    mutationFn: () =>
      apiRequest<SalesReturnOut>(`/sales/returns/${reverseTarget?.id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reason: reverseReason.trim() }),
      }),
    onSuccess: () => {
      setReverseTarget(null);
      setReverseReason("");
      invalidateAll();
    },
  });

  const batchProps = (index: number) => {
    const row = rows[index];
    return {
      chosen: row.batches,
      onChange: (batches: ChosenBatches) =>
        setRows((all) => all.map((r, i) => (i === index ? { ...r, batches } : r))),
      quantity: row.qty,
      unit: row.unit,
      baseUnit: row.base_unit,
    };
  };
  const batchProblem = rows.some(
    (r) => Number(r.qty) > 0 && chosenProblem(r.batches, r.qty) !== null
  );

  const eligibleInvoices = (invoicesQuery.data?.items ?? []).filter(
    (inv) => inv.status === "posted" || inv.status === "partially_paid" || inv.status === "paid"
  );
  const returns = returnsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <CornerDownLeft className="h-5 w-5" />
            Sales Returns &amp; Credit Memos
          </h1>
        </div>
        {canReturn && (
          <Button
            onClick={() => {
              setCustomerId("");
              setTypedInvoice("");
              setInvoiceId("");
              setReason("");
              setRows([]);
              setCreateOpen(true);
            }}
          >
            <Plus className="h-4 w-4" />
            New Sales Return
          </Button>
        )}
      </div>

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Return #</TableHead>
                <TableHead>Customer / Invoice</TableHead>
                <TableHead>Date / Location</TableHead>
                <TableHead>Returned Items &amp; Condition</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Credit Total</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {returns.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                    No sales returns recorded yet.
                  </TableCell>
                </TableRow>
              ) : (
                returns.map((ret) => (
                  <TableRow key={ret.id}>
                    <TableCell className="font-mono text-xs font-semibold">
                      {ret.return_number}
                      <BranchBadge code={ret.branch_code} />
                    </TableCell>
                    <TableCell>
                      <div className="font-medium">{ret.customer_name}</div>
                      <div className="font-mono text-xs text-muted-foreground">
                        {ret.invoice_number}
                      </div>
                      {ret.exchange_invoice_number && (
                        <div className="text-xs text-muted-foreground">
                          Exchange for{" "}
                          <span className="font-mono">{ret.exchange_invoice_number}</span>
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-xs">
                      <div className="font-mono">{ret.return_date}</div>
                      <Badge variant="outline">{ret.location_code}</Badge>
                    </TableCell>
                    <TableCell className="text-xs">
                      {ret.lines.map((ln) => (
                        <div key={ln.id}>
                          <span className="font-mono">{ln.item_sku}</span> x{" "}
                          {formatQuantity(ln.quantity, ln.unit_of_measure, ln.entry)} —{" "}
                          <span className="capitalize">{ln.condition.replace(/_/g, " ")}</span>
                          {ln.serial_numbers.length > 0 && (
                            <span className="text-muted-foreground">
                              {" "}
                              [{ln.serial_numbers.join(", ")}]
                            </span>
                          )}
                          <BatchSummary batches={ln.batches} unit={ln.unit_of_measure} />
                        </div>
                      ))}
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={ret.status === "reversed" ? "destructive" : "default"}
                        className="capitalize"
                      >
                        {ret.status}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-right font-mono font-semibold">
                      {formatCurrency(ret.total_amount, symbol)}
                      <div className="space-y-0.5 text-xs font-normal text-muted-foreground">
                        {ret.refunds.map((r) => (
                          <div key={r.id}>
                            <span className={r.status === "reversed" ? "line-through" : ""}>
                              {r.payment_mode_name} {formatCurrency(r.amount, symbol)}
                            </span>
                            {canReturn && r.status === "posted" && (
                              <button
                                type="button"
                                className="ml-1 underline hover:text-foreground"
                                aria-label={`Undo refund ${r.refund_number}`}
                                onClick={() => setUndoRefund(r)}
                              >
                                Undo
                              </button>
                            )}
                          </div>
                        ))}
                        {ret.status === "posted" && Number(ret.credit_left) > 0 && (
                          <div className="text-foreground">
                            Credit left {formatCurrency(ret.credit_left, symbol)}
                          </div>
                        )}
                      </div>
                    </TableCell>
                    <TableCell className="text-right">
                      {canPrint && (
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label={`Print ${ret.return_number}`}
                          onClick={() => setPrintTarget(ret)}
                        >
                          <Printer className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      {canReturn && ret.status === "posted" && Number(ret.credit_left) > 0 && (
                        <Button size="sm" variant="ghost" onClick={() => setRefundTarget(ret)}>
                          <Banknote className="h-3.5 w-3.5" />
                          Give money back
                        </Button>
                      )}
                      {canReturn && ret.status === "posted" && Number(ret.credit_used) === 0 && (
                        <Button
                          size="sm"
                          variant="ghost"
                          className="text-destructive"
                          onClick={() => {
                            setReverseTarget(ret);
                            setReverseReason("");
                          }}
                        >
                          <RotateCcw className="h-3.5 w-3.5" />
                          Reverse
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Record Sales Return / Credit Memo</DialogTitle>
            <DialogDescription>
              Use +/- buttons to choose return quantities from a posted Invoice.
            </DialogDescription>
          </DialogHeader>
          {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
              <div className="space-y-1">
                <Label>Customer *</Label>
                <Select
                  value={customerId}
                  onChange={(e) => {
                    setCustomerId(e.target.value);
                    setTypedInvoice("");
                    setInvoiceId("");
                    setRows([]);
                  }}
                >
                  <option value="">Select customer...</option>
                  {(customersQuery.data ?? []).map((c) => (
                    <option key={c.recipient.id} value={c.recipient.id}>
                      {c.recipient.name}
                    </option>
                  ))}
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Posted Invoice *</Label>
                {(invoiceSearch || (invoicesQuery.data?.total ?? 0) > 20) && (
                  <Input
                    aria-label="Find the invoice number"
                    placeholder="Find the invoice number..."
                    maxLength={48}
                    value={typedInvoice}
                    onChange={(e) => {
                      setTypedInvoice(e.target.value);
                      setInvoiceId("");
                      setRows([]);
                    }}
                  />
                )}
                <Select value={invoiceId} onChange={(e) => void loadInvoiceLines(e.target.value)}>
                  <option value="">Select invoice...</option>
                  {eligibleInvoices.map((inv) => (
                    <option key={inv.id} value={inv.id}>
                      {inv.invoice_number} ({formatCurrency(inv.total, symbol)})
                    </option>
                  ))}
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Restock Warehouse</Label>
                <LocationQuickAddSelect
                  value={locationId}
                  onChange={(v) => {
                    setLocationId(v);
                    // For a sale from before tracking the choice came from the old location.
                    setRows((all) =>
                      all.map((r) => (r.batches_returnable.length ? r : { ...r, batches: null }))
                    );
                  }}
                >
                  {(locationsQuery.data ?? []).map((loc) => (
                    <option key={loc.id} value={loc.id}>
                      {loc.code} — {loc.name}
                    </option>
                  ))}
                </LocationQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Return Date</Label>
                <Input
                  type="date"
                  value={returnDate}
                  onChange={(e) => setReturnDate(e.target.value)}
                />
              </div>
            </div>

            <div className="space-y-1">
              <Label>Return Reason *</Label>
              <Input
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Customer returned unused item / defective screen..."
              />
            </div>

            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Invoice Line</TableHead>
                  <TableHead className="w-36 text-center">Return Qty (-/+)</TableHead>
                  <TableHead className="w-44">Condition</TableHead>
                  <TableHead className="w-28 text-right">Credit Price</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={4} className="py-6 text-center text-xs text-muted-foreground">
                      Select a Customer and Posted Invoice above to load returnable items.
                    </TableCell>
                  </TableRow>
                ) : (
                  rows.map((r, i) => (
                    <TableRow key={r.sales_invoice_line_id}>
                      <TableCell className="space-y-1 text-xs">
                        <div className="font-medium">
                          <span className="font-mono">{r.item_sku}</span> — {r.item_name} (Max:{" "}
                          {r.max_qty})
                        </div>
                        {r.tracks_batches &&
                          Number(r.qty) > 0 &&
                          (r.batches_returnable.length > 0 ? (
                            <BatchChooser
                              options={r.batches_returnable}
                              automatic="Batch: as sold"
                              {...batchProps(i)}
                            />
                          ) : (
                            <StockBatchChooser
                              itemId={r.item_id}
                              locationId={locationId}
                              expired="show"
                              automatic="Batch: older stock without a batch number"
                              {...batchProps(i)}
                            />
                          ))}
                        {r.is_serialized && (
                          <Input
                            className="h-7 font-mono text-xs"
                            placeholder={`Serials (${r.shipped_serials.join(", ")})`}
                            value={r.serials_csv}
                            onChange={(e) =>
                              setRows((prev) =>
                                prev.map((x, idx) =>
                                  idx === i ? { ...x, serials_csv: e.target.value } : x
                                )
                              )
                            }
                          />
                        )}
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center justify-center gap-1">
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-8 w-8 px-0"
                            onClick={() =>
                              setRows((prev) =>
                                prev.map((x, idx) =>
                                  idx === i
                                    ? {
                                        ...x,
                                        qty: quantityText(Math.max(0, (Number(x.qty) || 0) - 1)),
                                      }
                                    : x
                                )
                              )
                            }
                          >
                            <Minus className="h-3.5 w-3.5" />
                          </Button>
                          <Input
                            type="number"
                            min="0"
                            max={maxInUnit(r.max_qty, r.unit)}
                            step="any"
                            className="h-8 w-16 px-1 text-center font-mono text-xs"
                            value={r.qty}
                            onChange={(e) =>
                              setRows((prev) =>
                                prev.map((x, idx) => (idx === i ? { ...x, qty: e.target.value } : x))
                              )
                            }
                          />
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-8 w-8 px-0"
                            onClick={() =>
                              setRows((prev) =>
                                prev.map((x, idx) =>
                                  idx === i
                                    ? {
                                        ...x,
                                        qty: quantityText(
                                          Math.min(
                                            maxInUnit(x.max_qty, x.unit),
                                            (Number(x.qty) || 0) + 1
                                          )
                                        ),
                                      }
                                    : x
                                )
                              )
                            }
                          >
                            <Plus className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                        <UnitPicker
                          units={itemUnits.get(r.item_id)}
                          baseUnit={r.base_unit}
                          value={r.unit}
                          quantity={r.qty}
                          onChange={(unit) =>
                            setRows((prev) =>
                              prev.map((x, idx) =>
                                idx === i
                                  ? {
                                      ...x,
                                      unit,
                                      batches: null,
                                      return_unit_price: priceInUnit(
                                        x.return_unit_price,
                                        x.unit,
                                        unit
                                      ),
                                    }
                                  : x
                              )
                            )
                          }
                        />
                      </TableCell>
                      <TableCell>
                        <Select
                          value={r.condition}
                          onChange={(e) =>
                            setRows((prev) =>
                              prev.map((x, idx) =>
                                idx === i
                                  ? {
                                      ...x,
                                      condition: e.target.value as SalesReturnRowDraft["condition"],
                                    }
                                  : x
                              )
                            )
                          }
                        >
                          <option value="good_condition">Good (Restock)</option>
                          <option value="damaged">Damaged (Shrinkage)</option>
                          <option value="defective">Defective (Shrinkage)</option>
                        </Select>
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0"
                          step="any"
                          className="text-right font-mono text-xs"
                          placeholder={(
                            r.net_unit_price * Number(r.unit?.unit_factor ?? 1)
                          ).toFixed(2)}
                          title="Leave empty to credit exactly what was invoiced"
                          value={r.return_unit_price}
                          onChange={(e) =>
                            setRows((prev) =>
                              prev.map((x, idx) =>
                                idx === i ? { ...x, return_unit_price: e.target.value } : x
                              )
                            )
                          }
                        />
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                !customerId ||
                !invoiceId ||
                reason.trim().length < 3 ||
                rows.every((r) => (Number(r.qty) || 0) <= 0) ||
                batchProblem ||
                createMut.isPending
              }
              onClick={() => createMut.mutate()}
            >
              {createMut.isPending ? "Processing..." : "Confirm Sales Return"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {refundTarget && (
        <RefundDialog
          target={refundTarget}
          onClose={() => setRefundTarget(null)}
          onDone={() => {
            setRefundTarget(null);
            invalidateAll();
          }}
        />
      )}
      {undoRefund && (
        <ReverseRefundDialog
          refund={undoRefund}
          onClose={() => setUndoRefund(null)}
          onDone={() => {
            setUndoRefund(null);
            invalidateAll();
          }}
        />
      )}

      {printTarget && (
        <PrintDialog
          kind="return"
          id={printTarget.id}
          title={printTarget.return_number}
          startWith="a4"
          onClose={() => setPrintTarget(null)}
        />
      )}
      <Dialog open={Boolean(reverseTarget)} onOpenChange={(o) => !o && setReverseTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse Sales Return — {reverseTarget?.return_number}</DialogTitle>
            <DialogDescription>
              Reverses stock restoration, serial statuses, AR credit, and GL journals.
            </DialogDescription>
          </DialogHeader>
          {reverseMut.isError && <Alert variant="destructive">{reverseMut.error.message}</Alert>}
          <Textarea
            placeholder="Reason for reversal..."
            value={reverseReason}
            onChange={(e) => setReverseReason(e.target.value)}
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setReverseTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={reverseReason.trim().length < 3 || reverseMut.isPending}
              onClick={() => reverseMut.mutate()}
            >
              Confirm Reversal
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
