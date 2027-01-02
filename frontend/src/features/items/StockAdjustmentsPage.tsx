import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  ClipboardCheck,
  Clock,
  Minus,
  Plus,
  RotateCcw,
  ShieldAlert,
  SlidersHorizontal,
  Trash2,
  XCircle,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { BatchEntry, BatchSummary, StockBatchChooser } from "@/components/common/BatchPicker";
import { LocationSelectField } from "@/components/common/QuickAddSelects";
import { ScanBox, ScanNotice } from "@/components/common/ScanBox";
import { SerialInputList } from "@/components/common/SerialInputList";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import {
  AccountQuickAddSelect,
  ItemQuickAddSelect,
  PHYSICAL_ITEM_TYPES,
} from "@/components/common/QuickAddEntity";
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
import { isAdjustmentOffset, QUICK_ADD_SUBTYPES } from "@/lib/accounts";
import { COSTS_PERMISSION } from "@/lib/costs";
import { ApiError, apiRequest } from "@/lib/api";
import {
  chosenBody,
  chosenProblem,
  newTypedBatch,
  tracksBatches,
  typedBody,
  typedProblem,
  type ChosenBatches,
  type TypedBatch,
} from "@/lib/batches";
import { useOnBranchSwitch } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import { scannedQuantity, scanProblem, useScan, useWithScannedItems, type ScanMessage } from "@/lib/scan";
import { quantityText } from "@/lib/units";
import type {
  Account,
  Balance,
  BarcodeResolveResponse,
  ItemWithStock,
  Location,
  PaginatedResponse,
  SerialUnit,
  StockAdjustment,
  StockAdjustmentReason,
  StockAdjustmentReasonInfo,
} from "@/types/api";

interface DraftAdjustmentLine {
  item_id: string;
  counted_qty: string;
  decrease_mode: "decrease" | "defect_scrap";
  serial_numbers: string[];
  /** Goods out: null = the system chooses. */
  chosen: ChosenBatches;
  /** Goods in. */
  typed: TypedBatch[];
}

/** Quantity of a change as text, without floating point noise. */
const changeText = (diff: number) => String(Math.round(Math.abs(diff) * 10_000) / 10_000);

const REASON_LABELS: Record<StockAdjustmentReason, string> = {
  cycle_count: "Cycle Count / Physical Stocktake",
  damaged: "Damaged in Warehouse",
  defect_scrap: "Defective / Scrap Write-Off",
  found_stock: "Found / Unrecorded Stock",
  shrinkage: "Count shortage",
  expiry: "Expired",
  loss: "Lost or stolen",
  sample: "Sample / promotion",
  entry_correction: "Data Entry Correction",
  internal_use: "Internal use",
};

function statusVariant(
  status: string
): "warning" | "success" | "destructive" | "secondary" {
  if (status === "pending") return "warning";
  if (status === "approved") return "success";
  if (status === "rejected") return "destructive";
  return "secondary";
}

/** An adjustment made by a stock take can have thousands of lines, so the list sends only their
 * number and the stock take has the details. */
function CountAdjustmentLines({ adjustment }: { adjustment: StockAdjustment }) {
  const { hasPermission } = useAuth();
  const text = `${formatNumber(adjustment.line_count)} items from ${adjustment.stock_count_number ?? "a stock take"}`;
  return hasPermission("stock:count") || hasPermission("stock:count_approve") ? (
    <Link to={`/stock-counts/${adjustment.stock_count_id}`} className="text-primary hover:underline">
      {text}
    </Link>
  ) : (
    <span>{text}</span>
  );
}

