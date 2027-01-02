import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, RotateCcw, Trash2, Undo2 } from "lucide-react";
import { useState } from "react";

import { BatchSummary, StockBatchChooser } from "@/components/common/BatchPicker";
import { BranchBadge } from "@/components/common/BranchBadge";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { PartyQuickAddSelect } from "@/components/common/QuickAddEntity";
import { UnitPicker } from "@/components/common/UnitPicker";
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
import { ApiError, apiRequest } from "@/lib/api";
import { chosenBody, chosenProblem, tracksBatches, type ChosenBatches } from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import { formatQuantity, lineFields, priceInUnit, type LineUnit } from "@/lib/units";
import type {
  ItemWithStock,
  Location,
  PaginatedResponse,
  PurchaseOrderDetail,
  PurchaseOrderSummary,
  PurchaseReturnOut,
  VendorBillSummary,
  VendorSummary,
} from "@/types/api";

interface ReturnLineDraft {
  item_id: string;
  quantity: string;
  return_unit_cost: string;
  /** Unit of the quantity and price. */
  unit: LineUnit;
  serials_csv: string;
  /** Delivery of the purchase order the goods came with; empty: the system finds it. */
  receipt_line_id: string;
  /** Null: the system chooses. */
  batches: ChosenBatches;
}

