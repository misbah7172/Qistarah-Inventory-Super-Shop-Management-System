import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Minus,
  PackageCheck,
  Plus,
  Repeat,
  Send,
  Trash2,
  Truck,
  XCircle,
} from "lucide-react";
import { useMemo, useState } from "react";

import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { LocationQuickAddSelect } from "@/components/common/QuickAddEntity";
import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import { BatchChooser, BatchSummary, StockBatchChooser } from "@/components/common/BatchPicker";
import { UnitPicker, useItemUnits } from "@/components/common/UnitPicker";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { COSTS_PERMISSION } from "@/lib/costs";
import { ApiError, apiRequest } from "@/lib/api";
import { resolveWriteBranch } from "@/lib/branch";
import { chosenBody, chosenProblem, tracksBatches, type ChosenBatches } from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import {
  addScan,
  exactBase,
  exceeds,
  lineScanProblem,
  scannedQuantity,
  scanProblem,
  scanText,
  useScan,
  useWithScannedItems,
  type ScanMessage,
  type ScannedQuantity,
} from "@/lib/scan";
import {
  baseQuantity,
  entryUnit,
  formatQuantity,
  lineFields,
  maxInUnit,
  quantityInUnit,
  quantityText,
  stepQuantity,
  type LineUnit,
  unitKey,
} from "@/lib/units";
import type {
  Balance,
  BarcodeResolveResponse,
  ItemWithStock,
  Location,
  PaginatedResponse,
  SerialUnit,
  StockTransferLineOut,
  StockTransferOut,
  TransferDestinationOut,
  TransferReconciliationOut,
} from "@/types/api";

interface DraftTransferLine {
  item_id: string;
  quantity: string;
  unit: LineUnit;
  serial_numbers: string[];
  /** Null: the system chooses. */
  batches: ChosenBatches;
}

interface ReceiveLineState {
  transfer_line_id: string;
  quantity_received: string;
  unit: LineUnit;
  serial_numbers: string[];
  /** Null: the system chooses. */
  batches: ChosenBatches;
}

/** Everything still in transit, in the unit of the transfer when that is exact. */
function allRemaining(line: StockTransferLineOut): { quantity_received: string; unit: LineUnit } {
  const unit = entryUnit(line.entry);
  const quantity = quantityInUnit(line.quantity_remaining, unit);
  return quantity !== null && unit
    ? { quantity_received: quantity, unit }
    : { quantity_received: line.quantity_remaining, unit: null };
}

/** Expired goods are not available for sale, but they can be sent when their batch is chosen. */
function canSend(balance: Balance | undefined): number {
  return Number(balance?.quantity_available ?? 0) + Number(balance?.quantity_expired ?? 0);
}

function transferStatusBadge(
  status: string
): "default" | "warning" | "success" | "destructive" | "secondary" {
  if (status === "draft") return "secondary";
  if (status === "in_transit" || status === "partially_received") return "warning";
  if (status === "received") return "success";
  if (status === "shortfall_closed" || status === "cancelled") return "destructive";
  return "default";
}

