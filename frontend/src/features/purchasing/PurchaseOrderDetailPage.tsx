import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownToLine,
  ArrowLeft,
  CheckCircle2,
  FilePlus2,
  Printer,
  Trash2,
  XCircle,
} from "lucide-react";
import { Fragment, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { BatchEntry, BatchSummary } from "@/components/common/BatchPicker";
import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { LocationSelectField } from "@/components/common/QuickAddSelects";
import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import { SerialInputList } from "@/components/common/SerialInputList";
import { formatCurrency, formatItemType, formatNumber } from "@/components/common/StockStatusBadge";
import { UnitPicker, useItemUnits } from "@/components/common/UnitPicker";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { COSTS_PERMISSION } from "@/lib/costs";
import { PoAdvancesCard } from "@/features/purchasing/PoAdvancesCard";
import { PurchaseOrderPrintDialog } from "@/features/purchasing/PurchaseOrderPrintDialog";
import { poStatusVariant } from "@/features/purchasing/PurchaseOrdersListPage";
import { ApiError, apiRequest } from "@/lib/api";
import {
  newTypedBatch,
  tracksBatches,
  typedBody,
  typedProblem,
  type TypedBatch,
} from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import {
  addScan,
  exactBase,
  exceeds,
  scannedQuantity,
  scanProblem,
  scanText,
  useScan,
  type ScanMessage,
} from "@/lib/scan";
import {
  baseQuantity,
  entryUnit,
  formatQuantity,
  lineFields,
  priceInUnit,
  quantityInUnit,
  typedPrice,
  type LineUnit,
  unitKey,
} from "@/lib/units";
import type {
  BarcodeResolveResponse,
  Location,
  PurchaseOrderDetail,
} from "@/types/api";

interface ReceiveRowState {
  po_item_id: string;
  item_id: string;
  sku: string;
  name: string;
  unit_of_measure: string;
  whole_units_only: boolean;
  is_serialized: boolean;
  track_batch: boolean;
  track_expiry: boolean;
  batches: TypedBatch[];
  /** Base units. */
  remaining: number;
  /** Quantity and cost in `unit`. */
  qty: string;
  unit_cost: string;
  unit: LineUnit;
  serial_numbers: string[];
}

/** Same row in the base unit; scans and serial numbers count single pieces. */
function inBaseUnit(row: ReceiveRowState): ReceiveRowState {
  if (!row.unit) return row;
  return {
    ...row,
    unit: null,
    qty: String(baseQuantity(row.qty, row.unit)),
    unit_cost: priceInUnit(row.unit_cost, row.unit, null),
  };
}

function fillRemaining(row: ReceiveRowState): ReceiveRowState {
  const qty = quantityInUnit(row.remaining, row.unit);
  return qty === null ? { ...inBaseUnit(row), qty: String(row.remaining) } : { ...row, qty };
}

export function PurchaseOrderDetailPage() {
  const { poId } = useParams<{ poId: string }>();
  const navigate = useNavigate();
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const [printOpen, setPrintOpen] = useState(false);
  const [receiveOpen, setReceiveOpen] = useState(false);
  // After goods are received: offer to record the vendor's bill for them.
  const [billPrompt, setBillPrompt] = useState<{
    receiptNumber: string;
    invoiceRef: string;
  } | null>(null);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteErr, setDeleteErr] = useState<string | null>(null);
  const [cancelReason, setCancelReason] = useState("");

  const [recvLocationId, setRecvLocationId] = useState("");
  const [receiptDate, setReceiptDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [invoiceRef, setInvoiceRef] = useState("");
  const [recvNotes, setRecvNotes] = useState("");
  const [allowOverReceive, setAllowOverReceive] = useState(false);
  const [overReceiveReason, setOverReceiveReason] = useState("");
  const [recvRows, setRecvRows] = useState<ReceiveRowState[]>([]);

  const poQuery = useQuery({
    queryKey: ["purchase-order", poId],
    queryFn: () => apiRequest<PurchaseOrderDetail>(`/purchase-orders/${poId}`),
    enabled: Boolean(poId),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: receiveOpen,
  });

  const itemUnits = useItemUnits(
    (poQuery.data?.items ?? []).map((pi) => pi.item_id),
    receiveOpen
  );

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["purchase-order", poId] });
    queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
    queryClient.invalidateQueries({ queryKey: ["items"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["movements"] });
    queryClient.invalidateQueries({ queryKey: ["serials"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["payables"] });
    queryClient.invalidateQueries({ queryKey: ["banking"] });
  };

  const submitMut = useMutation<PurchaseOrderDetail, ApiError>({
    mutationFn: () =>
      apiRequest<PurchaseOrderDetail>(`/purchase-orders/${poId}/submit`, {
        method: "POST",
      }),
    onSuccess: invalidateAll,
  });

  const cancelMut = useMutation<PurchaseOrderDetail, ApiError>({
    mutationFn: () =>
      apiRequest<PurchaseOrderDetail>(`/purchase-orders/${poId}/cancel`, {
        method: "POST",
        body: JSON.stringify({ reason: cancelReason.trim() || null }),
      }),
    onSuccess: () => {
      setCancelOpen(false);
      invalidateAll();
    },
  });

  const deleteMut = useMutation<void, ApiError>({
    mutationFn: () => apiRequest(`/purchase-orders/${poId}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteOpen(false);
      invalidateAll();
      navigate("/purchase-orders");
    },
    onError: (err) => setDeleteErr(err.message),
  });

  const receiveMut = useMutation<PurchaseOrderDetail, ApiError>({
    mutationFn: () =>
      apiRequest<PurchaseOrderDetail>(`/purchase-orders/${poId}/receive`, {
        method: "POST",
        body: JSON.stringify({
          location_id: recvLocationId || null,
          receipt_date: receiptDate || null,
          supplier_invoice_ref: invoiceRef.trim() || null,
          notes: recvNotes.trim() || null,
          allow_over_receive: allowOverReceive,
          over_receive_reason: allowOverReceive ? overReceiveReason.trim() || null : null,
          lines: recvRows
            .filter((r) => Number(r.qty) > 0)
            .map((r) => ({
              po_item_id: r.po_item_id,
              ...lineFields(
                { unit: r.unit, quantity: r.qty, price: r.unit_cost || null },
                { quantity: "quantity_received", price: "unit_cost" }
              ),
              serial_numbers: r.is_serialized ? r.serial_numbers : [],
              batches: typedBody(r.batches, r, r.qty),
            })),
        }),
      }),
    onSuccess: (updated) => {
      setReceiveOpen(false);
      invalidateAll();
      if (updated.vendor_id && hasPermission("payables:write")) {
        const before = new Set((poQuery.data?.receipts ?? []).map((r) => r.id));
        const fresh = updated.receipts.find((r) => !before.has(r.id));
        setBillPrompt({
          receiptNumber: fresh?.receipt_number ?? "",
          invoiceRef: invoiceRef.trim(),
        });
      }
    },
  });

  const onScan = (res: BarcodeResolveResponse, code: string): ScanMessage => {
    const problem = scanProblem(res, code);
    const item = res.item;
    if (problem || !item) return { kind: "destructive", text: problem ?? `${code} is not an item` };
    const base = item.unit_of_measure;
    const scanned = scannedQuantity(res);
    // The same item can be ordered in pieces and in cartons: the row of the scanned unit first.
    const inScanUnit = (r: ReceiveRowState) => unitKey(r.unit) === unitKey(scanned.unit);
    const rows = recvRows
      .filter((r) => r.item_id === item.id)
      .sort((a, b) => Number(inScanUnit(b)) - Number(inScanUnit(a)));
    if (rows.length === 0) {
      return { kind: "destructive", text: `${item.sku} is not on this order` };
    }
    if (res.unit && !res.unit.is_active && !rows.some(inScanUnit)) {
      return { kind: "destructive", text: res.message ?? "This unit is switched off" };
    }
    let refused = "";
    for (const row of rows) {
      const next = addScan({ quantity: row.qty, unit: row.unit }, scanned, Boolean(row.unit_cost));
      if (!next) {
        refused ||= `${item.sku}: ${scanText(scanned, item)} does not fit a line in ${
          row.unit?.unit_code ?? base
        }. Change the unit of the line first.`;
      } else if (!allowOverReceive && exceeds(next, row.remaining)) {
        refused ||= `${item.sku}: not added. Only ${formatNumber(row.remaining)} ${base} remain on the order, ${
          exactBase({ quantity: row.qty, unit: row.unit }) ?? row.qty
        } ${base} are entered.`;
      } else {
        setRecvRows((prev) =>
          prev.map((r) =>
            r.po_item_id === row.po_item_id ? { ...r, qty: next.quantity, unit: next.unit } : r
          )
        );
        return {
          kind: "success",
          text: `${item.sku}: ${scanText(scanned, item)}. Receiving ${
            exactBase(next) ?? next.quantity
          } of ${formatNumber(row.remaining)} ${base}.`,
        };
      }
    }
    return { kind: "destructive", text: refused };
  };
  const scan = useScan({ onScan, isSaving: () => receiveMut.isPending });

  if (poQuery.isLoading) {
    return <div className="text-sm text-muted-foreground">Loading purchase order...</div>;
  }
  if (poQuery.isError || !poQuery.data) {
    return (
      <Alert variant="destructive">
        {poQuery.error?.message ?? "Unable to load purchase order."}
      </Alert>
    );
  }

  const po = poQuery.data;
  const canWrite = hasPermission("purchase_orders:write");
  const canReceive = hasPermission("purchase_orders:receive");
  const canOverReceive = hasPermission("purchase_orders:over_receive");
  const canCreateBill = hasPermission("payables:write");
  const canSeeCosts = hasPermission(COSTS_PERMISSION);

  const batchProblem = recvRows.reduce<string | null>((found, r) => {
    const problem = found === null ? typedProblem(r.batches, r, r.qty) : null;
    return problem === null ? found : `${r.sku}: ${problem}`;
  }, null);

  const openReceiveDialog = () => {
    setRecvLocationId(po.destination_location_id);
    setReceiptDate(new Date().toISOString().slice(0, 10));
    setInvoiceRef("");
    setRecvNotes("");
    setAllowOverReceive(false);
    setOverReceiveReason("");
    scan.reset();
    setRecvRows(
      po.items.map((pi) => ({
        po_item_id: pi.id,
        item_id: pi.item_id,
        sku: pi.item_sku,
        name: pi.item_name,
        unit_of_measure: pi.unit_of_measure,
        whole_units_only: pi.whole_units_only,
        is_serialized: pi.is_serialized,
        track_batch: pi.track_batch,
        track_expiry: pi.track_expiry,
        batches: [newTypedBatch()],
        remaining: Number(pi.quantity_remaining),
        qty: "0",
        unit_cost: typedPrice(pi.unit_cost, pi.entry) ?? "",
        unit: entryUnit(pi.entry),
        serial_numbers: [],
      }))
    );
    setReceiveOpen(true);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <Link
            to="/purchase-orders"
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Back to Purchase Orders
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-mono text-xl font-semibold tracking-tight">{po.po_number}</h1>
            <Badge variant={poStatusVariant(po.status)} className="capitalize">
              {po.status.replace(/_/g, " ")}
            </Badge>
          </div>
          <p className="text-sm text-muted-foreground">
            Supplier: <span className="font-medium text-foreground">{po.supplier_name}</span> •
            Destination: <span className="font-mono">{po.destination_location_code}</span>
          </p>
        </div>

        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => setPrintOpen(true)}>
            <Printer className="h-3.5 w-3.5" />
            Print PO
          </Button>
          {canWrite && po.status === "draft" && (
            <Button size="sm" disabled={submitMut.isPending} onClick={() => submitMut.mutate()}>
              <CheckCircle2 className="h-3.5 w-3.5" />
              Place Order
            </Button>
          )}
          {canReceive && (po.status === "ordered" || po.status === "partially_received") && (
            <Button size="sm" onClick={openReceiveDialog}>
              <ArrowDownToLine className="h-3.5 w-3.5" />
              Receive Goods
            </Button>
          )}
          {canCreateBill &&
            po.vendor_id &&
            (po.status === "ordered" ||
              po.status === "partially_received" ||
              po.status === "received") && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => navigate(`/bills?poId=${po.id}&vendorId=${po.vendor_id}`)}
              >
                <FilePlus2 className="h-3.5 w-3.5" />
                Create Vendor Bill
              </Button>
            )}
          {canWrite &&
            (po.status === "draft" ||
              po.status === "ordered" ||
              po.status === "partially_received") && (
              <Button variant="destructive" size="sm" onClick={() => setCancelOpen(true)}>
                <XCircle className="h-3.5 w-3.5" />
                Cancel PO
              </Button>
            )}
          {canWrite && po.status === "draft" && (
            <Button
              variant="outline"
              size="sm"
              className="border-destructive text-destructive hover:bg-destructive/10"
              onClick={() => {
                setDeleteErr(null);
                setDeleteOpen(true);
              }}
            >
              <Trash2 className="h-3.5 w-3.5" />
              Delete Draft
            </Button>
          )}
        </div>
      </div>

      {submitMut.isError && <Alert variant="destructive">{submitMut.error.message}</Alert>}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Order Date</CardDescription>
            <CardTitle className="text-lg font-mono">{po.order_date ?? "Draft"}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Expected Delivery</CardDescription>
            <CardTitle className="text-lg font-mono">{po.expected_date ?? "—"}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Units Received</CardDescription>
            <CardTitle className="text-lg font-mono">
              {formatNumber(po.total_received_qty)} / {formatNumber(po.total_ordered_qty)}
            </CardTitle>
          </CardHeader>
        </Card>
        {canSeeCosts && (
          <Card>
            <CardHeader className="pb-2">
              <CardDescription>Total Order Value</CardDescription>
              <CardTitle className="text-lg font-mono">
                {formatCurrency(po.total_cost, symbol)}
              </CardTitle>
            </CardHeader>
          </Card>
        )}
      </div>

      <PoAdvancesCard po={po} onChanged={invalidateAll} />

      <Card>
        <CardHeader>
          <CardTitle>Order Lines</CardTitle>
          {po.supplier_ref && (
            <CardDescription>Vendor Quote / Ref: {po.supplier_ref}</CardDescription>
          )}
        </CardHeader>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Item</TableHead>
                <TableHead>Type</TableHead>
                <TableHead className="text-right">Ordered</TableHead>
                <TableHead className="text-right">Received</TableHead>
                <TableHead className="text-right">Billed</TableHead>
                <TableHead className="text-right">Returned</TableHead>
                <TableHead className="text-right">On Order</TableHead>
                {canSeeCosts && (
                  <TableHead className="text-right">Unit Cost</TableHead>
                )}
                {canSeeCosts && (
                  <TableHead className="text-right">Line Total</TableHead>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {po.items.map((pi) => (
                <TableRow key={pi.id}>
                  <TableCell>
                    <Link to={`/inventory/${pi.item_id}`} className="font-medium hover:underline">
                      {pi.item_name}
                    </Link>
                    <div className="font-mono text-xs text-muted-foreground">{pi.item_sku}</div>
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline">{formatItemType(pi.item_type)}</Badge>
                  </TableCell>
                  <TableCell data-sort={pi.quantity_ordered} className="text-right font-mono">
                    {formatQuantity(pi.quantity_ordered, pi.unit_of_measure, pi.entry, true)}
                  </TableCell>
                  <TableCell className="text-right font-mono">
                    {formatNumber(pi.quantity_received)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {formatNumber(pi.quantity_billed)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {formatNumber(pi.quantity_returned)}
                  </TableCell>
                  <TableCell className="text-right font-mono font-semibold">
                    {formatNumber(pi.quantity_remaining)}
                  </TableCell>
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono text-xs">
                      {formatCurrency(typedPrice(pi.unit_cost, pi.entry), symbol)}
                    </TableCell>
                  )}
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono font-medium">
                      {formatCurrency(pi.line_total, symbol)}
                    </TableCell>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {po.receipts.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Receiving History</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            {po.receipts.map((rec) => (
              <div key={rec.id} className="rounded-md border p-3">
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono font-semibold">{rec.receipt_number}</span>
                    <Badge variant="outline">{rec.location_code}</Badge>
                    {rec.journal_entry_id && (
                      <Badge variant="secondary" className="text-[10px]">
                        GL Posted
                      </Badge>
                    )}
                    {rec.over_received_approved_by && (
                      <Badge variant="warning" className="text-[10px]">
                        Over-Received
                      </Badge>
                    )}
                    {rec.supplier_invoice_ref && (
                      <span className="text-muted-foreground">
                        Inv: {rec.supplier_invoice_ref}
                      </span>
                    )}
                  </div>
                  <span className="text-muted-foreground">
                    by {rec.received_by_username} • {new Date(rec.created_at).toLocaleString()}
                  </span>
                </div>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>SKU</TableHead>
                      <TableHead className="text-right">Qty Received</TableHead>
                      {canSeeCosts && (
                        <TableHead className="text-right">Actual Unit Cost</TableHead>
                      )}
                      {canSeeCosts && (
                        <TableHead className="text-right">Value Added</TableHead>
                      )}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {rec.lines.map((rl) => (
                      <TableRow key={rl.id}>
                        <TableCell>
                          <span className="font-mono text-xs font-semibold">{rl.item_sku}</span> —{" "}
                          {rl.item_name}
                          <BatchSummary batches={rl.batches} />
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {formatQuantity(
                            rl.quantity_received,
                            po.items.find((pi) => pi.id === rl.po_item_id)?.unit_of_measure,
                            rl.entry
                          )}
                        </TableCell>
                        {canSeeCosts && (
                          <TableCell className="text-right font-mono text-xs">
                            {formatCurrency(typedPrice(rl.unit_cost, rl.entry), symbol)}
                          </TableCell>
                        )}
                        {canSeeCosts && (
                          <TableCell className="text-right font-mono text-xs font-medium">
                            {formatCurrency(rl.line_cost, symbol)}
                          </TableCell>
                        )}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {/* Receive Goods Dialog */}
      <Dialog open={receiveOpen} onOpenChange={setReceiveOpen}>
        <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto p-5">
          <DialogHeader>
            <DialogTitle>Receive Goods — {po.po_number}</DialogTitle>
            <DialogDescription>
              Scan barcodes or enter received quantities. Weighted-average cost updates automatically.
            </DialogDescription>
          </DialogHeader>

          {receiveMut.isError && <Alert variant="destructive">{receiveMut.error.message}</Alert>}

          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1">
                <Label>Receiving Location</Label>
                <LocationSelectField
                  value={recvLocationId}
                  onChange={setRecvLocationId}
                  locations={locationsQuery.data ?? []}
                />
              </div>
              <div className="space-y-1">
                <Label>Receipt Date</Label>
                <Input
                  type="date"
                  value={receiptDate}
                  onChange={(e) => setReceiptDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Supplier Invoice / Packing Ref</Label>
                <Input
                  placeholder="INV-2026-099"
                  value={invoiceRef}
                  onChange={(e) => setInvoiceRef(e.target.value)}
                />
              </div>
            </div>

            {canOverReceive && (
              <div className="space-y-2 rounded-md border border-amber-200 bg-amber-50/50 p-3">
                <label className="flex cursor-pointer items-center gap-2 text-xs font-medium">
                  <input
                    type="checkbox"
                    checked={allowOverReceive}
                    onChange={(e) => setAllowOverReceive(e.target.checked)}
                  />
                  <span>
                    Allow Over-Receive (exceeds remaining PO ordered quantity — Admin / Inventory
                    Manager)
                  </span>
                </label>
                {allowOverReceive && (
                  <Input
                    placeholder="Required reason for receiving beyond PO ordered quantity..."
                    value={overReceiveReason}
                    onChange={(e) => setOverReceiveReason(e.target.value)}
                  />
                )}
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2 rounded-md border bg-muted/40 p-2.5">
              <ScanBox
                scan={scan}
                label="Scan a barcode or SKU to receive it"
                placeholder="Scan a piece (+1) or a carton (+1 carton)..."
              />
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() =>
                  setRecvRows((prev) => prev.map(fillRemaining))
                }
              >
                Fill All Remaining
              </Button>
            </div>

            <ScanNotice scan={scan} />

            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Item</TableHead>
                  <TableHead className="text-right">Remaining</TableHead>
                  <TableHead className="w-32 text-right">Receive Now</TableHead>
                  {canSeeCosts && (
                    <TableHead className="w-32 text-right">Unit Cost ({symbol})</TableHead>
                  )}
                </TableRow>
              </TableHeader>
              <TableBody>
                {recvRows.map((row) => (
                  <Fragment key={row.po_item_id}>
                    <TableRow>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5 font-medium">
                          <span>{row.name}</span>
                          {row.is_serialized && (
                            <Badge variant="outline" className="text-[10px]">
                              Serialized
                            </Badge>
                          )}
                        </div>
                        <div className="font-mono text-xs text-muted-foreground">{row.sku}</div>
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatNumber(row.remaining)} {row.unit_of_measure}
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0"
                          max={
                            allowOverReceive
                              ? undefined
                              : row.remaining / Number(row.unit?.unit_factor ?? 1)
                          }
                          step={
                            !row.unit && (row.whole_units_only || row.is_serialized) ? "1" : "any"
                          }
                          className="text-right font-mono"
                          value={row.qty}
                          onChange={(e) =>
                            setRecvRows((prev) =>
                              prev.map((x) =>
                                x.po_item_id === row.po_item_id ? { ...x, qty: e.target.value } : x
                              )
                            )
                          }
                        />
                        <UnitPicker
                          units={itemUnits.get(row.item_id)}
                          baseUnit={row.unit_of_measure}
                          value={row.unit}
                          quantity={row.qty}
                          onChange={(unit) =>
                            setRecvRows((prev) =>
                              prev.map((x) =>
                                x.po_item_id === row.po_item_id
                                  ? {
                                      ...x,
                                      unit,
                                      unit_cost: priceInUnit(x.unit_cost, x.unit, unit),
                                    }
                                  : x
                              )
                            )
                          }
                        />
                      </TableCell>
                      {canSeeCosts && (
                        <TableCell>
                          <Input
                            type="number"
                            min="0"
                            step="any"
                            className="text-right font-mono"
                            value={row.unit_cost}
                            onChange={(e) =>
                              setRecvRows((prev) =>
                                prev.map((x) =>
                                  x.po_item_id === row.po_item_id
                                    ? { ...x, unit_cost: e.target.value }
                                    : x
                                )
                              )
                            }
                          />
                        </TableCell>
                      )}
                    </TableRow>
                    {tracksBatches(row) && Number(row.qty) > 0 && (
                      <TableRow className="bg-muted/20">
                        <TableCell colSpan={canSeeCosts ? 4 : 3} className="py-2">
                          <BatchEntry
                            rows={row.batches}
                            flags={row}
                            quantity={row.qty}
                            unit={row.unit?.unit_code ?? row.unit_of_measure}
                            onChange={(batches) =>
                              setRecvRows((prev) =>
                                prev.map((x) =>
                                  x.po_item_id === row.po_item_id ? { ...x, batches } : x
                                )
                              )
                            }
                          />
                        </TableCell>
                      </TableRow>
                    )}
                    {row.is_serialized && (
                      <TableRow className="bg-muted/20">
                        <TableCell colSpan={canSeeCosts ? 4 : 3} className="py-2">
                          <SerialInputList
                            compact
                            serials={row.serial_numbers}
                            expectedQuantity={baseQuantity(row.qty, row.unit)}
                            onChange={(nextSerials) =>
                              setRecvRows((prev) =>
                                prev.map((x) =>
                                  x.po_item_id === row.po_item_id
                                    ? nextSerials.length > 0
                                      ? {
                                          ...inBaseUnit(x),
                                          serial_numbers: nextSerials,
                                          qty: String(
                                            allowOverReceive
                                              ? nextSerials.length
                                              : Math.min(x.remaining, nextSerials.length)
                                          ),
                                        }
                                      : { ...x, serial_numbers: nextSerials }
                                    : x
                                )
                              )
                            }
                          />
                        </TableCell>
                      </TableRow>
                    )}
                  </Fragment>
                ))}
              </TableBody>
            </Table>

            <div className="space-y-1">
              <Label>Receiving Notes (optional)</Label>
              <Textarea
                placeholder="Box count, inspection comments..."
                value={recvNotes}
                onChange={(e) => setRecvNotes(e.target.value)}
              />
            </div>
          </div>

          {batchProblem && <p className="text-xs text-destructive">{batchProblem}</p>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setReceiveOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                recvRows.every((r) => Number(r.qty) <= 0) ||
                batchProblem !== null ||
                scan.busy ||
                receiveMut.isPending
              }
              onClick={() => receiveMut.mutate()}
            >
              {receiveMut.isPending ? "Posting Receipt..." : "Confirm Stock Receipt"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Create-bill prompt after receiving goods */}
      <Dialog open={Boolean(billPrompt)} onOpenChange={(o) => !o && setBillPrompt(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Goods received{billPrompt?.receiptNumber ? ` — ${billPrompt.receiptNumber}` : ""}</DialogTitle>
            <DialogDescription>
              Stock is in. Record the vendor&apos;s bill for these goods now (you can pay it right
              after), or later from Bills &amp; Payables.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setBillPrompt(null)}>
              Later
            </Button>
            <Button
              onClick={() => {
                const params = new URLSearchParams({
                  poId: po.id,
                  vendorId: po.vendor_id ?? "",
                });
                if (billPrompt?.invoiceRef) params.set("invoiceRef", billPrompt.invoiceRef);
                setBillPrompt(null);
                navigate(`/bills?${params.toString()}`);
              }}
            >
              <FilePlus2 className="h-3.5 w-3.5" />
              Create Vendor Bill
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Cancel Dialog */}
      <Dialog open={cancelOpen} onOpenChange={setCancelOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Cancel Purchase Order — {po.po_number}</DialogTitle>
            <DialogDescription>
              Remaining unreceived quantities will be closed out (On Order drops to 0). Previously received stock stays in inventory.
            </DialogDescription>
          </DialogHeader>
          {cancelMut.isError && <Alert variant="destructive">{cancelMut.error.message}</Alert>}
          <Textarea
            placeholder="Optional cancellation reason..."
            value={cancelReason}
            onChange={(e) => setCancelReason(e.target.value)}
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setCancelOpen(false)}>
              Back
            </Button>
            <Button variant="destructive" disabled={cancelMut.isPending} onClick={() => cancelMut.mutate()}>
              Cancel PO
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <PurchaseOrderPrintDialog open={printOpen} onOpenChange={setPrintOpen} po={po} />

      <ConfirmDeleteDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={`Delete Draft PO — ${po.po_number}`}
        description="Delete this draft purchase order permanently?"
        error={deleteErr}
        isDeleting={deleteMut.isPending}
        onConfirm={() => deleteMut.mutate()}
      />
    </div>
  );
}