export function PurchaseReturnsPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canReturn = hasPermission("purchase_returns:write");
  // Credit price defaults to the billed / receipt cost server-side; only AP posters may override.
  const canOverridePrice = hasPermission("payables:post");

  const [createOpen, setCreateOpen] = useState(false);
  const [reverseTarget, setReverseTarget] = useState<PurchaseReturnOut | null>(null);
  const [reverseReason, setReverseReason] = useState("");

  const [vendorId, setVendorId] = useState("");
  const [poId, setPoId] = useState("");
  const [billId, setBillId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [returnDate, setReturnDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [reason, setReason] = useState("");
  const [lines, setLines] = useState<ReturnLineDraft[]>([]);

  const returnsQuery = useQuery({
    queryKey: ["payables", "purchase-returns"],
    queryFn: () => apiRequest<PurchaseReturnOut[]>("/payables/purchase-returns"),
  });

  const vendorsQuery = useQuery({
    queryKey: ["payables", "vendors"],
    queryFn: () => apiRequest<VendorSummary[]>("/payables/vendors"),
    enabled: createOpen,
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: createOpen,
  });

  const itemsQuery = useQuery({
    queryKey: ["items", "for-return"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
    enabled: createOpen,
  });

  const posQuery = useQuery({
    queryKey: ["purchase-orders"],
    queryFn: () => apiRequest<PurchaseOrderSummary[]>("/purchase-orders"),
    enabled: createOpen,
  });

  const billsQuery = useQuery({
    queryKey: ["payables", "bills", vendorId],
    queryFn: () =>
      apiRequest<VendorBillSummary[]>(
        `/payables/bills${vendorId ? `?vendor_id=${encodeURIComponent(vendorId)}` : ""}`
      ),
    enabled: createOpen && Boolean(vendorId),
  });

  const poQuery = useQuery({
    queryKey: ["purchase-order", poId],
    queryFn: () => apiRequest<PurchaseOrderDetail>(`/purchase-orders/${poId}`),
    enabled: createOpen && Boolean(poId),
  });
  /** Deliveries of the chosen purchase order from which the item can still go back. */
  const deliveriesOf = (itemId: string) =>
    (poId ? (poQuery.data?.receipts ?? []) : []).flatMap((r) =>
      r.lines
        .filter((l) => l.item_id === itemId && Number(l.quantity_returnable) > 0)
        .map((l) => ({ ...l, receipt_number: r.receipt_number, receipt_date: r.receipt_date }))
    );

  const physicalItems = (itemsQuery.data?.items ?? []).filter((i) => i.item_type !== "service");

  const openCreate = () => {
    setVendorId("");
    setPoId("");
    setBillId("");
    setLocationId(locationsQuery.data?.[0]?.id ?? "");
    setReturnDate(new Date().toISOString().slice(0, 10));
    setReason("");
    setLines([
      {
        item_id: physicalItems[0]?.id ?? "",
        quantity: "1",
        return_unit_cost: "",
        unit: null,
        serials_csv: "",
        receipt_line_id: "",
        batches: null,
      },
    ]);
    setCreateOpen(true);
  };

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["payables"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["items"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["movements"] });
    queryClient.invalidateQueries({ queryKey: ["serials"] });
    queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
    queryClient.invalidateQueries({ queryKey: ["purchase-order"] });
  };

  const createMut = useMutation<PurchaseReturnOut, ApiError>({
    mutationFn: () =>
      apiRequest<PurchaseReturnOut>("/payables/purchase-returns", {
        method: "POST",
        body: JSON.stringify({
          vendor_id: vendorId,
          purchase_order_id: poId || null,
          vendor_bill_id: billId || null,
          location_id: locationId || null,
          return_date: returnDate || null,
          reason: reason.trim(),
          lines: lines.map((l) => ({
            item_id: l.item_id,
            po_receipt_line_id: l.receipt_line_id || null,
            ...lineFields(
              {
                unit: l.unit,
                quantity: l.quantity,
                price: canOverridePrice && l.return_unit_cost ? l.return_unit_cost : null,
              },
              { quantity: "quantity", price: "unit_price", basePrice: "return_unit_cost" }
            ),
            serial_numbers: l.serials_csv
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean),
            batches: chosenBody(l.batches),
          })),
        }),
      }),
    onSuccess: () => {
      setCreateOpen(false);
      invalidateAll();
    },
  });

  const reverseMut = useMutation<PurchaseReturnOut, ApiError>({
    mutationFn: () =>
      apiRequest<PurchaseReturnOut>(`/payables/purchase-returns/${reverseTarget?.id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reason: reverseReason.trim() }),
      }),
    onSuccess: () => {
      setReverseTarget(null);
      setReverseReason("");
      invalidateAll();
    },
  });

  const returns = returnsQuery.data ?? [];
  const openBillsForVendor = (billsQuery.data ?? []).filter(
    (b) => (b.status === "posted" || b.status === "partially_paid") && Number(b.balance_due) > 0
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Undo2 className="h-5 w-5" />
            Purchase Returns
          </h1>
        </div>
        {canReturn && (
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" />
            New Purchase Return
          </Button>
        )}
      </div>

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Return #</TableHead>
                <TableHead>Date / Location</TableHead>
                <TableHead>Vendor / Linked Docs</TableHead>
                <TableHead>Items Returned</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Credit Total</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {returns.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                    No purchase returns recorded yet.
                  </TableCell>
                </TableRow>
              ) : (
                returns.map((ret) => (
                  <TableRow key={ret.id}>
                    <TableCell className="font-mono text-xs font-semibold">
                      {ret.return_number}
                      <BranchBadge code={ret.branch_code} />
                    </TableCell>
                    <TableCell className="text-xs">
                      <div className="font-mono">{ret.return_date}</div>
                      <Badge variant="outline">{ret.location_code}</Badge>
                    </TableCell>
                    <TableCell className="text-xs">
                      <div className="font-medium text-sm">{ret.vendor_name}</div>
                      <div className="font-mono text-muted-foreground">
                        {ret.po_number ? `PO: ${ret.po_number}` : ""}
                        {ret.bill_number ? ` • Bill: ${ret.bill_number}` : ""}
                      </div>
                    </TableCell>
                    <TableCell className="text-xs">
                      {ret.lines.map((ln) => (
                        <div key={ln.id}>
                          <span className="font-mono">{ln.item_sku}</span> x{" "}
                          {formatQuantity(ln.quantity, ln.unit_of_measure, ln.entry)} (
                          {ln.credit_target.toUpperCase()})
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
                    </TableCell>
                    <TableCell className="text-right">
                      {canReturn && ret.status === "posted" && (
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
        <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Record Purchase Return to Vendor</DialogTitle>
            <DialogDescription>
              Deducts warehouse stock, updates serial numbers to Returned to Vendor, and posts GL
              credit (Dr AP or GRNI / Cr Inventory).
            </DialogDescription>
          </DialogHeader>
          {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Vendor *</Label>
                <PartyQuickAddSelect
                  partyType="vendor"
                  value={vendorId}
                  onChange={(v) => {
                    setVendorId(v);
                    setBillId("");
                  }}
                >
                  <option value="">Select vendor...</option>
                  {(vendorsQuery.data ?? []).map((v) => (
                    <option key={v.recipient.id} value={v.recipient.id}>
                      {v.recipient.name}
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Warehouse Location *</Label>
                <Select
                  value={locationId}
                  onChange={(e) => {
                    setLocationId(e.target.value);
                    // Chosen batches belong to the stock of the old location.
                    setLines((all) => all.map((l) => ({ ...l, batches: null })));
                  }}
                >
                  {(locationsQuery.data ?? []).map((loc) => (
                    <option key={loc.id} value={loc.id}>
                      {loc.code} — {loc.name}
                    </option>
                  ))}
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Purchase Order (Optional)</Label>
                <Select
                  value={poId}
                  onChange={(e) => {
                    setPoId(e.target.value);
                    setLines((all) => all.map((l) => ({ ...l, receipt_line_id: "" })));
                  }}
                >
                  <option value="">None</option>
                  {(posQuery.data ?? [])
                    .filter((p) => !vendorId || p.vendor_id === vendorId)
                    .map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.po_number}
                      </option>
                    ))}
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Credit Open Vendor Bill (Optional)</Label>
                <Select value={billId} onChange={(e) => setBillId(e.target.value)}>
                  <option value="">Vendor Credit / Unlinked AP</option>
                  {openBillsForVendor.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.bill_number} (Due {formatCurrency(b.balance_due, symbol)})
                    </option>
                  ))}
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Return Date</Label>
                <Input
                  type="date"
                  value={returnDate}
                  onChange={(e) => setReturnDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Return Reason *</Label>
                <Input
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="Damaged in transit / defective batch..."
                />
              </div>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <Label>Items to Return</Label>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    setLines((prev) => [
                      ...prev,
                      {
                        item_id: physicalItems[0]?.id ?? "",
                        quantity: "1",
                        return_unit_cost: "",
                        unit: null,
                        serials_csv: "",
                        receipt_line_id: "",
                        batches: null,
                      },
                    ])
                  }
                >
                  <Plus className="h-3.5 w-3.5" />
                  Add Item
                </Button>
              </div>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Item *</TableHead>
                    <TableHead className="w-24 text-right">Qty</TableHead>
                    <TableHead className="w-32 text-right">Credit Price</TableHead>
                    <TableHead>Serial #s (comma-sep if serialized)</TableHead>
                    <TableHead className="w-10" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {lines.map((ln, idx) => (
                    <TableRow key={idx}>
                      <TableCell>
                        <Select
                          value={ln.item_id}
                          onChange={(e) => {
                            setLines((prev) =>
                              prev.map((x, i) =>
                                i === idx
                                  ? {
                                      ...x,
                                      item_id: e.target.value,
                                      unit: null,
                                      receipt_line_id: "",
                                      batches: null,
                                    }
                                  : x
                              )
                            );
                          }}
                        >
                          <option value="">Select SKU...</option>
                          {physicalItems.map((it) => (
                            <option key={it.id} value={it.id}>
                              {it.sku} — {it.name}
                            </option>
                          ))}
                        </Select>
                        {deliveriesOf(ln.item_id).length > 1 && (
                          <Select
                            className="mt-1 text-xs"
                            aria-label="Delivery the goods came with"
                            value={ln.receipt_line_id}
                            onChange={(e) =>
                              setLines((prev) =>
                                prev.map((x, i) =>
                                  i === idx ? { ...x, receipt_line_id: e.target.value } : x
                                )
                              )
                            }
                          >
                            <option value="">Delivery: find it automatically</option>
                            {deliveriesOf(ln.item_id).map((d) => (
                              <option key={d.id} value={d.id}>
                                {d.receipt_number} of {d.receipt_date}:{" "}
                                {formatNumber(d.quantity_returnable)} left
                              </option>
                            ))}
                          </Select>
                        )}
                        {tracksBatches(physicalItems.find((it) => it.id === ln.item_id)) && (
                          <StockBatchChooser
                            itemId={ln.item_id}
                            locationId={locationId}
                            expired="show"
                            automatic={
                              poId || billId
                                ? "Batch: from that delivery"
                                : "Batch: earliest expiry first, expired included"
                            }
                            chosen={ln.batches}
                            onChange={(batches) =>
                              setLines((prev) =>
                                prev.map((x, i) => (i === idx ? { ...x, batches } : x))
                              )
                            }
                            quantity={ln.quantity}
                            unit={ln.unit}
                            baseUnit={
                              physicalItems.find((it) => it.id === ln.item_id)?.unit_of_measure ?? ""
                            }
                          />
                        )}
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0.0001"
                          step="any"
                          className="text-right font-mono"
                          value={ln.quantity}
                          onChange={(e) =>
                            setLines((prev) =>
                              prev.map((x, i) =>
                                i === idx ? { ...x, quantity: e.target.value } : x
                              )
                            )
                          }
                        />
                        <UnitPicker
                          units={physicalItems.find((it) => it.id === ln.item_id)?.units}
                          baseUnit={
                            physicalItems.find((it) => it.id === ln.item_id)?.unit_of_measure ?? ""
                          }
                          value={ln.unit}
                          quantity={ln.quantity}
                          onChange={(unit) =>
                            setLines((prev) =>
                              prev.map((x, i) =>
                                i === idx
                                  ? {
                                      ...x,
                                      unit,
                                      batches: null,
                                      return_unit_cost: priceInUnit(
                                        x.return_unit_cost,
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
                        <Input
                          type="number"
                          min="0"
                          step="any"
                          className="text-right font-mono"
                          placeholder="Auto"
                          disabled={!canOverridePrice}
                          title={
                            canOverridePrice
                              ? "Leave blank to use the billed / receipt cost"
                              : "Uses the billed / receipt cost (override requires payables:post)"
                          }
                          value={ln.return_unit_cost}
                          onChange={(e) =>
                            setLines((prev) =>
                              prev.map((x, i) =>
                                i === idx ? { ...x, return_unit_cost: e.target.value } : x
                              )
                            )
                          }
                        />
                      </TableCell>
                      <TableCell>
                        <Input
                          className="font-mono text-xs"
                          placeholder="Optional SN-1, SN-2..."
                          value={ln.serials_csv}
                          onChange={(e) =>
                            setLines((prev) =>
                              prev.map((x, i) =>
                                i === idx ? { ...x, serials_csv: e.target.value } : x
                              )
                            )
                          }
                        />
                      </TableCell>
                      <TableCell>
                        {lines.length > 1 && (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => setLines((prev) => prev.filter((_, i) => i !== idx))}
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                !vendorId ||
                reason.trim().length < 3 ||
                lines.some(
                  (l) =>
                    !l.item_id ||
                    (Number(l.quantity) || 0) <= 0 ||
                    chosenProblem(l.batches, l.quantity) !== null
                ) ||
                createMut.isPending
              }
              onClick={() => createMut.mutate()}
            >
              {createMut.isPending ? "Returning..." : "Confirm Purchase Return"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(reverseTarget)} onOpenChange={(o) => !o && setReverseTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse Return — {reverseTarget?.return_number}</DialogTitle>
            <DialogDescription>
              Restores physical stock &amp; serials back into warehouse inventory and reverses
              associated GL / Bill credit entries.
            </DialogDescription>
          </DialogHeader>
          {reverseMut.isError && <Alert variant="destructive">{reverseMut.error.message}</Alert>}
          <Textarea
            placeholder="Reason for reversing purchase return..."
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