export function StockTransfersPage() {
  const { hasPermission, defaultBranchId, branches, canViewAllBranches } = useAuth();
  // Dispatch/cancel belong to the source branch, receive/shortfall to the destination branch.
  const writeBranchId = resolveWriteBranch(defaultBranchId);
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canTransfer = hasPermission("stock:transfer");
  const canSeeCosts = hasPermission(COSTS_PERMISSION);
  const canCloseShortfall = hasPermission("stock:transfer_shortfall");

  const [tab, setTab] = useState("all");
  const [search, setSearch] = useState("");
  const [banner, setBanner] = useState<{
    kind: "success" | "destructive";
    text: string;
  } | null>(null);

  // Create transfer modal state
  const [createOpen, setCreateOpen] = useState(false);
  const [sourceLocId, setSourceLocId] = useState("");
  const [destLocId, setDestLocId] = useState("");
  const [transferDate, setTransferDate] = useState(
    () => new Date().toISOString().slice(0, 10)
  );
  const [transferNotes, setTransferNotes] = useState("");
  const [dispatchNow, setDispatchNow] = useState(false);
  const [draftLines, setDraftLines] = useState<DraftTransferLine[]>([]);
  const [pickerItemId, setPickerItemId] = useState("");

  // Receive modal state
  const [receiveTarget, setReceiveTarget] = useState<StockTransferOut | null>(null);
  const [receiveDate, setReceiveDate] = useState(
    () => new Date().toISOString().slice(0, 10)
  );
  const [receiveNotes, setReceiveNotes] = useState("");
  const [receiveLines, setReceiveLines] = useState<ReceiveLineState[]>([]);

  // Shortfall & Cancel modals
  const [shortfallTarget, setShortfallTarget] = useState<StockTransferOut | null>(null);
  const [shortfallReason, setShortfallReason] = useState("");
  const [cancelTarget, setCancelTarget] = useState<StockTransferOut | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [modalError, setModalError] = useState<string | null>(null);

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });
  const locations = locationsQuery.data ?? [];
  const mainLoc = locations.find((l) => l.code === "MAIN") ?? locations[0];
  const effectiveSourceLocId = sourceLocId || mainLoc?.id || "";
  // Destinations span every active branch (inter-branch transfers); /locations is
  // limited to the active branch. Keyed under "locations" so quick-add refreshes it.
  const destinationsQuery = useQuery({
    queryKey: ["locations", "transfer-destinations"],
    queryFn: () => apiRequest<TransferDestinationOut[]>("/transfers/destinations"),
    enabled: canTransfer,
  });
  const destinations = destinationsQuery.data ?? [];
  const effectiveDestLocId =
    destLocId && destLocId !== effectiveSourceLocId
      ? destLocId
      : (destinations.find((d) => d.id !== effectiveSourceLocId)?.id ?? "");

  const transfersQuery = useQuery({
    queryKey: ["transfers"],
    queryFn: () => apiRequest<StockTransferOut[]>("/transfers?limit=200"),
  });

  const reconQuery = useQuery({
    queryKey: ["transfers", "reconcile"],
    queryFn: () => apiRequest<TransferReconciliationOut>("/transfers/reconcile"),
    // Company-wide check: needs branches:all (the endpoint is 403 otherwise).
    enabled: canViewAllBranches,
  });

  const itemsQuery = useQuery({
    queryKey: ["items", "transfer-candidates"],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
    enabled: createOpen,
  });

  const srcBalancesQuery = useQuery({
    queryKey: ["balances", { locationId: effectiveSourceLocId }],
    queryFn: () =>
      apiRequest<Balance[]>(
        effectiveSourceLocId
          ? `/inventory/balances?location_id=${effectiveSourceLocId}`
          : "/inventory/balances"
      ),
    enabled: createOpen && Boolean(effectiveSourceLocId),
  });

  const serialsQuery = useQuery({
    queryKey: ["serials", "in_stock", effectiveSourceLocId],
    queryFn: () => apiRequest<SerialUnit[]>("/serials?status_filter=in_stock"),
    enabled: createOpen,
  });

  const listedItems = useMemo(
    () =>
      (itemsQuery.data?.items ?? []).filter(
        (i) => i.item_type !== "service" && !i.is_archived
      ),
    [itemsQuery.data?.items]
  );
  const { items: physicalItems, remember } = useWithScannedItems(listedItems);
  const itemById = useMemo(
    () => new Map(physicalItems.map((i) => [i.id, i])),
    [physicalItems]
  );

  const srcBalanceByItem = useMemo(() => {
    const map = new Map<string, Balance>();
    for (const b of srcBalancesQuery.data ?? []) {
      map.set(b.item_id, b);
    }
    return map;
  }, [srcBalancesQuery.data]);

  const serialsByItemAtSource = useMemo(() => {
    const map = new Map<string, SerialUnit[]>();
    for (const su of serialsQuery.data ?? []) {
      if (effectiveSourceLocId && su.current_location_id !== effectiveSourceLocId) {
        continue;
      }
      const list = map.get(su.item_id) ?? [];
      list.push(su);
      map.set(su.item_id, list);
    }
    return map;
  }, [serialsQuery.data, effectiveSourceLocId]);

  const receiveUnits = useItemUnits(
    (receiveTarget?.lines ?? []).map((l) => l.item_id),
    Boolean(receiveTarget)
  );

  const invalidateTransferQueries = () => {
    queryClient.invalidateQueries({ queryKey: ["transfers"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["items"] });
    queryClient.invalidateQueries({ queryKey: ["movements"] });
    queryClient.invalidateQueries({ queryKey: ["serials"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
  };

  const addDraftLine = (
    item: ItemWithStock,
    scanned: ScannedQuantity,
    scannedSerial?: string
  ): ScanMessage => {
    const itemId = item.id;
    if (item.item_type === "service") {
      return { kind: "destructive", text: `${item.sku} is a service and has no stock.` };
    }
    if (!srcBalancesQuery.data) {
      return { kind: "destructive", text: `${item.sku}: stock is still loading, scan again.` };
    }
    const avail = String(canSend(srcBalanceByItem.get(itemId)));
    if (Number(avail) <= 0) {
      return {
        kind: "destructive",
        text: `${item.sku} has no available stock at the source warehouse.`,
      };
    }
    const existing = draftLines.find((l) => l.item_id === itemId);
    if (scannedSerial && existing?.serial_numbers.includes(scannedSerial)) {
      return { kind: "destructive", text: `Serial ${scannedSerial} is already on this transfer.` };
    }
    const serials = [...(existing?.serial_numbers ?? []), ...(scannedSerial ? [scannedSerial] : [])];
    const current = { quantity: existing?.quantity ?? "0", unit: existing?.unit ?? null };
    let next: ScannedQuantity | null = existing ? addScan(current, scanned) : scanned;
    if (scannedSerial) {
      // The line may already count units whose serials are not chosen yet.
      const counted = baseQuantity(current.quantity, current.unit);
      next = { quantity: String(Math.max(counted, serials.length)), unit: null };
    }
    if (!next) {
      return { kind: "destructive", text: `Check the quantity of ${item.sku} first.` };
    }
    if (exceeds(next, avail)) {
      return {
        kind: "destructive",
        text: `${item.sku}: not added. Only ${formatNumber(avail)} ${item.unit_of_measure} available at the source.`,
      };
    }
    const sameUnit = unitKey(existing?.unit ?? null) === unitKey(next.unit);
    const line = {
      item_id: itemId,
      ...next,
      serial_numbers: serials,
      batches: existing && sameUnit ? existing.batches : null,
    };
    setDraftLines((prev) =>
      existing ? prev.map((l) => (l.item_id === itemId ? line : l)) : [...prev, line]
    );
    return {
      kind: "success",
      text: `${item.sku}: ${scannedSerial ? `serial ${scannedSerial}` : scanText(scanned, item)}`,
    };
  };

  const onCreateScan = (res: BarcodeResolveResponse, code: string): ScanMessage => {
    const problem = lineScanProblem(res, code);
    if (problem || !res.item) {
      return { kind: "destructive", text: problem ?? `${code} is not an item` };
    }
    if (
      res.serial &&
      (res.serial.status !== "in_stock" || res.serial.current_location_id !== effectiveSourceLocId)
    ) {
      return {
        kind: "destructive",
        text: `Serial ${res.serial.serial_number} is not available at the source warehouse.`,
      };
    }
    remember(res.item);
    return addDraftLine(res.item, scannedQuantity(res), res.serial?.serial_number);
  };
  const createScan = useScan({ onScan: onCreateScan, isSaving: () => createMut.isPending });

  const createMut = useMutation<StockTransferOut, ApiError>({
    mutationFn: () =>
      apiRequest<StockTransferOut>("/transfers", {
        method: "POST",
        body: JSON.stringify({
          source_location_id: effectiveSourceLocId,
          dest_location_id: effectiveDestLocId,
          transfer_date: transferDate || null,
          notes: transferNotes.trim() || null,
          dispatch_immediately: dispatchNow,
          lines: draftLines.map((l) => ({
            item_id: l.item_id,
            ...lineFields(l, { quantity: "quantity", price: "unit_price" }),
            serial_numbers: l.serial_numbers,
            batches: chosenBody(l.batches),
          })),
        }),
      }),
    onSuccess: (created) => {
      invalidateTransferQueries();
      setCreateOpen(false);
      setDraftLines([]);
      setTransferNotes("");
      setModalError(null);
      setBanner({
        kind: "success",
        text: `Transfer ${created.transfer_number} created (${created.status.replace(/_/g, " ")}).`,
      });
    },
    onError: (err) => setModalError(err.message),
  });

  const dispatchMut = useMutation<StockTransferOut, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<StockTransferOut>(`/transfers/${id}/dispatch`, { method: "POST" }),
    onSuccess: (tr) => {
      invalidateTransferQueries();
      setBanner({
        kind: "success",
        text: `Dispatched ${tr.transfer_number} — stock moved to 1210 Inventory In-Transit.`,
      });
    },
    onError: (err) => setBanner({ kind: "destructive", text: err.message }),
  });

  const openReceiveModal = (tr: StockTransferOut) => {
    setModalError(null);
    receiveScan.reset();
    setReceiveNotes("");
    setReceiveDate(new Date().toISOString().slice(0, 10));
    setReceiveTarget(tr);
    setReceiveLines(
      tr.lines
        .filter((l) => Number(l.quantity_remaining) > 0)
        .map((l) => ({
          transfer_line_id: l.id,
          ...(l.is_serialized ? { quantity_received: "0", unit: null } : allRemaining(l)),
          serial_numbers: [],
          batches: null,
        }))
    );
  };

  const onReceiveScan = (res: BarcodeResolveResponse, code: string): ScanMessage | void => {
    if (!receiveTarget) return;
    const problem = scanProblem(res, code);
    const item = res.item;
    if (problem || !item) return { kind: "destructive", text: problem ?? `${code} is not an item` };
    const trLine = receiveTarget.lines.find((l) => l.item_id === item.id);
    const row = receiveLines.find((l) => l.transfer_line_id === trLine?.id);
    if (!trLine || !row) {
      return { kind: "destructive", text: `${item.sku} has nothing left to receive on this transfer.` };
    }
    const update = (next: ScannedQuantity, serials = row.serial_numbers) =>
      setReceiveLines((prev) =>
        prev.map((rl) =>
          rl.transfer_line_id === trLine.id
            ? {
                ...rl,
                quantity_received: next.quantity,
                unit: next.unit,
                serial_numbers: serials,
                batches: unitKey(rl.unit) === unitKey(next.unit) ? rl.batches : null,
              }
            : rl
        )
      );

    if (res.serial) {
      const sn = res.serial.serial_number;
      const done = [...trLine.received_serials, ...trLine.shortfall_serials, ...row.serial_numbers];
      if (!trLine.dispatched_serials.includes(sn) || done.includes(sn)) {
        return {
          kind: "destructive",
          text: `Serial ${sn} is not waiting for receipt on this transfer.`,
        };
      }
      const serials = [...row.serial_numbers, sn];
      update({ quantity: String(serials.length), unit: null }, serials);
      return { kind: "success", text: `${item.sku}: serial ${sn}` };
    }

    const scanned = scannedQuantity(res);
    const sentUnit = entryUnit(trLine.entry);
    if (res.unit && !res.unit.is_active && unitKey(sentUnit) !== unitKey(scanned.unit)) {
      return { kind: "destructive", text: res.message ?? "This unit is switched off" };
    }
    const next = addScan({ quantity: row.quantity_received, unit: row.unit }, scanned);
    if (!next) return { kind: "destructive", text: `Check the quantity of ${item.sku} first.` };
    const base = trLine.unit_of_measure;
    if (exceeds(next, trLine.quantity_remaining)) {
      return {
        kind: "destructive",
        text: `${item.sku}: not added. ${formatNumber(trLine.quantity_remaining)} ${base} are on the way, ${baseQuantity(
          row.quantity_received,
          row.unit
        )} ${base} are entered. Set the quantity to 0 to count by scanning.`,
      };
    }
    update(next);
    return {
      kind: "success",
      text: `${item.sku}: ${scanText(scanned, item)}. Receiving ${
        exactBase(next) ?? next.quantity
      } of ${formatNumber(trLine.quantity_remaining)} ${base}.`,
    };
  };
  const receiveScan = useScan({ onScan: onReceiveScan, isSaving: () => receiveMut.isPending });

  const receiveMut = useMutation<StockTransferOut, ApiError>({
    mutationFn: () => {
      if (!receiveTarget) throw new Error("No active transfer");
      const activeLines = receiveLines.filter(
        (l) => (Number(l.quantity_received) || 0) > 0
      );
      if (activeLines.length === 0) {
        throw new Error("Specify at least one quantity > 0 to receive.");
      }
      return apiRequest<StockTransferOut>(`/transfers/${receiveTarget.id}/receive`, {
        method: "POST",
        body: JSON.stringify({
          received_date: receiveDate || null,
          notes: receiveNotes.trim() || null,
          lines: activeLines.map((l) => ({
            transfer_line_id: l.transfer_line_id,
            ...lineFields(
              { unit: l.unit, quantity: l.quantity_received },
              { quantity: "quantity_received", price: "unit_price" }
            ),
            serial_numbers: l.serial_numbers,
            batches: chosenBody(l.batches),
          })),
        }),
      });
    },
    onSuccess: (updated) => {
      invalidateTransferQueries();
      setReceiveTarget(null);
      setModalError(null);
      setBanner({
        kind: "success",
        text: `Receipt posted for ${updated.transfer_number} (${updated.status.replace(/_/g, " ")}).`,
      });
    },
    onError: (err) => setModalError(err.message),
  });

  const shortfallMut = useMutation<StockTransferOut, ApiError>({
    mutationFn: () => {
      if (!shortfallTarget) throw new Error("No transfer selected");
      return apiRequest<StockTransferOut>(
        `/transfers/${shortfallTarget.id}/close-shortfall`,
        {
          method: "POST",
          body: JSON.stringify({ reason: shortfallReason.trim() }),
        }
      );
    },
    onSuccess: (updated) => {
      invalidateTransferQueries();
      setShortfallTarget(null);
      setShortfallReason("");
      setModalError(null);
      setBanner({
        kind: "success",
        text: `Shortfall closed for ${updated.transfer_number} (written off to 5100 Inventory Adjustment & Shrinkage).`,
      });
    },
    onError: (err) => setModalError(err.message),
  });

  const cancelMut = useMutation<StockTransferOut, ApiError>({
    mutationFn: () => {
      if (!cancelTarget) throw new Error("No transfer selected");
      return apiRequest<StockTransferOut>(`/transfers/${cancelTarget.id}/cancel`, {
        method: "POST",
        body: JSON.stringify({ reason: cancelReason.trim() || null }),
      });
    },
    onSuccess: (updated) => {
      invalidateTransferQueries();
      setCancelTarget(null);
      setCancelReason("");
      setModalError(null);
      setBanner({
        kind: "success",
        text: `Cancelled ${updated.transfer_number} and restored any in-transit stock to ${updated.source_location_code}.`,
      });
    },
    onError: (err) => setModalError(err.message),
  });

  const transfers = transfersQuery.data ?? [];
  const recon = reconQuery.data;

  const openTransitCount = transfers.filter(
    (t) => t.status === "in_transit" || t.status === "partially_received"
  ).length;
  const completedCount = transfers.filter(
    (t) => t.status === "received" || t.status === "shortfall_closed"
  ).length;

  const filteredTransfers = transfers.filter((t) => {
    if (tab === "draft" && t.status !== "draft") return false;
    if (
      tab === "in_transit" &&
      t.status !== "in_transit" &&
      t.status !== "partially_received"
    ) {
      return false;
    }
    if (
      tab === "completed" &&
      t.status !== "received" &&
      t.status !== "shortfall_closed"
    ) {
      return false;
    }
    if (tab === "cancelled" && t.status !== "cancelled") return false;
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return (
      t.transfer_number.toLowerCase().includes(q) ||
      t.source_location_code.toLowerCase().includes(q) ||
      t.dest_location_code.toLowerCase().includes(q) ||
      t.lines.some(
        (l) =>
          l.item_sku.toLowerCase().includes(q) || l.item_name.toLowerCase().includes(q)
      )
    );
  });

  const selectedCreateItemIds = new Set(draftLines.map((l) => l.item_id));
  const stockedPickerItems = physicalItems.filter((it) => {
    if (selectedCreateItemIds.has(it.id)) return false;
    const bal = srcBalanceByItem.get(it.id);
    return canSend(bal) > 0;
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Repeat className="h-5 w-5 text-primary" />
            Stock Transfers (Dispatch &rarr; In-Transit &rarr; Receive)
          </h1>
        </div>
        {canTransfer && (
          <Button
            onClick={() => {
              setModalError(null);
              createScan.reset();
              setDraftLines([]);
              setTransferNotes("");
              setDispatchNow(false);
              setCreateOpen(true);
            }}
          >
            <Plus className="h-4 w-4" />
            New Stock Transfer
          </Button>
        )}
      </div>

      {/* KPI Strip + 1210 Reconciliation */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
        <Card>
          <CardHeader className="pb-1">
            <CardDescription>Open In-Transit Transfers</CardDescription>
            <CardTitle className="font-mono text-2xl">{openTransitCount}</CardTitle>
          </CardHeader>
        </Card>
        {canViewAllBranches && canSeeCosts && (
        <Card>
          <CardHeader className="pb-1">
            <CardDescription>1210 In-Transit GL Balance</CardDescription>
            <CardTitle className="font-mono text-2xl">
              {formatCurrency(recon?.in_transit_gl_balance ?? "0", symbol)}
            </CardTitle>
          </CardHeader>
        </Card>
        )}
        <Card>
          <CardHeader className="pb-1">
            <CardDescription>Completed Transfers</CardDescription>
            <CardTitle className="font-mono text-2xl">{completedCount}</CardTitle>
          </CardHeader>
        </Card>
        {canViewAllBranches && (
        <Card>
          <CardHeader className="pb-1">
            <CardDescription>Subledger vs 1210 GL Check</CardDescription>
            <CardTitle className="flex items-center gap-2 text-base pt-1">
              {recon?.is_reconciled ? (
                <Badge variant="success" className="text-xs">
                  Reconciled ($0 Variance)
                </Badge>
              ) : (
                <Badge variant="destructive" className="text-xs">
                  Variance: {formatCurrency(recon?.gl_variance, symbol)}
                </Badge>
              )}
            </CardTitle>
            {recon && canSeeCosts && (
              <p className="pt-1 text-xs text-muted-foreground">
                Inter-branch clearing (1495) total:{" "}
                <span className="font-mono">
                  {formatCurrency(recon.interbranch_clearing_total, symbol)}
                </span>
                {Object.entries(recon.interbranch_clearing_by_branch ?? {}).length > 0 && (
                  <>
                    {" "}
                    (
                    {Object.entries(recon.interbranch_clearing_by_branch ?? {})
                      .map(
                        ([branchId, amount]) =>
                          `${branches.find((b) => b.id === branchId)?.code ?? "?"} ${formatCurrency(amount, symbol)}`
                      )
                      .join(", ")}
                    )
                  </>
                )}
              </p>
            )}
          </CardHeader>
        </Card>
        )}
      </div>

      {banner && <Alert variant={banner.kind}>{banner.text}</Alert>}

      <Tabs value={tab} onValueChange={setTab}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <TabsList>
            <TabsTrigger value="all">All ({transfers.length})</TabsTrigger>
            <TabsTrigger value="draft">Draft</TabsTrigger>
            <TabsTrigger value="in_transit">
              In-Transit / Partial ({openTransitCount})
            </TabsTrigger>
            <TabsTrigger value="completed">Completed ({completedCount})</TabsTrigger>
            <TabsTrigger value="cancelled">Cancelled</TabsTrigger>
          </TabsList>
          <Input
            className="w-full sm:w-72"
            placeholder="Search XFR #, warehouse, or SKU..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <TabsContent value={tab} className="space-y-3 mt-3">
          {filteredTransfers.length === 0 ? (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                No stock transfers match the current filter.
              </CardContent>
            </Card>
          ) : (
            filteredTransfers.map((tr) => {
              const hasRemaining = tr.lines.some(
                (l) => Number(l.quantity_remaining) > 0
              );
              const canCancel =
                tr.status === "draft" ||
                (tr.status === "in_transit" && tr.receipts.length === 0);
              const isSourceBranch = writeBranchId === tr.source_branch_id;
              const isDestBranch = writeBranchId === tr.dest_branch_id;

              return (
                <Card key={tr.id}>
                  <CardHeader className="pb-2">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <CardTitle className="font-mono text-base">
                            {tr.transfer_number}
                          </CardTitle>
                          <Badge
                            variant={transferStatusBadge(tr.status)}
                            className="capitalize"
                          >
                            {tr.status.replace(/_/g, " ")}
                          </Badge>
                          <span className="inline-flex items-center gap-1 rounded bg-muted px-2 py-0.5 font-mono text-xs">
                            {tr.source_location_code}
                            <ArrowRight className="h-3 w-3" />
                            {tr.dest_location_code}
                          </span>
                          {tr.source_branch_code && (
                            <Badge variant="outline" className="text-xs" title="Branches">
                              {tr.source_branch_code === tr.dest_branch_code
                                ? tr.source_branch_code
                                : `${tr.source_branch_code} → ${tr.dest_branch_code}`}
                            </Badge>
                          )}
                          <span className="text-xs text-muted-foreground">
                            {tr.transfer_date}
                          </span>
                        </div>
                        {tr.notes && (
                          <CardDescription>{tr.notes}</CardDescription>
                        )}
                        {tr.shortfall_reason && (
                          <div className="text-xs text-destructive">
                            Shortfall Write-Off Reason: {tr.shortfall_reason}
                          </div>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {canTransfer && isSourceBranch && tr.status === "draft" && (
                          <Button
                            size="sm"
                            disabled={dispatchMut.isPending}
                            onClick={() => dispatchMut.mutate(tr.id)}
                          >
                            <Send className="h-3.5 w-3.5" />
                            Dispatch to In-Transit
                          </Button>
                        )}
                        {canTransfer &&
                          isDestBranch &&
                          hasRemaining &&
                          (tr.status === "in_transit" ||
                            tr.status === "partially_received") && (
                            <Button
                              size="sm"
                              onClick={() => openReceiveModal(tr)}
                            >
                              <PackageCheck className="h-3.5 w-3.5" />
                              Receive Stock
                            </Button>
                          )}
                        {canCloseShortfall &&
                          isDestBranch &&
                          hasRemaining &&
                          (tr.status === "in_transit" ||
                            tr.status === "partially_received") && (
                            <Button
                              size="sm"
                              variant="destructive"
                              onClick={() => {
                                setModalError(null);
                                setShortfallReason("");
                                setShortfallTarget(tr);
                              }}
                            >
                              <AlertTriangle className="h-3.5 w-3.5" />
                              Close Shortfall
                            </Button>
                          )}
                        {canTransfer && isSourceBranch && canCancel && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => {
                              setModalError(null);
                              setCancelReason("");
                              setCancelTarget(tr);
                            }}
                          >
                            <XCircle className="h-3.5 w-3.5" />
                            {tr.status === "in_transit"
                              ? "Cancel & Return"
                              : "Cancel Draft"}
                          </Button>
                        )}
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>Item</TableHead>
                          <TableHead className="text-right">Requested / Dispatched</TableHead>
                          <TableHead className="text-right">Received</TableHead>
                          <TableHead className="text-right">Shortfall</TableHead>
                          <TableHead className="text-right">Remaining In-Transit</TableHead>
                          {canSeeCosts && (
                            <TableHead className="text-right">Source WAC</TableHead>
                          )}
                          {canSeeCosts && (
                            <TableHead className="text-right">Dispatched Value</TableHead>
                          )}
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {tr.lines.map((ln) => (
                          <TableRow key={ln.id}>
                            <TableCell>
                              <div className="font-mono text-xs font-medium">
                                {ln.item_sku}
                              </div>
                              <div className="text-xs text-muted-foreground">
                                {ln.item_name}
                              </div>
                              {ln.dispatched_serials.length > 0 && (
                                <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">
                                  S/Ns: {ln.dispatched_serials.join(", ")}
                                </div>
                              )}
                              <BatchSummary batches={ln.batches} unit={ln.unit_of_measure} />
                              {tr.status !== "draft" && tr.status !== "received" && (
                                <BatchSummary
                                  label={
                                    tr.status === "shortfall_closed" ? "Lost" : "Still on the way"
                                  }
                                  batches={ln.batches_remaining}
                                  unit={ln.unit_of_measure}
                                />
                              )}
                            </TableCell>
                            <TableCell className="text-right font-mono text-xs">
                              {formatQuantity(
                                tr.status === "draft"
                                  ? ln.quantity_requested
                                  : ln.quantity_dispatched,
                                ln.unit_of_measure,
                                // The entry is the requested quantity.
                                tr.status === "draft" ||
                                  Number(ln.quantity_dispatched) === Number(ln.quantity_requested)
                                  ? ln.entry
                                  : null,
                                true
                              )}
                            </TableCell>
                            <TableCell className="text-right font-mono text-xs text-emerald-700">
                              {formatNumber(ln.quantity_received)}
                            </TableCell>
                            <TableCell className="text-right font-mono text-xs text-destructive">
                              {formatNumber(ln.quantity_shortfall)}
                            </TableCell>
                            <TableCell className="text-right font-mono text-xs font-semibold">
                              {formatNumber(ln.quantity_remaining)}
                            </TableCell>
                            {canSeeCosts && (
                              <TableCell className="text-right font-mono text-xs">
                                {formatCurrency(ln.unit_cost, symbol)}
                              </TableCell>
                            )}
                            {canSeeCosts && (
                              <TableCell className="text-right font-mono text-xs">
                                {formatCurrency(ln.line_dispatched_value, symbol)}
                              </TableCell>
                            )}
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>

                    {tr.receipts.length > 0 && (
                      <div className="rounded-md border bg-muted/30 p-2.5 text-xs space-y-1">
                        <div className="font-semibold text-muted-foreground">
                          Receipt History ({tr.receipts.length})
                        </div>
                        {tr.receipts.map((rec) => (
                          <div
                            key={rec.id}
                            className="flex flex-wrap items-center justify-between gap-2 font-mono"
                          >
                            <span>
                              {rec.receipt_number} • {rec.received_date} • by{" "}
                              {rec.received_by_username}
                            </span>
                            <span className="text-muted-foreground">
                              {rec.lines
                                .map(
                                  (rl) =>
                                    `${rl.item_sku} × ${formatQuantity(rl.quantity_received, rl.unit_of_measure, rl.entry)}`
                                )
                                .join(", ")}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </CardContent>
                </Card>
              );
            })
          )}
        </TabsContent>
      </Tabs>

      {/* New Transfer Modal */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Truck className="h-5 w-5 text-primary" />
              New Inter-Warehouse Stock Transfer
            </DialogTitle>
            <DialogDescription>
              Use QuickBooks +/- controls or scan barcodes/serials to select quantities moving between warehouses.
            </DialogDescription>
          </DialogHeader>
          {modalError && <Alert variant="destructive">{modalError}</Alert>}
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1">
                <Label>Source Warehouse *</Label>
                <Select
                  value={effectiveSourceLocId}
                  onChange={(e) => {
                    setSourceLocId(e.target.value);
                    setDraftLines([]);
                  }}
                >
                  {locations.map((loc) => (
                    <option key={loc.id} value={loc.id}>
                      {loc.code} — {loc.name}
                    </option>
                  ))}
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Destination Warehouse *</Label>
                <LocationQuickAddSelect
                  value={effectiveDestLocId}
                  onChange={(v) => setDestLocId(v)}
                >
                  {destinations
                    .filter((d) => d.id !== effectiveSourceLocId)
                    .map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.branch_code} · {d.code} — {d.name}
                      </option>
                    ))}
                </LocationQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Transfer Date</Label>
                <Input
                  type="date"
                  value={transferDate}
                  onChange={(e) => setTransferDate(e.target.value)}
                />
              </div>
            </div>

            <div className="flex flex-wrap gap-2">
              <ScanBox scan={createScan} label="Scan an item barcode or a serial at the source" />

              <div className="flex flex-1 min-w-[260px] gap-2">
                <Select
                  value={pickerItemId}
                  onChange={(e) => setPickerItemId(e.target.value)}
                >
                  <option value="">Select stocked item at source...</option>
                  {stockedPickerItems.map((it) => {
                    const avail = String(canSend(srcBalanceByItem.get(it.id)));
                    return (
                      <option key={it.id} value={it.id}>
                        {it.sku} — {it.name} (Avail: {formatNumber(avail)})
                      </option>
                    );
                  })}
                </Select>
                <Button
                  type="button"
                  variant="outline"
                  disabled={!pickerItemId}
                  onClick={() => {
                    const picked = itemById.get(pickerItemId);
                    if (!picked) return;
                    createScan.notify(addDraftLine(picked, { quantity: "1", unit: null }));
                    setPickerItemId("");
                  }}
                >
                  <Plus className="h-4 w-4" />
                  Add Line
                </Button>
              </div>
            </div>

            <ScanNotice scan={createScan} />

            <div className="overflow-x-auto rounded-md border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Item</TableHead>
                    <TableHead className="text-right">Avail at Source</TableHead>
                    <TableHead className="w-40 text-center">Transfer Qty (+/-)</TableHead>
                    {canSeeCosts && (
                      <TableHead className="text-right">Source WAC</TableHead>
                    )}
                    <TableHead>Serial Numbers</TableHead>
                    <TableHead className="w-10" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {draftLines.length === 0 ? (
                    <TableRow>
                      <TableCell
                        colSpan={canSeeCosts ? 6 : 5}
                        className="py-6 text-center text-sm text-muted-foreground"
                      >
                        Scan or add items above to build the transfer manifest.
                      </TableCell>
                    </TableRow>
                  ) : (
                    draftLines.map((line) => {
                      const item = itemById.get(line.item_id);
                      if (!item) return null;
                      const bal = srcBalanceByItem.get(line.item_id);
                      const avail = canSend(bal);
                      const unitCost = Number(bal?.unit_cost ?? item.unit_cost ?? "0");
                      const qtyNum = Number(line.quantity) || 0;
                      const availSerials =
                        serialsByItemAtSource.get(line.item_id) ?? [];

                      return (
                        <TableRow key={line.item_id}>
                          <TableCell>
                            <div className="font-mono text-xs font-medium">
                              {item.sku}
                            </div>
                            <div className="text-xs">{item.name}</div>
                            {tracksBatches(item) && (
                              <StockBatchChooser
                                itemId={item.id}
                                locationId={effectiveSourceLocId}
                                expired="show"
                                automatic="Batch: earliest expiry first, without expired goods"
                                chosen={line.batches}
                                onChange={(batches) =>
                                  setDraftLines((prev) =>
                                    prev.map((l) =>
                                      l.item_id === line.item_id ? { ...l, batches } : l
                                    )
                                  )
                                }
                                quantity={line.quantity}
                                unit={line.unit}
                                baseUnit={item.unit_of_measure}
                              />
                            )}
                          </TableCell>
                          <TableCell className="text-right font-mono text-xs">
                            {formatNumber(String(avail))} {item.unit_of_measure}
                          </TableCell>
                          <TableCell>
                            <div className="flex items-center justify-center gap-1">
                              <Button
                                type="button"
                                variant="outline"
                                size="icon"
                                className="h-8 w-8"
                                onClick={() => {
                                  const next = stepQuantity(line.quantity, -1n);
                                  if (!next) return;
                                  setDraftLines((prev) =>
                                    prev.map((l) =>
                                      l.item_id === line.item_id
                                        ? {
                                            ...l,
                                            quantity: next,
                                            serial_numbers: l.serial_numbers.slice(
                                              0,
                                              Number(next)
                                            ),
                                          }
                                        : l
                                    )
                                  );
                                }}
                              >
                                <Minus className="h-3.5 w-3.5" />
                              </Button>
                              <Input
                                type="number"
                                min="1"
                                max={maxInUnit(avail, line.unit)}
                                step={
                                  !line.unit && (item.is_serialized || item.whole_units_only)
                                    ? "1"
                                    : "any"
                                }
                                className="h-8 w-16 text-right font-mono text-xs"
                                value={line.quantity}
                                onChange={(e) => {
                                  const val = e.target.value;
                                  setDraftLines((prev) =>
                                    prev.map((l) =>
                                      l.item_id === line.item_id
                                        ? { ...l, quantity: val }
                                        : l
                                    )
                                  );
                                }}
                              />
                              <Button
                                type="button"
                                variant="outline"
                                size="icon"
                                className="h-8 w-8"
                                onClick={() => {
                                  const next = Math.min(maxInUnit(avail, line.unit), qtyNum + 1);
                                  setDraftLines((prev) =>
                                    prev.map((l) =>
                                      l.item_id === line.item_id
                                        ? { ...l, quantity: quantityText(next) }
                                        : l
                                    )
                                  );
                                }}
                              >
                                <Plus className="h-3.5 w-3.5" />
                              </Button>
                            </div>
                            <UnitPicker
                              units={item.units}
                              baseUnit={item.unit_of_measure}
                              value={line.unit}
                              quantity={line.quantity}
                              onChange={(unit) =>
                                setDraftLines((prev) =>
                                  prev.map((l) =>
                                    l.item_id === line.item_id ? { ...l, unit, batches: null } : l
                                  )
                                )
                              }
                            />
                          </TableCell>
                          {canSeeCosts && (
                            <TableCell className="text-right font-mono text-xs">
                              {formatCurrency(String(unitCost), symbol)}
                            </TableCell>
                          )}
                          <TableCell className="min-w-[200px]">
                            {!item.is_serialized ? (
                              <span className="text-xs text-muted-foreground">Bulk</span>
                            ) : (
                              <div className="flex max-h-20 flex-wrap gap-1 overflow-y-auto">
                                {availSerials.map((su) => {
                                  const selected = line.serial_numbers.includes(
                                    su.serial_number
                                  );
                                  return (
                                    <button
                                      key={su.id}
                                      type="button"
                                      onClick={() =>
                                        setDraftLines((prev) =>
                                          prev.map((l) => {
                                            if (l.item_id !== line.item_id) return l;
                                            const nextSns = selected
                                              ? l.serial_numbers.filter(
                                                  (s) => s !== su.serial_number
                                                )
                                              : [
                                                  ...l.serial_numbers,
                                                  su.serial_number,
                                                ];
                                            return {
                                              ...l,
                                              serial_numbers: nextSns,
                                              ...(nextSns.length > 0
                                                ? { quantity: String(nextSns.length), unit: null }
                                                : {}),
                                            };
                                          })
                                        )
                                      }
                                      className={`rounded border px-1.5 py-0.5 font-mono text-[11px] ${
                                        selected
                                          ? "border-primary bg-primary/15 font-semibold text-primary"
                                          : "border-input bg-background"
                                      }`}
                                    >
                                      {su.serial_number}
                                    </button>
                                  );
                                })}
                              </div>
                            )}
                          </TableCell>
                          <TableCell>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              onClick={() =>
                                setDraftLines((prev) =>
                                  prev.filter((l) => l.item_id !== line.item_id)
                                )
                              }
                            >
                              <Trash2 className="h-4 w-4 text-destructive" />
                            </Button>
                          </TableCell>
                        </TableRow>
                      );
                    })
                  )}
                </TableBody>
              </Table>
            </div>

            <div className="space-y-1">
              <Label>Transfer Notes</Label>
              <Textarea
                placeholder="Reason or carrier instructions..."
                value={transferNotes}
                onChange={(e) => setTransferNotes(e.target.value)}
              />
            </div>

            <label className="flex cursor-pointer items-center gap-2 rounded-md border p-3 text-xs font-medium">
              <input
                type="checkbox"
                checked={dispatchNow}
                onChange={(e) => setDispatchNow(e.target.checked)}
              />
              Dispatch immediately to 1210 Inventory In-Transit (deducts source warehouse stock right away)
            </label>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                !effectiveSourceLocId ||
                !effectiveDestLocId ||
                effectiveSourceLocId === effectiveDestLocId ||
                draftLines.length === 0 ||
                draftLines.some((l) => chosenProblem(l.batches, l.quantity) !== null) ||
                createScan.busy ||
                createMut.isPending
              }
              onClick={() => createMut.mutate()}
            >
              {createMut.isPending
                ? "Saving..."
                : dispatchNow
                  ? "Create & Dispatch Transfer"
                  : "Save Draft Transfer"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Receive In-Transit Stock Modal */}
      <Dialog
        open={Boolean(receiveTarget)}
        onOpenChange={(o) => !o && setReceiveTarget(null)}
      >
        <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              Receive Stock — {receiveTarget?.transfer_number}
            </DialogTitle>
            <DialogDescription>
              Use QuickBooks +/- controls or scan arriving item barcodes/serials to receive full or partial quantities into{" "}
              <strong>{receiveTarget?.dest_location_code}</strong> (recalculates destination WAC and clears 1210 In-Transit).
            </DialogDescription>
          </DialogHeader>
          {modalError && <Alert variant="destructive">{modalError}</Alert>}
          {receiveTarget && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <Label>Receipt Date</Label>
                  <Input
                    type="date"
                    value={receiveDate}
                    onChange={(e) => setReceiveDate(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label>Scan Arriving Barcode / Serial</Label>
                  <ScanBox scan={receiveScan} label="Scan an arriving barcode or serial" />
                </div>
              </div>
              <ScanNotice scan={receiveScan} />

              <div className="overflow-x-auto rounded-md border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Item</TableHead>
                      <TableHead className="text-right">In-Transit Rem</TableHead>
                      <TableHead className="w-40 text-center">Receive Qty (+/-)</TableHead>
                      <TableHead>In-Transit Serials</TableHead>
                      <TableHead className="text-right">Quick Fill</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {receiveTarget.lines
                      .filter((l) => Number(l.quantity_remaining) > 0)
                      .map((trLine) => {
                        const state = receiveLines.find(
                          (rl) => rl.transfer_line_id === trLine.id
                        );
                        const qtyVal = Number(state?.quantity_received ?? "0") || 0;
                        const maxRem = maxInUnit(
                          trLine.quantity_remaining,
                          state?.unit ?? null
                        );
                        const doneSet = new Set([
                          ...trLine.received_serials,
                          ...trLine.shortfall_serials,
                        ]);
                        const eligibleSerials = trLine.dispatched_serials.filter(
                          (sn) => !doneSet.has(sn)
                        );

                        return (
                          <TableRow key={trLine.id}>
                            <TableCell>
                              <div className="font-mono text-xs font-medium">
                                {trLine.item_sku}
                              </div>
                              <div className="text-xs">{trLine.item_name}</div>
                              {state && trLine.batches_remaining.length > 0 && qtyVal > 0 && (
                                <BatchChooser
                                  options={trLine.batches_remaining}
                                  automatic={
                                    trLine.batches_remaining.length === 1
                                      ? `Batch: ${trLine.batches_remaining[0].batch_no}`
                                      : "Batch: as sent, earliest expiry first"
                                  }
                                  chosen={state.batches}
                                  onChange={(batches) =>
                                    setReceiveLines((prev) =>
                                      prev.map((rl) =>
                                        rl.transfer_line_id === trLine.id ? { ...rl, batches } : rl
                                      )
                                    )
                                  }
                                  quantity={state.quantity_received}
                                  unit={state.unit}
                                  baseUnit={trLine.unit_of_measure}
                                />
                              )}
                            </TableCell>
                            <TableCell className="text-right font-mono text-xs">
                              {formatNumber(trLine.quantity_remaining)}{" "}
                              {trLine.unit_of_measure}
                            </TableCell>
                            <TableCell>
                              <div className="flex items-center justify-center gap-1">
                                <Button
                                  type="button"
                                  variant="outline"
                                  size="icon"
                                  className="h-8 w-8"
                                  onClick={() => {
                                    const next = Math.max(0, qtyVal - 1);
                                    setReceiveLines((prev) =>
                                      prev.map((rl) =>
                                        rl.transfer_line_id === trLine.id
                                          ? {
                                              ...rl,
                                              quantity_received: quantityText(next),
                                              serial_numbers: rl.serial_numbers.slice(
                                                0,
                                                next
                                              ),
                                            }
                                          : rl
                                      )
                                    );
                                  }}
                                >
                                  <Minus className="h-3.5 w-3.5" />
                                </Button>
                                <Input
                                  type="number"
                                  min="0"
                                  max={maxRem}
                                  className="h-8 w-16 text-right font-mono text-xs"
                                  value={state?.quantity_received ?? "0"}
                                  onChange={(e) => {
                                    const val = e.target.value;
                                    setReceiveLines((prev) =>
                                      prev.map((rl) =>
                                        rl.transfer_line_id === trLine.id
                                          ? { ...rl, quantity_received: val }
                                          : rl
                                      )
                                    );
                                  }}
                                />
                                <Button
                                  type="button"
                                  variant="outline"
                                  size="icon"
                                  className="h-8 w-8"
                                  onClick={() => {
                                    const next = Math.min(maxRem, qtyVal + 1);
                                    setReceiveLines((prev) =>
                                      prev.map((rl) =>
                                        rl.transfer_line_id === trLine.id
                                          ? { ...rl, quantity_received: quantityText(next) }
                                          : rl
                                      )
                                    );
                                  }}
                                >
                                  <Plus className="h-3.5 w-3.5" />
                                </Button>
                              </div>
                              <UnitPicker
                                units={receiveUnits.get(trLine.item_id)}
                                baseUnit={trLine.unit_of_measure}
                                value={state?.unit ?? null}
                                quantity={state?.quantity_received ?? "0"}
                                onChange={(unit) =>
                                  setReceiveLines((prev) =>
                                    prev.map((rl) =>
                                      rl.transfer_line_id === trLine.id
                                        ? { ...rl, unit, batches: null }
                                        : rl
                                    )
                                  )
                                }
                              />
                            </TableCell>
                            <TableCell className="min-w-[200px]">
                              {!trLine.is_serialized ? (
                                <span className="text-xs text-muted-foreground">Bulk</span>
                              ) : (
                                <div className="flex max-h-20 flex-wrap gap-1 overflow-y-auto">
                                  {eligibleSerials.map((sn) => {
                                    const sel =
                                      state?.serial_numbers.includes(sn) ?? false;
                                    return (
                                      <button
                                        key={sn}
                                        type="button"
                                        onClick={() =>
                                          setReceiveLines((prev) =>
                                            prev.map((rl) => {
                                              if (rl.transfer_line_id !== trLine.id)
                                                return rl;
                                              const nextSns = sel
                                                ? rl.serial_numbers.filter(
                                                    (s) => s !== sn
                                                  )
                                                : [...rl.serial_numbers, sn];
                                              return {
                                                ...rl,
                                                serial_numbers: nextSns,
                                                unit: null,
                                                quantity_received: String(
                                                  Math.min(
                                                    Number(trLine.quantity_remaining),
                                                    nextSns.length
                                                  )
                                                ),
                                              };
                                            })
                                          )
                                        }
                                        className={`rounded border px-1.5 py-0.5 font-mono text-[11px] ${
                                          sel
                                            ? "border-emerald-600 bg-emerald-50 font-semibold text-emerald-700"
                                            : "border-input bg-background"
                                        }`}
                                      >
                                        {sn}
                                      </button>
                                    );
                                  })}
                                </div>
                              )}
                            </TableCell>
                            <TableCell className="text-right">
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                className="text-xs"
                                onClick={() =>
                                  setReceiveLines((prev) =>
                                    prev.map((rl) =>
                                      rl.transfer_line_id === trLine.id
                                        ? {
                                            ...rl,
                                            ...allRemaining(trLine),
                                            serial_numbers: trLine.is_serialized
                                              ? eligibleSerials
                                              : [],
                                          }
                                        : rl
                                    )
                                  )
                                }
                              >
                                All
                              </Button>
                            </TableCell>
                          </TableRow>
                        );
                      })}
                  </TableBody>
                </Table>
              </div>

              <div className="space-y-1">
                <Label>Receiving Notes</Label>
                <Input
                  placeholder="Condition, dock, or packing slip note..."
                  value={receiveNotes}
                  onChange={(e) => setReceiveNotes(e.target.value)}
                />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setReceiveTarget(null)}>
              Cancel
            </Button>
            <Button
              disabled={
                receiveScan.busy ||
                receiveMut.isPending ||
                receiveLines.some((l) => chosenProblem(l.batches, l.quantity_received) !== null)
              }
              onClick={() => receiveMut.mutate()}
            >
              <CheckCircle2 className="h-4 w-4" />
              {receiveMut.isPending ? "Receiving..." : "Confirm Receipt & Update WAC"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Close Shortfall Modal */}
      <Dialog
        open={Boolean(shortfallTarget)}
        onOpenChange={(o) => !o && setShortfallTarget(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Close &amp; Write Off Shortfall — {shortfallTarget?.transfer_number}
            </DialogTitle>
            <DialogDescription>
              Unreceived quantities still in transit will be written off as{" "}
              <strong>Dr 5100 Inventory Adjustment &amp; Shrinkage / Cr 1210 Inventory In-Transit</strong>, and missing serial units will be marked scrapped.
            </DialogDescription>
          </DialogHeader>
          {modalError && <Alert variant="destructive">{modalError}</Alert>}
          <div className="space-y-1.5">
            <Label>Mandatory Shortfall Reason *</Label>
            <Textarea
              placeholder="e.g. Carrier reported carton damaged/lost in transit; insurance claim #..."
              value={shortfallReason}
              onChange={(e) => setShortfallReason(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShortfallTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={shortfallReason.trim().length < 3 || shortfallMut.isPending}
              onClick={() => shortfallMut.mutate()}
            >
              {shortfallMut.isPending ? "Closing..." : "Write Off Shortfall & Close"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Cancel / Return Modal */}
      <Dialog
        open={Boolean(cancelTarget)}
        onOpenChange={(o) => !o && setCancelTarget(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Cancel Transfer — {cancelTarget?.transfer_number}
            </DialogTitle>
            <DialogDescription>
              {cancelTarget?.status === "in_transit"
                ? `Returns dispatched stock back to ${cancelTarget.source_location_code} and reverses the 1210 In-Transit journal entry.`
                : "Marks this draft transfer as cancelled."}
            </DialogDescription>
          </DialogHeader>
          {modalError && <Alert variant="destructive">{modalError}</Alert>}
          <div className="space-y-1.5">
            <Label>Cancellation Reason</Label>
            <Textarea
              placeholder="Optional cancellation or return reason..."
              value={cancelReason}
              onChange={(e) => setCancelReason(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCancelTarget(null)}>
              Back
            </Button>
            <Button
              variant="destructive"
              disabled={cancelMut.isPending}
              onClick={() => cancelMut.mutate()}
            >
              {cancelMut.isPending ? "Cancelling..." : "Confirm Cancellation"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