export function StockAdjustmentsPage() {
  const { user, hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canRequest =
    hasPermission("stock:adjust_request") || hasPermission("stock:adjust");
  const canApprove = hasPermission("stock:adjust");
  const canSeeCosts = hasPermission(COSTS_PERMISSION);

  const [activeTab, setActiveTab] = useState("worksheet");
  // "Write off" on the Expiry Dates page opens the worksheet with one expired batch.
  const [searchParams, setSearchParams] = useSearchParams();
  const [writeOff, setWriteOff] = useState(() =>
    searchParams.get("reason") === "expiry" && searchParams.get("item")
      ? {
          itemId: searchParams.get("item") ?? "",
          batchId: searchParams.get("batch") ?? "",
          quantity: searchParams.get("quantity") ?? "",
        }
      : null
  );
  const [selectedLocId, setSelectedLocId] = useState(
    writeOff ? (searchParams.get("location") ?? "") : ""
  );
  const [reasonCategory, setReasonCategory] =
    useState<StockAdjustmentReason>(writeOff ? "expiry" : "cycle_count");
  const [offsetAccountId, setOffsetAccountId] = useState("");
  const [reasonNotes, setReasonNotes] = useState("");
  const [lines, setLines] = useState<DraftAdjustmentLine[]>([]);
  const [pickerItemId, setPickerItemId] = useState("");
  const [formBanner, setFormBanner] = useState<{
    kind: "success" | "destructive";
    text: string;
  } | null>(null);

  const [historyFilter, setHistoryFilter] = useState<string>("all");
  const [historySearch, setHistorySearch] = useState("");

  const [approveTarget, setApproveTarget] = useState<StockAdjustment | null>(null);
  const [approveNotes, setApproveNotes] = useState("");
  const [approveOffsetAccountId, setApproveOffsetAccountId] = useState("");
  const [rejectTarget, setRejectTarget] = useState<StockAdjustment | null>(null);
  const [rejectNotes, setRejectNotes] = useState("");
  const [reverseTarget, setReverseTarget] = useState<StockAdjustment | null>(null);
  const [reverseReason, setReverseReason] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: canRequest,
  });

  const locations = locationsQuery.data ?? [];
  const mainLoc = locations.find((l) => l.code === "MAIN") ?? locations[0];
  const effectiveLocationId = selectedLocId || mainLoc?.id || "";

  const itemsQuery = useQuery({
    queryKey: ["items", "adjustment-candidates"],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
    enabled: canRequest,
  });

  const balancesQuery = useQuery({
    queryKey: ["balances", { locationId: effectiveLocationId }],
    queryFn: () =>
      apiRequest<Balance[]>(
        effectiveLocationId
          ? `/inventory/balances?location_id=${effectiveLocationId}`
          : "/inventory/balances"
      ),
    enabled: canRequest && Boolean(effectiveLocationId),
  });

  const serialsQuery = useQuery({
    queryKey: ["serials", "in_stock"],
    queryFn: () => apiRequest<SerialUnit[]>("/serials?status_filter=in_stock"),
    enabled: canRequest,
  });

  const adjustmentsQuery = useQuery({
    queryKey: ["adjustments"],
    queryFn: () => apiRequest<StockAdjustment[]>("/inventory/adjustments?limit=200"),
    enabled: canRequest,
  });

  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts", "non-control"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: canRequest,
  });

  // Same rule as the server. A chosen account stays listed, so the select shows what is sent.
  const offsetAccounts = (onlyIncreases: boolean, chosenId: string) =>
    (accountsQuery.data ?? []).filter(
      (a) => a.id === chosenId || (a.is_active && isAdjustmentOffset(a, onlyIncreases))
    );

  // The server decides which account a reason posts to; another one can still be chosen.
  const reasonsQuery = useQuery({
    queryKey: ["adjustments", "reasons"],
    queryFn: () => apiRequest<StockAdjustmentReasonInfo[]>("/inventory/adjustment-reasons"),
    enabled: hasPermission("stock:adjust_request"),
  });
  const reasonInfo = (reason: StockAdjustmentReason) =>
    reasonsQuery.data?.find((r) => r.reason === reason);
  const defaultAccountLabel = (reason: StockAdjustmentReason) => {
    const info = reasonInfo(reason);
    return info?.account_code
      ? `${info.account_code} — ${info.account_name ?? ""} (default)`
      : "Default account of this reason";
  };
  const decreaseOnly = reasonInfo(reasonCategory)?.decrease_only ?? false;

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

  const balanceByItem = useMemo(() => {
    const map = new Map<string, Balance>();
    for (const b of balancesQuery.data ?? []) {
      map.set(b.item_id, b);
    }
    return map;
  }, [balancesQuery.data]);

  const draftOnlyIncreases =
    !decreaseOnly &&
    lines.length > 0 &&
    lines.every(
      (l) => Number(l.counted_qty) >= Number(balanceByItem.get(l.item_id)?.quantity_on_hand ?? "0")
    );

  const serialsByItemAtLocation = useMemo(() => {
    const map = new Map<string, SerialUnit[]>();
    for (const su of serialsQuery.data ?? []) {
      if (effectiveLocationId && su.current_location_id !== effectiveLocationId) continue;
      const list = map.get(su.item_id) ?? [];
      list.push(su);
      map.set(su.item_id, list);
    }
    return map;
  }, [serialsQuery.data, effectiveLocationId]);

  const addItemToWorksheet = (itemId: string, scannedSerial?: string) => {
    const bal = balanceByItem.get(itemId);
    const onHand = Number(bal?.quantity_on_hand ?? "0");

    setLines((prev) => {
      const existing = prev.find((l) => l.item_id === itemId);
      if (existing) {
        if (!scannedSerial || existing.serial_numbers.includes(scannedSerial)) {
          return prev;
        }
        const nextSerials = [...existing.serial_numbers, scannedSerial];
        const nextCounted = Math.max(0, onHand - nextSerials.length);
        return prev.map((l) =>
          l.item_id === itemId
            ? {
                ...l,
                counted_qty: quantityText(nextCounted),
                serial_numbers: nextSerials,
              }
            : l
        );
      }
      const initialCounted = scannedSerial
        ? quantityText(Math.max(0, onHand - 1))
        : String(Math.max(0, onHand)); // a count is never below zero
      return [
        ...prev,
        {
          item_id: itemId,
          counted_qty: initialCounted,
          decrease_mode:
            reasonCategory === "defect_scrap" || reasonCategory === "damaged"
              ? "defect_scrap"
              : "decrease",
          serial_numbers: scannedSerial ? [scannedSerial] : [],
          chosen: null,
          typed: [newTypedBatch()],
        },
      ];
    });
  };

  const writeOffItemQuery = useQuery({
    queryKey: ["item", writeOff?.itemId],
    queryFn: () => apiRequest<ItemWithStock>(`/items/${writeOff?.itemId}`),
    enabled: writeOff !== null && canRequest,
  });
  const writeOffItem = writeOffItemQuery.data;
  const writeOffBalances = balancesQuery.data;
  useEffect(() => {
    if (!writeOff || !writeOffItem || !writeOffBalances) return;
    const onHand = Number(
      writeOffBalances.find((b) => b.item_id === writeOff.itemId)?.quantity_on_hand ?? "0"
    );
    const quantity = Math.min(Number(writeOff.quantity) || 0, onHand);
    remember(writeOffItem);
    setLines([
      {
        item_id: writeOff.itemId,
        counted_qty: String(Math.round((onHand - quantity) * 10_000) / 10_000),
        decrease_mode: "decrease",
        serial_numbers: [],
        chosen: writeOff.batchId ? { [writeOff.batchId]: String(quantity) } : null,
        typed: [newTypedBatch()],
      },
    ]);
    setWriteOff(null);
    setSearchParams({}, { replace: true });
  }, [writeOff, writeOffItem, writeOffBalances, remember, setSearchParams]);

  // The counted quantities are about the stock of the old branch.
  useOnBranchSwitch(() => {
    setSelectedLocId("");
    setLines([]);
    setWriteOff(null);
  });

  const updateBatches = (
    itemId: string,
    patch: Partial<Pick<DraftAdjustmentLine, "chosen" | "typed">>
  ) => setLines((prev) => prev.map((l) => (l.item_id === itemId ? { ...l, ...patch } : l)));

  const onScan = (res: BarcodeResolveResponse, code: string): ScanMessage => {
    const problem = scanProblem(res, code);
    const item = res.item;
    if (problem || !item) return { kind: "destructive", text: problem ?? `${code} is not an item` };
    if (item.item_type === "service" || item.is_archived) {
      return {
        kind: "destructive",
        text: `'${item.sku}' is a service or archived item and cannot be stock-adjusted.`,
      };
    }
    if (!balancesQuery.data) {
      return { kind: "destructive", text: `${item.sku}: stock is still loading, scan again.` };
    }
    remember(item);
    if (res.serial) {
      const serial = res.serial.serial_number;
      if (
        res.serial.status !== "in_stock" ||
        (effectiveLocationId && res.serial.current_location_id !== effectiveLocationId)
      ) {
        return {
          kind: "destructive",
          text: `Serial ${serial} is not in stock at the selected location.`,
        };
      }
      addItemToWorksheet(item.id, serial);
      return { kind: "success", text: `Added serial ${serial} (${item.sku}) to worksheet.` };
    }
    addItemToWorksheet(item.id);
    // A scan never counts here: the counted quantity is typed.
    const { unit } = scannedQuantity(res);
    const pack = unit
      ? ` 1 ${unit.unit_code} = ${formatNumber(unit.unit_factor)} ${item.unit_of_measure}, enter the counted ${item.unit_of_measure}.`
      : "";
    return { kind: "success", text: `Added ${item.sku} (${item.name}) to worksheet.${pack}` };
  };
  const scan = useScan({ onScan, isSaving: () => submitRequestMut.isPending });

  const submitRequestMut = useMutation<StockAdjustment, ApiError>({
    mutationFn: () => {
      const prepared = lines
        .map((line) => {
          const item = itemById.get(line.item_id);
          const onHand = Number(balanceByItem.get(line.item_id)?.quantity_on_hand ?? "0");
          const counted = Number(line.counted_qty);
          const diff = counted - onHand;
          return { line, item, onHand, counted, diff };
        })
        .filter((x) => x.item && x.diff !== 0);

      if (prepared.length === 0) {
        throw new Error(
          "Adjust at least one item's New Qty so it differs from current Qty on Hand."
        );
      }

      const increase = decreaseOnly ? prepared.find((row) => row.diff > 0) : undefined;
      if (increase) {
        throw new Error(
          `"${REASON_LABELS[reasonCategory]}" can only take stock out. Lower the New Qty of ${increase.item?.sku}.`
        );
      }

      for (const row of prepared) {
        if (
          row.item?.is_serialized &&
          row.diff < 0 &&
          row.line.serial_numbers.length !== Math.abs(row.diff)
        ) {
          throw new Error(
            `Select the exact ${Math.abs(row.diff)} serial unit(s) being removed/scrapped for ${row.item.sku}.`
          );
        }
        if (!tracksBatches(row.item) || !row.item) continue;
        const problem =
          row.diff < 0
            ? chosenProblem(row.line.chosen, changeText(row.diff))
            : typedProblem(row.line.typed, row.item, changeText(row.diff));
        if (problem) throw new Error(`${row.item.sku}: ${problem}.`);
      }

      return apiRequest<StockAdjustment>("/inventory/adjustments", {
        method: "POST",
        body: JSON.stringify({
          location_id: effectiveLocationId || null,
          reason_category: reasonCategory,
          reason_notes: reasonNotes.trim(),
          offset_account_id: offsetAccountId || null,
          lines: prepared.map((row) => ({
            item_id: row.line.item_id,
            counted_qty: String(row.counted),
            direction: row.diff < 0 ? row.line.decrease_mode : "increase",
            serial_numbers: row.item?.is_serialized ? row.line.serial_numbers : [],
            batches: !tracksBatches(row.item)
              ? undefined
              : row.diff < 0
                ? chosenBody(row.line.chosen)
                : typedBody(
                    row.line.typed,
                    row.item ?? { track_batch: false, track_expiry: false },
                    changeText(row.diff)
                  ),
          })),
        }),
      });
    },
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ["adjustments"] });
      setLines([]);
      setReasonNotes("");
      setFormBanner({
        kind: "success",
        text: `Adjustment request ${created.reference_code} submitted for Admin approval (live stock unchanged until approved).`,
      });
      setActiveTab("pending");
    },
    onError: (err) => {
      setFormBanner({ kind: "destructive", text: err.message });
    },
  });

  const approveMut = useMutation<StockAdjustment, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<StockAdjustment>(`/inventory/adjustments/${id}/approve`, {
        method: "POST",
        body: JSON.stringify({
          decision_notes: approveNotes.trim() || null,
          offset_account_id: approveOffsetAccountId || null,
        }),
      }),
    onSuccess: (approved) => {
      queryClient.invalidateQueries({ queryKey: ["adjustments"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["item"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["serials"] });
      queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
      queryClient.invalidateQueries({ queryKey: ["accounting"] });
      setApproveTarget(null);
      setApproveNotes("");
      setApproveOffsetAccountId("");
      setActionError(null);
      setFormBanner({
        kind: "success",
        text: canSeeCosts
          ? `Approved and posted ${approved.reference_code} (${formatCurrency(approved.total_cost_impact, symbol)} value impact).`
          : `Approved and posted ${approved.reference_code}.`,
      });
    },
    onError: (err) => setActionError(err.message),
  });

  const reverseMut = useMutation<StockAdjustment, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<StockAdjustment>(`/inventory/adjustments/${id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reason: reverseReason.trim() }),
      }),
    onSuccess: (rev) => {
      queryClient.invalidateQueries({ queryKey: ["adjustments"] });
      queryClient.invalidateQueries({ queryKey: ["items"] });
      queryClient.invalidateQueries({ queryKey: ["item"] });
      queryClient.invalidateQueries({ queryKey: ["balances"] });
      queryClient.invalidateQueries({ queryKey: ["movements"] });
      queryClient.invalidateQueries({ queryKey: ["serials"] });
      queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
      queryClient.invalidateQueries({ queryKey: ["accounting"] });
      setReverseTarget(null);
      setReverseReason("");
      setActionError(null);
      setFormBanner({
        kind: "success",
        text: `Reversed adjustment ${rev.reference_code} (stock & GL balances restored).`,
      });
    },
    onError: (err) => setActionError(err.message),
  });

  const rejectMut = useMutation<StockAdjustment, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<StockAdjustment>(`/inventory/adjustments/${id}/reject`, {
        method: "POST",
        body: JSON.stringify({ decision_notes: rejectNotes.trim() }),
      }),
    onSuccess: (rejected) => {
      queryClient.invalidateQueries({ queryKey: ["adjustments"] });
      queryClient.invalidateQueries({ queryKey: ["audit-logs"] });
      setRejectTarget(null);
      setRejectNotes("");
      setActionError(null);
      setFormBanner({
        kind: "success",
        text: `Rejected adjustment request ${rejected.reference_code} (no stock changed).`,
      });
    },
    onError: (err) => setActionError(err.message),
  });

  const cancelMut = useMutation<StockAdjustment, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<StockAdjustment>(`/inventory/adjustments/${id}/cancel`, {
        method: "POST",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["adjustments"] });
    },
  });

  if (!canRequest) {
    return (
      <div className="space-y-4">
        <h1 className="text-xl font-semibold tracking-tight">Stock Adjustments</h1>
        <Alert variant="destructive">
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4" />
            <span>
              Controlled Access: Only Inventory Managers (request) and Administrators (approve) can access Stock Adjustments.
            </span>
          </div>
        </Alert>
      </div>
    );
  }

  const allAdjustments = adjustmentsQuery.data ?? [];
  const pendingList = allAdjustments.filter((a) => a.status === "pending");
  const approvedList = allAdjustments.filter((a) => a.status === "approved");
  const netApprovedImpact = approvedList.reduce(
    (sum, a) => sum + Number(a.total_cost_impact || 0),
    0
  );
  const shrinkageWriteOffValue = approvedList.reduce(
    (sum, a) => sum + Number(a.loss_value || 0),
    0
  );

  const historyList = allAdjustments.filter((a) => {
    if (a.status === "pending") return false;
    if (historyFilter !== "all" && a.status !== historyFilter) return false;
    const q = historySearch.trim().toLowerCase();
    if (!q) return true;
    return (
      a.reference_code.toLowerCase().includes(q) ||
      a.reason_notes.toLowerCase().includes(q) ||
      a.requested_by_username.toLowerCase().includes(q) ||
      (a.stock_count_number ?? "").toLowerCase().includes(q) ||
      a.lines.some(
        (l) =>
          l.item_sku.toLowerCase().includes(q) ||
          l.item_name.toLowerCase().includes(q)
      )
    );
  });

  const worksheetSummary = lines.reduce(
    (acc, line) => {
      const item = itemById.get(line.item_id);
      if (!item) return acc;
      const onHand = Number(balanceByItem.get(line.item_id)?.quantity_on_hand ?? "0");
      const counted = Number(line.counted_qty);
      if (Number.isNaN(counted)) return acc;
      const diff = counted - onHand;
      if (diff !== 0) {
        acc.changedLines += 1;
        acc.netQtyDelta += diff;
        acc.netCostImpact += diff * Number(item.unit_cost || 0);
      }
      return acc;
    },
    { changedLines: 0, netQtyDelta: 0, netCostImpact: 0 }
  );

  const selectedElsewhereIds = new Set(lines.map((l) => l.item_id));
  const availablePickerItems = physicalItems.filter((i) => !selectedElsewhereIds.has(i.id));

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <SlidersHorizontal className="h-5 w-5 text-primary" />
            Stock Adjustments
          </h1>
        </div>
        <Link to="/movements">
          <Button variant="outline" size="sm">
            View Full Stock Ledger
          </Button>
        </Link>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <Card>
          <CardHeader className="pb-1">
            <CardDescription>Pending Admin Approvals</CardDescription>
            <CardTitle className="flex items-center gap-2 text-2xl font-mono">
              {pendingList.length}
              {pendingList.length > 0 && (
                <Badge variant="warning" className="font-sans text-xs">
                  Action Required
                </Badge>
              )}
            </CardTitle>
          </CardHeader>
        </Card>
        {canSeeCosts && (
          <Card>
            <CardHeader className="pb-1">
              <CardDescription>Approved Write-Offs / Reductions</CardDescription>
              <CardTitle className="text-2xl font-mono text-destructive">
                -{formatCurrency(shrinkageWriteOffValue, symbol)}
              </CardTitle>
            </CardHeader>
          </Card>
        )}
        {canSeeCosts && (
          <Card>
            <CardHeader className="pb-1">
              <CardDescription>Net Approved Value Impact</CardDescription>
              <CardTitle className="text-2xl font-mono">
                {netApprovedImpact >= 0 ? "+" : ""}
                {formatCurrency(netApprovedImpact, symbol)}
              </CardTitle>
            </CardHeader>
          </Card>
        )}
      </div>

      {writeOffItemQuery.isError && (
        <Alert variant="destructive">{writeOffItemQuery.error.message}</Alert>
      )}
      {formBanner && (
        <Alert variant={formBanner.kind}>{formBanner.text}</Alert>
      )}

      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList>
          <TabsTrigger value="worksheet">
            New Adjustment Worksheet
          </TabsTrigger>
          <TabsTrigger value="pending" className="gap-1.5">
            Pending Approvals
            {pendingList.length > 0 && (
              <Badge variant="warning" className="px-1.5 py-0 font-mono text-[11px]">
                {pendingList.length}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger value="history">
            Adjustment Register ({allAdjustments.length - pendingList.length})
          </TabsTrigger>
        </TabsList>

        <TabsContent value="worksheet" className="space-y-4">

          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="text-base">Adjustment Document Details</CardTitle>
            </CardHeader>
            <CardContent className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1.5">
                <Label>Storage Location *</Label>
                <LocationSelectField
                  value={effectiveLocationId}
                  onChange={(locId) => {
                    setSelectedLocId(locId);
                    setLines((prev) =>
                      prev.map((l) => ({ ...l, serial_numbers: [], chosen: null }))
                    );
                  }}
                  locations={locations}
                />
              </div>
              <div className="space-y-1.5">
                <Label>Reason *</Label>
                <Select
                  value={reasonCategory}
                  onChange={(e) => {
                    const nextReason = e.target.value as StockAdjustmentReason;
                    setReasonCategory(nextReason);
                    // "Expired" offers other batches than the other reasons.
                    setLines((all) => all.map((l) => ({ ...l, chosen: null })));
                  }}
                >
                  {(Object.keys(REASON_LABELS) as StockAdjustmentReason[]).map((k) => (
                    <option key={k} value={k}>
                      {REASON_LABELS[k]}
                    </option>
                  ))}
                </Select>
                {decreaseOnly && (
                  <p className="text-xs text-muted-foreground">This reason only takes stock out.</p>
                )}
              </div>
              <div className="space-y-1.5">
                <Label>Offset Account</Label>
                <AccountQuickAddSelect
                  allowedSubtypes={QUICK_ADD_SUBTYPES.adjustmentOffset}
                  value={offsetAccountId}
                  onChange={(v) => setOffsetAccountId(v)}
                >
                  <option value="">{defaultAccountLabel(reasonCategory)}</option>
                  {offsetAccounts(draftOnlyIncreases, offsetAccountId).map((acc) => (
                    <option key={acc.id} value={acc.id}>
                      {acc.code} — {acc.name}
                    </option>
                  ))}
                </AccountQuickAddSelect>
              </div>
              <div className="space-y-1.5">
                <Label>Memo *</Label>
                <Input
                  placeholder="Reason for this adjustment"
                  value={reasonNotes}
                  onChange={(e) => setReasonNotes(e.target.value)}
                />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3">
              <CardTitle className="text-base">Items to Count / Adjust</CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex flex-wrap gap-2">
                <ScanBox scan={scan} label="Scan an item barcode, SKU or serial number" />

                <div className="flex flex-1 gap-2 min-w-[280px]">
                  <ItemQuickAddSelect
                    allowedTypes={PHYSICAL_ITEM_TYPES}
                    value={pickerItemId}
                    onChange={(v) => setPickerItemId(v)}
                  >
                    <option value="">Select physical item to add...</option>
                    {availablePickerItems.map((it) => {
                      const onHand = balanceByItem.get(it.id)?.quantity_on_hand ?? "0";
                      return (
                        <option key={it.id} value={it.id}>
                          {it.sku} — {it.name} (On Hand: {formatNumber(onHand)} {it.unit_of_measure})
                        </option>
                      );
                    })}
                  </ItemQuickAddSelect>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={!pickerItemId}
                    onClick={() => {
                      if (!pickerItemId) return;
                      addItemToWorksheet(pickerItemId);
                      setPickerItemId("");
                    }}
                  >
                    <Plus className="h-4 w-4" />
                    Add Line
                  </Button>
                </div>
              </div>

              <ScanNotice scan={scan} />

              <div className="overflow-x-auto rounded-md border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Item</TableHead>
                      <TableHead className="text-right">Qty on Hand</TableHead>
                      <TableHead className="w-32 text-right">New Qty</TableHead>
                      <TableHead className="w-32 text-right">Change (+/-)</TableHead>
                      <TableHead className="w-40">Adjustment Type</TableHead>
                      <TableHead>Serial Numbers / Batches</TableHead>
                      {canSeeCosts && (
                        <TableHead className="text-right">Value Impact</TableHead>
                      )}
                      <TableHead className="w-12" />
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {lines.length === 0 ? (
                      <TableRow>
                        <TableCell
                          colSpan={canSeeCosts ? 8 : 7}
                          className="py-8 text-center text-sm text-muted-foreground"
                        >
                          Scan an item or choose one above to start your quantity adjustment worksheet.
                        </TableCell>
                      </TableRow>
                    ) : (
                      lines.map((line) => {
                        const item = itemById.get(line.item_id);
                        if (!item) return null;
                        const bal = balanceByItem.get(line.item_id);
                        const onHand = Number(bal?.quantity_on_hand ?? "0");
                        const reserved = Number(bal?.quantity_reserved ?? "0");
                        const counted = Number(line.counted_qty);
                        const diff = Number.isNaN(counted) ? 0 : counted - onHand;
                        const costImpact = diff * Number(item.unit_cost || 0);
                        const availableSerials =
                          serialsByItemAtLocation.get(line.item_id) ?? [];

                        return (
                          <TableRow key={line.item_id} className="align-top">
                            <TableCell>
                              <div className="font-mono text-xs font-medium">{item.sku}</div>
                              <div className="text-xs font-medium">{item.name}</div>
                              {item.is_serialized && (
                                <Badge variant="outline" className="mt-1 text-[10px]">
                                  Serialized
                                </Badge>
                              )}
                            </TableCell>
                            <TableCell className="text-right font-mono text-xs">
                              <div>
                                {formatNumber(String(onHand))} {item.unit_of_measure}
                              </div>
                              {reserved > 0 && (
                                <div className="text-[11px] text-amber-700">
                                  ({formatNumber(String(reserved))} reserved)
                                </div>
                              )}
                            </TableCell>
                            <TableCell>
                              <div className="flex items-center gap-1">
                                <Button
                                  type="button"
                                  variant="outline"
                                  size="icon"
                                  className="h-8 w-8 shrink-0"
                                  title="Decrease Qty (-)"
                                  onClick={() => {
                                    const nextVal = Math.max(
                                      0,
                                      (Number.isNaN(counted) ? onHand : counted) - 1
                                    );
                                    setLines((prev) =>
                                      prev.map((l) =>
                                        l.item_id === line.item_id
                                          ? {
                                              ...l,
                                              counted_qty: quantityText(nextVal),
                                              serial_numbers: [],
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
                                  min="0"
                                  step={
                                    item.is_serialized || item.whole_units_only
                                      ? "1"
                                      : "any"
                                  }
                                  className="h-8 w-20 text-right font-mono text-xs"
                                  value={line.counted_qty}
                                  onChange={(e) => {
                                    const nextVal = e.target.value;
                                    setLines((prev) =>
                                      prev.map((l) =>
                                        l.item_id === line.item_id
                                          ? { ...l, counted_qty: nextVal, serial_numbers: [] }
                                          : l
                                      )
                                    );
                                  }}
                                />
                                <Button
                                  type="button"
                                  variant="outline"
                                  size="icon"
                                  className="h-8 w-8 shrink-0"
                                  title="Increase Qty (+)"
                                  onClick={() => {
                                    const nextVal =
                                      (Number.isNaN(counted) ? onHand : counted) + 1;
                                    setLines((prev) =>
                                      prev.map((l) =>
                                        l.item_id === line.item_id
                                          ? {
                                              ...l,
                                              counted_qty: quantityText(nextVal),
                                              serial_numbers: [],
                                            }
                                          : l
                                      )
                                    );
                                  }}
                                >
                                  <Plus className="h-3.5 w-3.5" />
                                </Button>
                              </div>
                            </TableCell>
                            <TableCell>
                              <Input
                                type="number"
                                step={
                                  item.is_serialized || item.whole_units_only
                                    ? "1"
                                    : "any"
                                }
                                className={`h-8 text-right font-mono text-xs ${
                                  diff > 0
                                    ? "text-emerald-700"
                                    : diff < 0
                                      ? "text-destructive"
                                      : ""
                                }`}
                                value={Number.isNaN(counted) ? "0" : quantityText(diff)}
                                onChange={(e) => {
                                  const delta = Number(e.target.value || "0");
                                  const nextCounted = Math.max(0, onHand + delta);
                                  setLines((prev) =>
                                    prev.map((l) =>
                                      l.item_id === line.item_id
                                        ? {
                                            ...l,
                                            counted_qty: quantityText(nextCounted),
                                            serial_numbers: [],
                                          }
                                        : l
                                    )
                                  );
                                }}
                              />
                            </TableCell>
                            <TableCell>
                              {diff === 0 ? (
                                <Badge variant="secondary" className="text-[11px]">
                                  No Change
                                </Badge>
                              ) : diff > 0 ? (
                                <Badge variant="success" className="text-[11px]">
                                  + Increase
                                </Badge>
                              ) : (
                                <Select
                                  className="h-8 text-xs"
                                  value={line.decrease_mode}
                                  onChange={(e) => {
                                    const mode = e.target.value as
                                      | "decrease"
                                      | "defect_scrap";
                                    setLines((prev) =>
                                      prev.map((l) =>
                                        l.item_id === line.item_id
                                          ? { ...l, decrease_mode: mode }
                                          : l
                                      )
                                    );
                                  }}
                                >
                                  <option value="decrease">Decrease (-)</option>
                                  <option value="defect_scrap">Defect / Scrap (-)</option>
                                </Select>
                              )}
                            </TableCell>
                            <TableCell className="min-w-[230px]">
                              {tracksBatches(item) ? (
                                diff === 0 ? (
                                  <span className="text-xs text-muted-foreground">
                                    Change Qty first
                                  </span>
                                ) : diff > 0 ? (
                                  <BatchEntry
                                    rows={line.typed}
                                    flags={item}
                                    quantity={changeText(diff)}
                                    unit={item.unit_of_measure}
                                    onChange={(typed) => updateBatches(item.id, { typed })}
                                  />
                                ) : (
                                  <StockBatchChooser
                                    itemId={item.id}
                                    locationId={effectiveLocationId}
                                    expired={reasonCategory === "expiry" ? "only" : "show"}
                                    automatic={
                                      reasonCategory === "expiry"
                                        ? "Batch: expired ones only"
                                        : "Batch: earliest expiry first, expired included"
                                    }
                                    chosen={line.chosen}
                                    onChange={(chosen) => updateBatches(item.id, { chosen })}
                                    quantity={changeText(diff)}
                                    unit={null}
                                    baseUnit={item.unit_of_measure}
                                  />
                                )
                              ) : !item.is_serialized ? (
                                <span className="text-xs text-muted-foreground">
                                  Bulk quantity
                                </span>
                              ) : diff === 0 ? (
                                <span className="text-xs text-muted-foreground">
                                  Change Qty first
                                </span>
                              ) : diff > 0 ? (
                                <SerialInputList
                                  serials={line.serial_numbers}
                                  onChange={(snList) =>
                                    setLines((prev) =>
                                      prev.map((l) =>
                                        l.item_id === line.item_id
                                          ? { ...l, serial_numbers: snList }
                                          : l
                                      )
                                    )
                                  }
                                  expectedQuantity={diff}
                                  helperText="Scan new S/Ns or leave blank to auto-generate."
                                />
                              ) : (
                                <div className="space-y-1">
                                  <div className="text-[11px] font-medium text-muted-foreground">
                                    Select exact {Math.abs(diff)} unit(s): (
                                    {line.serial_numbers.length}/{Math.abs(diff)})
                                  </div>
                                  <div className="flex max-h-24 flex-wrap gap-1 overflow-y-auto">
                                    {availableSerials.length === 0 ? (
                                      <span className="text-xs text-destructive">
                                        No in-stock serials at this location
                                      </span>
                                    ) : (
                                      availableSerials.map((su) => {
                                        const selected = line.serial_numbers.includes(
                                          su.serial_number
                                        );
                                        return (
                                          <button
                                            key={su.id}
                                            type="button"
                                            onClick={() =>
                                              setLines((prev) =>
                                                prev.map((l) => {
                                                  if (l.item_id !== line.item_id) return l;
                                                  const exists = l.serial_numbers.includes(
                                                    su.serial_number
                                                  );
                                                  return {
                                                    ...l,
                                                    serial_numbers: exists
                                                      ? l.serial_numbers.filter(
                                                          (s) => s !== su.serial_number
                                                        )
                                                      : [
                                                          ...l.serial_numbers,
                                                          su.serial_number,
                                                        ],
                                                  };
                                                })
                                              )
                                            }
                                            className={`rounded border px-1.5 py-0.5 font-mono text-[11px] transition-colors ${
                                              selected
                                                ? "border-destructive bg-destructive/15 text-destructive font-semibold"
                                                : "border-input bg-background hover:bg-accent"
                                            }`}
                                          >
                                            {su.serial_number}
                                          </button>
                                        );
                                      })
                                    )}
                                  </div>
                                </div>
                              )}
                            </TableCell>
                            {canSeeCosts && (
                              <TableCell
                                className={`text-right font-mono text-xs ${
                                  costImpact < 0
                                    ? "text-destructive"
                                    : costImpact > 0
                                      ? "text-emerald-700"
                                      : "text-muted-foreground"
                                }`}
                              >
                                {costImpact >= 0 ? "+" : ""}
                                {formatCurrency(costImpact, symbol)}
                              </TableCell>
                            )}
                            <TableCell>
                              <Button
                                type="button"
                                variant="ghost"
                                size="icon"
                                onClick={() =>
                                  setLines((prev) =>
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

              <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border bg-muted/40 p-3">
                <div className="flex flex-wrap gap-6 text-sm">
                  <div>
                    <span className="text-muted-foreground">Adjusted Lines: </span>
                    <span className="font-mono font-semibold">
                      {worksheetSummary.changedLines}
                    </span>
                  </div>
                  <div>
                    <span className="text-muted-foreground">Net Qty Delta: </span>
                    <span className="font-mono font-semibold">
                      {worksheetSummary.netQtyDelta >= 0 ? "+" : ""}
                      {formatNumber(String(worksheetSummary.netQtyDelta))}
                    </span>
                  </div>
                  {canSeeCosts && (
                    <div>
                      <span className="text-muted-foreground">Est. Financial Impact: </span>
                      <span
                        className={`font-mono font-semibold ${
                          worksheetSummary.netCostImpact < 0 ? "text-destructive" : ""
                        }`}
                      >
                        {worksheetSummary.netCostImpact >= 0 ? "+" : ""}
                        {formatCurrency(worksheetSummary.netCostImpact, symbol)}
                      </span>
                    </div>
                  )}
                </div>
                <Button
                  type="button"
                  disabled={
                    worksheetSummary.changedLines === 0 ||
                    reasonNotes.trim().length < 5 ||
                    scan.busy ||
                    submitRequestMut.isPending
                  }
                  onClick={() => submitRequestMut.mutate()}
                >
                  <ClipboardCheck className="h-4 w-4" />
                  {submitRequestMut.isPending
                    ? "Submitting Request..."
                    : "Submit Adjustment Request"}
                </Button>
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="pending" className="space-y-4">
          {pendingList.length === 0 ? (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                No pending adjustment requests waiting for review.
              </CardContent>
            </Card>
          ) : (
            pendingList.map((adj) => {
              const costVal = Number(adj.total_cost_impact || 0);
              const isSelfRequest = adj.requested_by === user?.id;
              return (
                <Card key={adj.id}>
                  <CardHeader className="pb-3">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <CardTitle className="font-mono text-base">
                            {adj.reference_code}
                          </CardTitle>
                          <Badge variant="warning">Pending Approval</Badge>
                          <Badge variant="outline">
                            {adj.location_code} — {adj.location_name}
                          </Badge>
                          <Badge variant="secondary">
                            {REASON_LABELS[adj.reason_category] ?? adj.reason_category}
                          </Badge>
                          {adj.offset_account_code && (
                            <Badge variant="outline" className="font-mono text-[11px]">
                              GL: {adj.offset_account_code}
                            </Badge>
                          )}
                        </div>
                        <CardDescription>
                          Requested by <strong>{adj.requested_by_username}</strong> on{" "}
                          {new Date(adj.requested_at).toLocaleString()} —{" "}
                          <span className="text-foreground">{adj.reason_notes}</span>
                        </CardDescription>
                      </div>
                      {canSeeCosts && (
                        <div className="text-right">
                          <div className="text-xs text-muted-foreground">Est. Cost Impact</div>
                          <div
                            className={`font-mono text-lg font-bold ${
                              costVal < 0 ? "text-destructive" : "text-emerald-700"
                            }`}
                          >
                            {costVal >= 0 ? "+" : ""}
                            {formatCurrency(adj.total_cost_impact, symbol)}
                          </div>
                        </div>
                      )}
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>Item</TableHead>
                          <TableHead className="text-right">System Qty</TableHead>
                          <TableHead className="text-right">Counted Qty</TableHead>
                          <TableHead className="text-right">Variance</TableHead>
                          <TableHead>Action</TableHead>
                          <TableHead>Serial Numbers</TableHead>
                          {canSeeCosts && (
                            <TableHead className="text-right">Cost Impact</TableHead>
                          )}
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {adj.lines.map((line) => {
                          const signed =
                            line.direction === "increase"
                              ? Number(line.quantity)
                              : -Number(line.quantity);
                          return (
                            <TableRow key={line.id}>
                              <TableCell>
                                <span className="font-mono text-xs font-medium">
                                  {line.item_sku}
                                </span>{" "}
                                — <span className="text-xs">{line.item_name}</span>
                                <BatchSummary batches={line.batches} unit={line.unit_of_measure} />
                              </TableCell>
                              <TableCell className="text-right font-mono text-xs">
                                {formatNumber(line.system_qty_snapshot)}{" "}
                                {line.unit_of_measure}
                              </TableCell>
                              <TableCell className="text-right font-mono text-xs">
                                {line.counted_qty !== null
                                  ? `${formatNumber(line.counted_qty)} ${line.unit_of_measure}`
                                  : "—"}
                              </TableCell>
                              <TableCell
                                className={`text-right font-mono text-xs font-semibold ${
                                  signed < 0 ? "text-destructive" : "text-emerald-700"
                                }`}
                              >
                                {signed >= 0 ? "+" : ""}
                                {formatNumber(String(signed))} {line.unit_of_measure}
                              </TableCell>
                              <TableCell className="text-xs capitalize">
                                {line.direction.replace("_", " / ")}
                              </TableCell>
                              <TableCell className="font-mono text-xs text-muted-foreground">
                                {line.serial_numbers.length > 0
                                  ? line.serial_numbers.join(", ")
                                  : line.is_serialized
                                    ? "(Auto / FIFO)"
                                    : "Bulk"}
                              </TableCell>
                              {canSeeCosts && (
                                <TableCell
                                  className={`text-right font-mono text-xs ${
                                    Number(line.line_cost_impact) < 0
                                      ? "text-destructive"
                                      : "text-emerald-700"
                                  }`}
                                >
                                  {Number(line.line_cost_impact) >= 0 ? "+" : ""}
                                  {formatCurrency(line.line_cost_impact, symbol)}
                                </TableCell>
                              )}
                            </TableRow>
                          );
                        })}
                      </TableBody>
                    </Table>

                    <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                      <div className="text-xs text-muted-foreground">
                        {!canApprove ? (
                          <span className="inline-flex items-center gap-1">
                            <Clock className="h-3.5 w-3.5" />
                            Waiting for Administrator review before stock changes.
                          </span>
                        ) : isSelfRequest ? (
                          <span className="text-amber-700">
                            Requested by you — if another Admin account is active, they must approve this request.
                          </span>
                        ) : (
                          <span>Ready for Administrator verification &amp; ledger posting.</span>
                        )}
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {(isSelfRequest || canApprove) && (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            disabled={cancelMut.isPending}
                            onClick={() => cancelMut.mutate(adj.id)}
                          >
                            Withdraw
                          </Button>
                        )}
                        {canApprove && (
                          <>
                            <Button
                              type="button"
                              variant="destructive"
                              size="sm"
                              onClick={() => {
                                setActionError(null);
                                setRejectNotes("");
                                setRejectTarget(adj);
                              }}
                            >
                              <XCircle className="h-3.5 w-3.5" />
                              Reject
                            </Button>
                            <Button
                              type="button"
                              size="sm"
                              onClick={() => {
                                setActionError(null);
                                setApproveNotes("");
                                setApproveOffsetAccountId(adj.offset_account_id ?? "");
                                setApproveTarget(adj);
                              }}
                            >
                              <CheckCircle2 className="h-3.5 w-3.5" />
                              Approve &amp; Post
                            </Button>
                          </>
                        )}
                      </div>
                    </div>
                  </CardContent>
                </Card>
              );
            })
          )}
        </TabsContent>

        <TabsContent value="history" className="space-y-4">
          <Card>
            <CardContent className="grid grid-cols-1 gap-3 pt-4 sm:grid-cols-3">
              <Input
                placeholder="Search Ref # (QST-ADJ-...), SKU, user, or memo..."
                value={historySearch}
                onChange={(e) => setHistorySearch(e.target.value)}
                className="sm:col-span-2"
              />
              <Select
                value={historyFilter}
                onChange={(e) => setHistoryFilter(e.target.value)}
              >
                <option value="all">All Completed Statuses</option>
                <option value="approved">Approved (Posted)</option>
                <option value="reversed">Reversed</option>
                <option value="rejected">Rejected</option>
                <option value="cancelled">Withdrawn / Cancelled</option>
              </Select>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Ref #</TableHead>
                    <TableHead>Date</TableHead>
                    <TableHead>Location</TableHead>
                    <TableHead>Reason &amp; Memo</TableHead>
                    <TableHead>Items Adjusted</TableHead>
                    {canSeeCosts && (
                      <TableHead className="text-right">Cost Impact</TableHead>
                    )}
                    <TableHead>Status</TableHead>
                    <TableHead>Requested / Reviewed By</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {historyList.length === 0 ? (
                    <TableRow>
                      <TableCell
                        colSpan={canSeeCosts ? 8 : 7}
                        className="py-8 text-center text-sm text-muted-foreground"
                      >
                        No completed stock adjustments found.
                      </TableCell>
                    </TableRow>
                  ) : (
                    historyList.map((adj) => (
                      <TableRow key={adj.id}>
                        <TableCell className="font-mono text-xs font-medium">
                          {adj.reference_code}
                        </TableCell>
                        <TableCell data-sort={adj.requested_at} className="text-xs text-muted-foreground">
                          {new Date(adj.requested_at).toLocaleString()}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {adj.location_code}
                        </TableCell>
                        <TableCell className="max-w-xs text-xs">
                          <div className="font-medium">
                            {REASON_LABELS[adj.reason_category] ?? adj.reason_category}
                            {adj.offset_account_code && (
                              <span className="ml-1.5 font-mono text-[11px] text-primary">
                                [GL {adj.offset_account_code}]
                              </span>
                            )}
                          </div>
                          <div className="text-muted-foreground">{adj.reason_notes}</div>
                          {adj.decision_notes && (
                            <div className="mt-0.5 text-[11px] italic text-muted-foreground">
                              Review note: {adj.decision_notes}
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="text-xs">
                          {adj.stock_count_id && <CountAdjustmentLines adjustment={adj} />}
                          {adj.lines.map((l) => (
                            <div key={l.id} className="font-mono">
                              {l.direction === "increase" ? "+" : "-"}
                              {formatNumber(l.quantity)} {l.unit_of_measure}{" "}
                              <Link
                                to={`/inventory/${l.item_id}`}
                                className="text-primary hover:underline"
                              >
                                {l.item_sku}
                              </Link>
                              {l.serial_numbers.length > 0 && (
                                <span className="text-muted-foreground">
                                  {" "}
                                  ({l.serial_numbers.join(", ")})
                                </span>
                              )}
                              <BatchSummary batches={l.batches} unit={l.unit_of_measure} />
                            </div>
                          ))}
                        </TableCell>
                        {canSeeCosts && (
                          <TableCell
                            className={`text-right font-mono text-xs ${
                              Number(adj.total_cost_impact) < 0
                                ? "text-destructive"
                                : "text-emerald-700"
                            }`}
                          >
                            {Number(adj.total_cost_impact) >= 0 ? "+" : ""}
                            {formatCurrency(adj.total_cost_impact, symbol)}
                          </TableCell>
                        )}
                        <TableCell>
                          <Badge variant={statusVariant(adj.status)} className="capitalize">
                            {adj.status}
                          </Badge>
                          {canApprove && adj.status === "approved" && (
                            <div className="mt-1">
                              <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                className="h-6 px-2 text-xs text-destructive"
                                onClick={() => {
                                  setActionError(null);
                                  setReverseReason("");
                                  setReverseTarget(adj);
                                }}
                              >
                                <RotateCcw className="h-3 w-3" />
                                Reverse
                              </Button>
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="text-xs">
                          <div>Req: {adj.requested_by_username}</div>
                          {adj.approved_by_username && (
                            <div className="text-emerald-700">
                              App: {adj.approved_by_username}
                            </div>
                          )}
                          {adj.reversed_by_username && (
                            <div className="text-amber-700">
                              Rev: {adj.reversed_by_username}
                            </div>
                          )}
                          {adj.rejected_by_username && (
                            <div className="text-destructive">
                              Rej: {adj.rejected_by_username}
                            </div>
                          )}
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      {/* Approve Confirmation Dialog */}
      <Dialog
        open={Boolean(approveTarget)}
        onOpenChange={(o) => !o && setApproveTarget(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Approve &amp; Post Adjustment — {approveTarget?.reference_code}
            </DialogTitle>
            <DialogDescription>
              This will permanently record ledger movements and update stock balances at{" "}
              <strong>{approveTarget?.location_code}</strong>.
            </DialogDescription>
          </DialogHeader>
          {actionError && <Alert variant="destructive">{actionError}</Alert>}
          {approveTarget && (
            <div className="space-y-3 text-sm">
              <div className="rounded-md border bg-muted/40 p-3">
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Requested by:</span>
                  <span className="font-medium">{approveTarget.requested_by_username}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Lines:</span>
                  <span className="font-mono">{approveTarget.lines.length}</span>
                </div>
                {canSeeCosts && (
                  <div className="flex justify-between">
                    <span className="text-muted-foreground">Total Financial Impact:</span>
                    <span
                      className={`font-mono font-bold ${
                        Number(approveTarget.total_cost_impact) < 0
                          ? "text-destructive"
                          : "text-emerald-700"
                      }`}
                    >
                      {Number(approveTarget.total_cost_impact) >= 0 ? "+" : ""}
                      {formatCurrency(approveTarget.total_cost_impact, symbol)}
                    </span>
                  </div>
                )}
              </div>
              <div className="space-y-1.5">
                <Label>Offset Account</Label>
                <AccountQuickAddSelect
                  allowedSubtypes={QUICK_ADD_SUBTYPES.adjustmentOffset}
                  value={approveOffsetAccountId}
                  onChange={(v) => setApproveOffsetAccountId(v)}
                >
                  <option value="">{defaultAccountLabel(approveTarget.reason_category)}</option>
                  {offsetAccounts(
                    approveTarget.lines.every((l) => l.direction === "increase"),
                    approveOffsetAccountId
                  ).map((acc) => (
                    <option key={acc.id} value={acc.id}>
                      {acc.code} — {acc.name}
                    </option>
                  ))}
                </AccountQuickAddSelect>
              </div>
              <div className="space-y-1.5">
                <Label>Administrator Verification Note (optional)</Label>
                <Textarea
                  placeholder="Optional verification or sign-off note..."
                  value={approveNotes}
                  onChange={(e) => setApproveNotes(e.target.value)}
                />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setApproveTarget(null)}>
              Cancel
            </Button>
            <Button
              disabled={!approveTarget || approveMut.isPending}
              onClick={() => approveTarget && approveMut.mutate(approveTarget.id)}
            >
              {approveMut.isPending ? "Posting..." : "Confirm & Post Stock Adjustment"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Reject Confirmation Dialog */}
      <Dialog
        open={Boolean(rejectTarget)}
        onOpenChange={(o) => !o && setRejectTarget(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Reject Adjustment Request — {rejectTarget?.reference_code}
            </DialogTitle>
            <DialogDescription>
              Stock balances will remain unchanged. Explain why this request is rejected.
            </DialogDescription>
          </DialogHeader>
          {actionError && <Alert variant="destructive">{actionError}</Alert>}
          <div className="space-y-1.5">
            <Label>Rejection Reason *</Label>
            <Textarea
              placeholder="e.g. Recount shelf A2 — missing units found in QC tray..."
              value={rejectNotes}
              onChange={(e) => setRejectNotes(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRejectTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={
                !rejectTarget || rejectNotes.trim().length < 3 || rejectMut.isPending
              }
              onClick={() => rejectTarget && rejectMut.mutate(rejectTarget.id)}
            >
              {rejectMut.isPending ? "Rejecting..." : "Reject Request"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Reverse Approved Adjustment Dialog */}
      <Dialog
        open={Boolean(reverseTarget)}
        onOpenChange={(o) => !o && setReverseTarget(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Reverse Posted Adjustment — {reverseTarget?.reference_code}
            </DialogTitle>
            <DialogDescription>
              Creates compensating stock &amp; GL reversal entries restoring balances prior to{" "}
              <strong>{reverseTarget?.reference_code}</strong>.
            </DialogDescription>
          </DialogHeader>
          {actionError && <Alert variant="destructive">{actionError}</Alert>}
          <div className="space-y-1.5">
            <Label>Reversal Reason *</Label>
            <Textarea
              placeholder="e.g. Counted pallets in staging bay, returning to stock..."
              value={reverseReason}
              onChange={(e) => setReverseReason(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setReverseTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={
                !reverseTarget || reverseReason.trim().length < 3 || reverseMut.isPending
              }
              onClick={() => reverseTarget && reverseMut.mutate(reverseTarget.id)}
            >
              {reverseMut.isPending ? "Reversing..." : "Confirm & Reverse Adjustment"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
