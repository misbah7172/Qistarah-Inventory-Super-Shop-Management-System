import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  CreditCard,
  Eye,
  Plus,
  Receipt,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import {
  AttachmentPicker,
  AttachmentsPanel,
  uploadAttachments,
} from "@/components/common/Attachments";
import { BranchBadge } from "@/components/common/BranchBadge";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { AccountQuickAddSelect, PartyQuickAddSelect } from "@/components/common/QuickAddEntity";
import { QUICK_ADD_SUBTYPES, moneyAccounts } from "@/lib/accounts";
import { useOwnDrawerAccount } from "@/features/pos/cashApi";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import {
  baseQuantity,
  entryUnit,
  formatQuantity,
  lineFields,
  priceInUnit,
  quantityInUnit,
  quantityText,
  typedPrice,
  type LineUnit,
} from "@/lib/units";
import type {
  Account,
  PayablesReconciliationOut,
  PaymentMethod,
  PurchaseOrderDetail,
  PurchaseOrderSummary,
  UnitEntry,
  VendorBillDetail,
  VendorBillSummary,
  VendorPaymentOut,
  VendorSummary,
} from "@/types/api";

interface BillDraftRow {
  key: string;
  po_receipt_line_id: string | null;
  po_item_id: string | null;
  /** Item of a purchase order line; its pack units can be used. */
  item_id: string | null;
  base_unit: string;
  account_id: string;
  description: string;
  /** Base units. */
  unbilled_max: number | null;
  /** Per base unit. */
  expected_cost: string | null;
  /** Quantity and price in `unit`. */
  quantity: string;
  unit_price: string;
  unit: LineUnit;
}

/** Open quantity of an order or receipt line, in the unit it was typed in when that is exact. */
function openQuantity(
  base: string | number,
  unitCost: string | null,
  entry: UnitEntry | null
): Pick<BillDraftRow, "quantity" | "unit_price" | "unit"> {
  const unit = entryUnit(entry);
  const quantity = quantityInUnit(base, unit);
  return quantity !== null && unit
    ? { quantity, unit_price: typedPrice(unitCost, entry) ?? "", unit }
    : { quantity: quantityText(Number(base)), unit_price: unitCost ?? "", unit: null };
}

const CONTROL_SUBTYPES = new Set([
  "inventory",
  "accounts_receivable",
  "accounts_payable",
  "grni",
  "prepaid_unreceived",
  "vendor_advance",
  "opening_balance_equity",
]);

function billStatusVariant(
  s: string
): "default" | "secondary" | "success" | "warning" | "destructive" | "outline" {
  switch (s) {
    case "paid":
      return "success";
    case "partially_paid":
      return "warning";
    case "posted":
      return "default";
    case "reversed":
      return "destructive";
    default:
      return "secondary";
  }
}

export function VendorBillsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { hasPermission, canViewAllBranches } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canWrite = hasPermission("payables:write");
  const canPost = hasPermission("payables:post");
  const canOverride = hasPermission("payables:override_discrepancy");

  const [statusFilter, setStatusFilter] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [detailBillId, setDetailBillId] = useState<string | null>(null);
  const [reverseTarget, setReverseTarget] = useState<{
    kind: "bill" | "payment";
    id: string;
    label: string;
  } | null>(null);
  const [reverseReason, setReverseReason] = useState("");

  // Create Bill state
  const [vendorId, setVendorId] = useState("");
  const [poId, setPoId] = useState("");
  const [vendorInvNo, setVendorInvNo] = useState("");
  const [billDate, setBillDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [billNotes, setBillNotes] = useState("");
  const [postImmediately, setPostImmediately] = useState(false);
  const [applyAdvances, setApplyAdvances] = useState(true);
  const [allowOverride, setAllowOverride] = useState(false);
  const [overrideReason, setOverrideReason] = useState("");
  const [lines, setLines] = useState<BillDraftRow[]>([]);
  const [billFiles, setBillFiles] = useState<File[]>([]);
  const [billUploadErrors, setBillUploadErrors] = useState<string[]>([]);
  // Opened from a PO (e.g. right after receiving goods): load its unbilled lines once ready.
  const [autoLoadPo, setAutoLoadPo] = useState(false);
  // Bill just posted with an open balance: offer to pay it now.
  const [payPrompt, setPayPrompt] = useState<VendorBillSummary | null>(null);

  // Post Draft modal state (for discrepancy override)
  const [postTarget, setPostTarget] = useState<VendorBillSummary | null>(null);
  const [postOverride, setPostOverride] = useState(false);
  const [postOverrideReason, setPostOverrideReason] = useState("");
  const [postApplyAdvances, setPostApplyAdvances] = useState(true);

  // Record Payment modal state
  const [payOpen, setPayOpen] = useState(false);
  const [payVendorId, setPayVendorId] = useState("");
  const [payAccountId, setPayAccountId] = useState("");
  const [payMethod, setPayMethod] = useState<PaymentMethod>("bank_transfer");
  const [payDate, setPayDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [payRef, setPayRef] = useState("");
  const [payNotes, setPayNotes] = useState("");
  const [allocMap, setAllocMap] = useState<Record<string, string>>({});

  const billsQuery = useQuery({
    queryKey: ["payables", "bills", statusFilter],
    queryFn: () =>
      apiRequest<VendorBillSummary[]>(
        `/payables/bills${statusFilter ? `?status_filter=${encodeURIComponent(statusFilter)}` : ""}`
      ),
  });

  const paymentsQuery = useQuery({
    queryKey: ["payables", "payments"],
    queryFn: () => apiRequest<VendorPaymentOut[]>("/payables/payments"),
  });

  const reconcileQuery = useQuery({
    queryKey: ["payables", "reconcile"],
    queryFn: () => apiRequest<PayablesReconciliationOut>("/payables/reconcile"),
    // Company-wide check: needs branches:all (the endpoint is 403 otherwise).
    enabled: canViewAllBranches,
  });

  const vendorsQuery = useQuery({
    queryKey: ["payables", "vendors"],
    queryFn: () => apiRequest<VendorSummary[]>("/payables/vendors"),
  });

  const posQuery = useQuery({
    queryKey: ["purchase-orders"],
    queryFn: () => apiRequest<PurchaseOrderSummary[]>("/purchase-orders"),
    enabled: createOpen || Boolean(postTarget?.purchase_order_id),
  });

  const poDetailQuery = useQuery({
    queryKey: ["purchase-order", poId],
    queryFn: () => apiRequest<PurchaseOrderDetail>(`/purchase-orders/${poId}`),
    enabled: createOpen && Boolean(poId),
  });

  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
  });

  const detailQuery = useQuery({
    queryKey: ["payables", "bill", detailBillId],
    queryFn: () => apiRequest<VendorBillDetail>(`/payables/bills/${detailBillId}`),
    enabled: Boolean(detailBillId),
  });

  // Handle shortcut query params (?poId=...&vendorId=...) from PO or Vendor page
  useEffect(() => {
    const qpBillId = searchParams.get("billId");
    if (qpBillId) {
      setDetailBillId(qpBillId);
      setSearchParams({}, { replace: true });
      return;
    }
    const qpPoId = searchParams.get("poId");
    const qpVendorId = searchParams.get("vendorId");
    if (qpPoId || qpVendorId) {
      setVendorId(qpVendorId ?? "");
      setPoId(qpPoId ?? "");
      setVendorInvNo(searchParams.get("invoiceRef") ?? "");
      setLines([]);
      setPostImmediately(canPost);
      setAutoLoadPo(Boolean(qpPoId));
      setBillFiles([]);
      setCreateOpen(true);
      setSearchParams({}, { replace: true });
    }
  }, [searchParams, setSearchParams, canPost]);

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["payables"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["purchase-orders"] });
    queryClient.invalidateQueries({ queryKey: ["purchase-order"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
  };

  const ownDrawer = useOwnDrawerAccount();
  const bankAccounts = moneyAccounts(accountsQuery.data, ownDrawer);
  const directAccounts = (accountsQuery.data ?? []).filter(
    (a) => a.is_active && !CONTROL_SUBTYPES.has(a.account_subtype)
  );

  const itemUnits = useItemUnits(
    lines.flatMap((l) => (l.item_id ? [l.item_id] : [])),
    createOpen
  );

  const loadUnbilledPoReceipts = () => {
    const po = poDetailQuery.data;
    if (!po) return;
    const loaded: BillDraftRow[] = [];
    for (const rec of po.receipts) {
      for (const rl of rec.lines) {
        const unbilled = Number(rl.quantity_unbilled);
        if (unbilled > 0) {
          loaded.push({
            key: rl.id,
            po_receipt_line_id: rl.id,
            po_item_id: rl.po_item_id,
            item_id: rl.item_id,
            base_unit: po.items.find((pi) => pi.id === rl.po_item_id)?.unit_of_measure ?? "",
            account_id: "",
            description: `${rl.item_sku} — ${rl.item_name} (${rec.receipt_number})`,
            unbilled_max: unbilled,
            // PO costs are null without costs:read: the user types the bill price.
            expected_cost: rl.unit_cost ?? null,
            ...openQuantity(rl.quantity_unbilled, rl.unit_cost, rl.entry),
          });
        }
      }
    }
    if (loaded.length === 0) {
      for (const pi of po.items) {
        const rem = Number(pi.quantity_ordered) - Number(pi.quantity_billed);
        if (rem > 0) {
          loaded.push({
            key: pi.id,
            po_receipt_line_id: null,
            po_item_id: pi.id,
            item_id: pi.item_id,
            base_unit: pi.unit_of_measure,
            account_id: "",
            description: `${pi.item_sku} — ${pi.item_name} (Unreceived PO line)`,
            unbilled_max: 0,
            expected_cost: pi.unit_cost ?? null,
            ...openQuantity(rem, pi.unit_cost, pi.entry),
          });
        }
      }
    }
    setLines(loaded);
  };

  useEffect(() => {
    if (autoLoadPo && createOpen && poDetailQuery.data?.id === poId) {
      setAutoLoadPo(false);
      loadUnbilledPoReceipts();
    }
    // loadUnbilledPoReceipts only reads poDetailQuery.data, which is already a dependency.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoLoadPo, createOpen, poDetailQuery.data, poId]);

  const addDirectLine = () => {
    const fallbackAcc =
      directAccounts.find((a) => a.code === "6000")?.id ?? directAccounts[0]?.id ?? "";
    setLines((prev) => [
      ...prev,
      {
        key: `direct-${Date.now()}-${prev.length}`,
        po_receipt_line_id: null,
        po_item_id: null,
        item_id: null,
        base_unit: "",
        account_id: fallbackAcc,
        description: "",
        unbilled_max: null,
        expected_cost: null,
        quantity: "1",
        unit_price: "0.00",
        unit: null,
      },
    ]);
  };

  const poAdvanceAvailable = Number(poDetailQuery.data?.advance_available ?? 0);
  const postTargetPo = (posQuery.data ?? []).find((p) => p.id === postTarget?.purchase_order_id);
  const postAdvanceAvailable = Number(postTargetPo?.advance_available ?? 0);

  const hasDraftQtyDisc = lines.some(
    (l) => l.unbilled_max !== null && baseQuantity(l.quantity, l.unit) > l.unbilled_max
  );

  const createBillMut = useMutation<VendorBillDetail, ApiError>({
    mutationFn: async () => {
      const bill = await apiRequest<VendorBillDetail>("/payables/bills", {
        method: "POST",
        body: JSON.stringify({
          vendor_id: vendorId,
          purchase_order_id: poId || null,
          vendor_invoice_number: vendorInvNo.trim() || null,
          bill_date: billDate || null,
          notes: billNotes.trim() || null,
          post_immediately: postImmediately,
          apply_po_advances: applyAdvances,
          allow_discrepancy_override: allowOverride,
          discrepancy_override_reason: allowOverride ? overrideReason.trim() || null : null,
          lines: lines.map((l) => ({
            po_receipt_line_id: l.po_receipt_line_id,
            po_item_id: l.po_item_id,
            account_id: l.po_receipt_line_id || l.po_item_id ? null : l.account_id,
            description: l.description.trim() || null,
            ...lineFields(
              { unit: l.unit, quantity: l.quantity, price: l.unit_price },
              { quantity: "quantity", price: "unit_price" }
            ),
          })),
        }),
      });
      // Invoice images / PDFs are attached once the bill exists.
      setBillUploadErrors(
        billFiles.length > 0 ? await uploadAttachments("vendor_bill", bill.id, billFiles) : []
      );
      return bill;
    },
    onSuccess: (bill) => {
      setCreateOpen(false);
      setAutoLoadPo(false);
      setBillFiles([]);
      if (bill.status !== "draft" && Number(bill.balance_due) > 0 && canPost) {
        setPayPrompt(bill);
      }
      setLines([]);
      setVendorInvNo("");
      setBillNotes("");
      setAllowOverride(false);
      setOverrideReason("");
      invalidateAll();
    },
  });

  const postDraftMut = useMutation<VendorBillDetail, ApiError>({
    mutationFn: () =>
      apiRequest<VendorBillDetail>(`/payables/bills/${postTarget?.id}/post`, {
        method: "POST",
        body: JSON.stringify({
          allow_discrepancy_override: postOverride,
          discrepancy_override_reason: postOverride ? postOverrideReason.trim() || null : null,
          apply_po_advances: postApplyAdvances,
        }),
      }),
    onSuccess: (bill) => {
      if (Number(bill.balance_due) > 0 && canPost) setPayPrompt(bill);
      setPostTarget(null);
      setPostOverride(false);
      setPostOverrideReason("");
      setPostApplyAdvances(true);
      invalidateAll();
    },
  });

  const deleteDraftMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/payables/bills/${id}`, { method: "DELETE" }),
    onSuccess: invalidateAll,
  });

  const createPayMut = useMutation<VendorPaymentOut, ApiError>({
    mutationFn: () => {
      const allocs = Object.entries(allocMap)
        .filter(([, amt]) => Number(amt) > 0)
        .map(([bill_id, amount_applied]) => ({ bill_id, amount_applied }));
      return apiRequest<VendorPaymentOut>("/payables/payments", {
        method: "POST",
        body: JSON.stringify({
          vendor_id: payVendorId,
          payment_date: payDate || null,
          payment_account_id: payAccountId || null,
          payment_method: payMethod,
          reference_number: payRef.trim() || null,
          notes: payNotes.trim() || null,
          allocations: allocs,
        }),
      });
    },
    onSuccess: () => {
      setPayOpen(false);
      setAllocMap({});
      setPayRef("");
      setPayNotes("");
      invalidateAll();
    },
  });

  const reverseMut = useMutation<unknown, ApiError>({
    mutationFn: () => {
      if (!reverseTarget) throw new Error("No target");
      const url =
        reverseTarget.kind === "bill"
          ? `/payables/bills/${reverseTarget.id}/reverse`
          : `/payables/payments/${reverseTarget.id}/reverse`;
      return apiRequest(url, {
        method: "POST",
        body: JSON.stringify({ reason: reverseReason.trim() }),
      });
    },
    onSuccess: () => {
      setReverseTarget(null);
      setReverseReason("");
      invalidateAll();
    },
  });

  const openPayDialog = (bill?: VendorBillSummary) => {
    const vId = bill?.vendor_id ?? "";
    setPayVendorId(vId);
    setPayAccountId(bankAccounts.find((a) => a.code === "1010")?.id ?? bankAccounts[0]?.id ?? "");
    setPayMethod("bank_transfer");
    setPayRef("");
    setPayNotes("");
    setAllocMap(bill ? { [bill.id]: bill.balance_due } : {});
    setPayOpen(true);
  };

  const bills = billsQuery.data ?? [];
  const rec = reconcileQuery.data;
  const openVendorBills = bills.filter(
    (b) =>
      b.vendor_id === payVendorId &&
      (b.status === "posted" || b.status === "partially_paid") &&
      Number(b.balance_due) > 0
  );
  const vendorPos = (posQuery.data ?? []).filter(
    (p) => (!vendorId || p.vendor_id === vendorId) && p.status !== "cancelled" && p.status !== "draft"
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Receipt className="h-5 w-5" />
            Vendor Bills &amp; Payables
          </h1>
        </div>
        <div className="flex flex-wrap gap-2">
          {canPost && (
            <Button variant="outline" onClick={() => openPayDialog()}>
              <CreditCard className="h-4 w-4" />
              Record Bill Payment
            </Button>
          )}
          {canWrite && (
            <Button
              onClick={() => {
                setVendorId("");
                setPoId("");
                setLines([]);
                setPostImmediately(canPost);
                setBillFiles([]);
      setCreateOpen(true);
              }}
            >
              <Plus className="h-4 w-4" />
              New Vendor Bill
            </Button>
          )}
        </div>
      </div>

      {billUploadErrors.length > 0 && (
        <Alert variant="warning">
          Bill saved, but some files were not attached (open the bill to retry):
          {billUploadErrors.map((e) => (
            <div key={e}>{e}</div>
          ))}
        </Alert>
      )}

      {rec && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-3 text-xs">
          <Badge variant={rec.is_ap_reconciled ? "success" : "destructive"} className="gap-1">
            {rec.is_ap_reconciled ? (
              <ShieldCheck className="h-3.5 w-3.5" />
            ) : (
              <ShieldAlert className="h-3.5 w-3.5" />
            )}
            AP Control (2000): {formatCurrency(rec.ap_gl_balance, symbol)} vs Subledger{" "}
            {formatCurrency(rec.subledger_ap_balance, symbol)}
          </Badge>
          <Badge variant={rec.is_grni_reconciled ? "success" : "destructive"} className="gap-1">
            {rec.is_grni_reconciled ? (
              <ShieldCheck className="h-3.5 w-3.5" />
            ) : (
              <ShieldAlert className="h-3.5 w-3.5" />
            )}
            GRNI (2100): {formatCurrency(rec.grni_gl_balance, symbol)} vs Unbilled Receipts{" "}
            {formatCurrency(rec.unbilled_receipts_value, symbol)}
          </Badge>
          {(Number(rec.clearing_gl_balance) !== 0 ||
            Number(rec.billed_not_received_value) !== 0) && (
            <Badge variant={rec.is_clearing_reconciled ? "success" : "destructive"} className="gap-1">
              {rec.is_clearing_reconciled ? (
                <ShieldCheck className="h-3.5 w-3.5" />
              ) : (
                <ShieldAlert className="h-3.5 w-3.5" />
              )}
              Unbilled Clearing: {formatCurrency(rec.clearing_gl_balance, symbol)} vs Billed, Not
              Received {formatCurrency(rec.billed_not_received_value, symbol)}
            </Badge>
          )}
          {(Number(rec.advances_gl_balance) !== 0 || Number(rec.open_advances_balance) !== 0) && (
            <Badge variant={rec.is_advances_reconciled ? "success" : "destructive"} className="gap-1">
              {rec.is_advances_reconciled ? (
                <ShieldCheck className="h-3.5 w-3.5" />
              ) : (
                <ShieldAlert className="h-3.5 w-3.5" />
              )}
              Advances (1450): {formatCurrency(rec.advances_gl_balance, symbol)} vs Open Advances{" "}
              {formatCurrency(rec.open_advances_balance, symbol)}
            </Badge>
          )}
        </div>
      )}

      <Tabs defaultValue="bills">
        <TabsList>
          <TabsTrigger value="bills">Vendor Bills ({bills.length})</TabsTrigger>
          <TabsTrigger value="payments">
            Bill Payments ({(paymentsQuery.data ?? []).length})
          </TabsTrigger>
        </TabsList>

        <TabsContent value="bills" className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <Select
              className="w-48"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="">All Bill Statuses</option>
              <option value="draft">Draft</option>
              <option value="posted">Posted</option>
              <option value="partially_paid">Partially Paid</option>
              <option value="paid">Paid</option>
              <option value="reversed">Reversed</option>
            </Select>
          </div>

          <Card>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Bill #</TableHead>
                    <TableHead>Vendor / Inv Ref</TableHead>
                    <TableHead>PO</TableHead>
                    <TableHead>Dates</TableHead>
                    <TableHead>Status &amp; Match</TableHead>
                    <TableHead className="text-right">Total</TableHead>
                    <TableHead className="text-right">Balance Due</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {bills.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={8} className="py-8 text-center text-muted-foreground">
                        No vendor bills created yet.
                      </TableCell>
                    </TableRow>
                  ) : (
                    bills.map((b) => (
                      <TableRow key={b.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          {b.bill_number}
                          <BranchBadge code={b.branch_code} />
                        </TableCell>
                        <TableCell>
                          <div className="font-medium">{b.vendor_name}</div>
                          {b.vendor_invoice_number && (
                            <div className="font-mono text-xs text-muted-foreground">
                              Ref: {b.vendor_invoice_number}
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {b.po_number ?? "Direct GL"}
                        </TableCell>
                        <TableCell className="text-xs font-mono">
                          <div>{b.bill_date}</div>
                          <div className="text-muted-foreground">Due: {b.due_date}</div>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-wrap gap-1">
                            <Badge variant={billStatusVariant(b.status)} className="capitalize">
                              {b.status.replace(/_/g, " ")}
                            </Badge>
                            {b.has_discrepancy && (
                              <Badge variant="warning" title={b.discrepancy_notes ?? ""}>
                                Discrepancy
                              </Badge>
                            )}
                          </div>
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {formatCurrency(b.total, symbol)}
                        </TableCell>
                        <TableCell className="text-right font-mono font-semibold">
                          {formatCurrency(b.balance_due, symbol)}
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex items-center gap-1">
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => setDetailBillId(b.id)}
                            >
                              <Eye className="h-3.5 w-3.5" />
                            </Button>
                            {canPost && b.status === "draft" && (
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => {
                                  setPostTarget(b);
                                  setPostOverride(false);
                                  setPostOverrideReason("");
                                }}
                              >
                                <CheckCircle2 className="h-3.5 w-3.5" />
                                Post
                              </Button>
                            )}
                            {canPost &&
                              (b.status === "posted" || b.status === "partially_paid") &&
                              Number(b.balance_due) > 0 && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => openPayDialog(b)}
                                >
                                  Pay
                                </Button>
                              )}
                            {canWrite && b.status === "draft" && (
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive"
                                onClick={() => deleteDraftMut.mutate(b.id)}
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
                            )}
                            {canPost && b.status === "posted" && Number(b.amount_paid) === 0 && (
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive"
                                onClick={() =>
                                  setReverseTarget({
                                    kind: "bill",
                                    id: b.id,
                                    label: b.bill_number,
                                  })
                                }
                              >
                                <RotateCcw className="h-3.5 w-3.5" />
                              </Button>
                            )}
                          </div>
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="payments">
          <Card>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Payment #</TableHead>
                    <TableHead>Vendor</TableHead>
                    <TableHead>Date / Method</TableHead>
                    <TableHead>Paid From</TableHead>
                    <TableHead>Applied Bills</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">Amount</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(paymentsQuery.data ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={8} className="py-8 text-center text-muted-foreground">
                        No vendor bill payments recorded yet.
                      </TableCell>
                    </TableRow>
                  ) : (
                    (paymentsQuery.data ?? []).map((p) => (
                      <TableRow key={p.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          {p.payment_number}
                          <BranchBadge code={p.branch_code} />
                        </TableCell>
                        <TableCell>{p.vendor_name}</TableCell>
                        <TableCell className="text-xs">
                          <div className="font-mono">{p.payment_date}</div>
                          <div className="capitalize text-muted-foreground">
                            {p.payment_method.replace(/_/g, " ")}
                            {p.reference_number ? ` • ${p.reference_number}` : ""}
                          </div>
                        </TableCell>
                        <TableCell className="text-xs">
                          {p.payment_account_code} — {p.payment_account_name}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {p.allocations
                            .map(
                              (a) => `${a.bill_number} (${formatCurrency(a.amount_applied, symbol)})`
                            )
                            .join(", ")}
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={p.status === "reversed" ? "destructive" : "success"}
                            className="capitalize"
                          >
                            {p.status}
                          </Badge>
                        </TableCell>
                        <TableCell className="text-right font-mono font-semibold">
                          {formatCurrency(p.total_amount, symbol)}
                        </TableCell>
                        <TableCell className="text-right">
                          {canPost && p.status === "posted" && (
                            <Button
                              size="sm"
                              variant="ghost"
                              className="text-destructive"
                              onClick={() =>
                                setReverseTarget({
                                  kind: "payment",
                                  id: p.id,
                                  label: p.payment_number,
                                })
                              }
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
        </TabsContent>
      </Tabs>

      {/* Create Vendor Bill Dialog */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Create Vendor Bill</DialogTitle>
            <DialogDescription>
              Match unbilled Purchase Order receipts (clears GRNI) or record direct GL expense
              bills into Accounts Payable.
            </DialogDescription>
          </DialogHeader>
          {createBillMut.isError && (
            <Alert variant="destructive">{createBillMut.error.message}</Alert>
          )}
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
              <div className="space-y-1 sm:col-span-2">
                <Label>Vendor *</Label>
                <PartyQuickAddSelect
                  partyType="vendor"
                  value={vendorId}
                  onChange={(v) => {
                    setVendorId(v);
                    setPoId("");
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
                <Label>Bill Date</Label>
                <Input
                  type="date"
                  value={billDate}
                  onChange={(e) => setBillDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Vendor Invoice #</Label>
                <Input
                  value={vendorInvNo}
                  onChange={(e) => setVendorInvNo(e.target.value)}
                  placeholder="SUP-INV-001"
                />
                <AttachmentPicker files={billFiles} onChange={setBillFiles} />
              </div>
            </div>

            <div className="flex flex-wrap items-end gap-3 rounded-md border bg-muted/30 p-3">
              <div className="flex-1 space-y-1">
                <Label>Match to Purchase Order (Optional)</Label>
                <Select value={poId} onChange={(e) => setPoId(e.target.value)}>
                  <option value="">Direct Non-PO Bill...</option>
                  {vendorPos.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.po_number} — {p.supplier_name} ({p.status.replace(/_/g, " ")})
                    </option>
                  ))}
                </Select>
              </div>
              <Button
                type="button"
                variant="outline"
                disabled={!poDetailQuery.data}
                onClick={loadUnbilledPoReceipts}
              >
                Load Unbilled PO Receipts
              </Button>
              <Button type="button" variant="outline" onClick={addDirectLine}>
                <Plus className="h-4 w-4" />
                Add GL Line
              </Button>
            </div>

            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Description / Match</TableHead>
                  <TableHead className="w-48">GL Account (Direct)</TableHead>
                  <TableHead className="w-28 text-right">Qty</TableHead>
                  <TableHead className="w-32 text-right">Unit Price</TableHead>
                  <TableHead className="w-28 text-right">Line Total</TableHead>
                  <TableHead className="w-10" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {lines.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={6} className="py-6 text-center text-xs text-muted-foreground">
                      Load unbilled PO receipts above or add a direct GL line.
                    </TableCell>
                  </TableRow>
                ) : (
                  lines.map((ln, i) => (
                    <TableRow key={ln.key}>
                      <TableCell>
                        <Input
                          value={ln.description}
                          onChange={(e) =>
                            setLines((prev) =>
                              prev.map((x, idx) =>
                                idx === i ? { ...x, description: e.target.value } : x
                              )
                            )
                          }
                        />
                        {ln.unbilled_max !== null && (
                          <div className="mt-1 flex flex-wrap gap-2 text-[11px] text-muted-foreground">
                            <span>
                              Unbilled Recv: {formatNumber(ln.unbilled_max)}
                              {ln.unit && ` ${ln.base_unit}`}
                            </span>
                            {ln.expected_cost && (
                              <span>
                                Receipt Cost: {formatCurrency(ln.expected_cost, symbol)}
                                {ln.unit && ` / ${ln.base_unit}`}
                              </span>
                            )}
                            {baseQuantity(ln.quantity, ln.unit) > ln.unbilled_max && (
                              <Badge variant="warning">Qty Discrepancy</Badge>
                            )}
                          </div>
                        )}
                      </TableCell>
                      <TableCell>
                        {ln.po_receipt_line_id || ln.po_item_id ? (
                          <span className="font-mono text-xs text-muted-foreground">
                            PO 3-Way Match
                          </span>
                        ) : (
                          <AccountQuickAddSelect
                            value={ln.account_id}
                            onChange={(v) =>
                              setLines((prev) =>
                                prev.map((x, idx) =>
                                  idx === i ? { ...x, account_id: v } : x
                                )
                              )
                            }
                          >
                            {directAccounts.map((a) => (
                              <option key={a.id} value={a.id}>
                                {a.code} — {a.name}
                              </option>
                            ))}
                          </AccountQuickAddSelect>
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
                              prev.map((x, idx) =>
                                idx === i ? { ...x, quantity: e.target.value } : x
                              )
                            )
                          }
                        />
                        {ln.item_id && (
                          <UnitPicker
                            units={itemUnits.get(ln.item_id)}
                            baseUnit={ln.base_unit}
                            value={ln.unit}
                            quantity={ln.quantity}
                            onChange={(unit) =>
                              setLines((prev) =>
                                prev.map((x, idx) =>
                                  idx === i
                                    ? {
                                        ...x,
                                        unit,
                                        unit_price: priceInUnit(x.unit_price, x.unit, unit),
                                      }
                                    : x
                                )
                              )
                            }
                          />
                        )}
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0"
                          step="any"
                          className="text-right font-mono"
                          value={ln.unit_price}
                          onChange={(e) =>
                            setLines((prev) =>
                              prev.map((x, idx) =>
                                idx === i ? { ...x, unit_price: e.target.value } : x
                              )
                            )
                          }
                        />
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs font-medium">
                        {formatCurrency(
                          (Number(ln.quantity) || 0) * (Number(ln.unit_price) || 0),
                          symbol
                        )}
                      </TableCell>
                      <TableCell>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setLines((prev) => prev.filter((_, idx) => idx !== i))}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>

            {canPost && (
              <div className="space-y-2 rounded-md border p-3 text-xs">
                <label className="flex cursor-pointer items-center gap-2 font-medium">
                  <input
                    type="checkbox"
                    checked={postImmediately}
                    onChange={(e) => setPostImmediately(e.target.checked)}
                  />
                  Post to General Ledger &amp; Accounts Payable immediately
                </label>
                {postImmediately && poId && poAdvanceAvailable > 0 && (
                  <label className="flex cursor-pointer items-center gap-2 font-medium">
                    <input
                      type="checkbox"
                      checked={applyAdvances}
                      onChange={(e) => setApplyAdvances(e.target.checked)}
                    />
                    Apply PO advance ({formatCurrency(poAdvanceAvailable, symbol)} available)
                  </label>
                )}
                {postImmediately && hasDraftQtyDisc && canOverride && (
                  <div className="mt-2 space-y-2 border-t pt-2">
                    <label className="flex cursor-pointer items-center gap-2 font-medium text-amber-800">
                      <input
                        type="checkbox"
                        checked={allowOverride}
                        onChange={(e) => setAllowOverride(e.target.checked)}
                      />
                      Admin Override Quantity Discrepancy (Excess goes to Unreceived Clearing)
                    </label>
                    {allowOverride && (
                      <Input
                        placeholder="Override reason (required)..."
                        value={overrideReason}
                        onChange={(e) => setOverrideReason(e.target.value)}
                      />
                    )}
                  </div>
                )}
              </div>
            )}

            <div className="space-y-1">
              <Label>Notes</Label>
              <Textarea value={billNotes} onChange={(e) => setBillNotes(e.target.value)} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!vendorId || lines.length === 0 || createBillMut.isPending}
              onClick={() => createBillMut.mutate()}
            >
              {createBillMut.isPending ? "Saving..." : postImmediately ? "Save & Post Bill" : "Save Draft"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Pay-now prompt after a bill is posted */}
      <Dialog open={Boolean(payPrompt)} onOpenChange={(o) => !o && setPayPrompt(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Bill {payPrompt?.bill_number} posted</DialogTitle>
            <DialogDescription>
              {payPrompt?.vendor_name} — balance due{" "}
              {formatCurrency(payPrompt?.balance_due ?? 0, symbol)}
              {payPrompt?.due_date ? ` by ${payPrompt.due_date}` : ""}. Pay it now, or later from
              Bill Payments.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPayPrompt(null)}>
              Pay Later
            </Button>
            <Button
              onClick={() => {
                const bill = payPrompt;
                setPayPrompt(null);
                if (bill) openPayDialog(bill);
              }}
            >
              Pay Now
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Post Draft Bill Dialog */}
      <Dialog open={Boolean(postTarget)} onOpenChange={(o) => !o && setPostTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Post Vendor Bill — {postTarget?.bill_number}</DialogTitle>
            <DialogDescription>
              Posts AP entry (Dr GRNI / Dr Expense / Retroactive WAC Reval / Cr AP) to General
              Ledger.
            </DialogDescription>
          </DialogHeader>
          {postDraftMut.isError && <Alert variant="destructive">{postDraftMut.error.message}</Alert>}
          {postTarget?.has_discrepancy && (
            <Alert variant="warning">
              Discrepancy detected: {postTarget.discrepancy_notes}
            </Alert>
          )}
          {postAdvanceAvailable > 0 && (
            <label className="flex cursor-pointer items-center gap-2 text-xs font-medium">
              <input
                type="checkbox"
                checked={postApplyAdvances}
                onChange={(e) => setPostApplyAdvances(e.target.checked)}
              />
              Apply PO advance ({formatCurrency(postAdvanceAvailable, symbol)} available)
            </label>
          )}
          {canOverride && (
            <div className="space-y-2 text-xs">
              <label className="flex cursor-pointer items-center gap-2 font-medium">
                <input
                  type="checkbox"
                  checked={postOverride}
                  onChange={(e) => setPostOverride(e.target.checked)}
                />
                Override quantity discrepancy (Admin)
              </label>
              {postOverride && (
                <Input
                  placeholder="Required override justification..."
                  value={postOverrideReason}
                  onChange={(e) => setPostOverrideReason(e.target.value)}
                />
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setPostTarget(null)}>
              Cancel
            </Button>
            <Button disabled={postDraftMut.isPending} onClick={() => postDraftMut.mutate()}>
              {postDraftMut.isPending ? "Posting..." : "Post Bill"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Record Vendor Payment Dialog */}
      <Dialog open={payOpen} onOpenChange={setPayOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Record Vendor Bill Payment</DialogTitle>
            <DialogDescription>
              Clears Accounts Payable (2000) and credits Cash / Bank account.
            </DialogDescription>
          </DialogHeader>
          {createPayMut.isError && (
            <Alert variant="destructive">{createPayMut.error.message}</Alert>
          )}
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Vendor *</Label>
                <PartyQuickAddSelect
                  partyType="vendor"
                  value={payVendorId}
                  onChange={(v) => {
                    setPayVendorId(v);
                    setAllocMap({});
                  }}
                >
                  <option value="">Select vendor...</option>
                  {(vendorsQuery.data ?? []).map((v) => (
                    <option key={v.recipient.id} value={v.recipient.id}>
                      {v.recipient.name} (AP: {formatCurrency(v.open_ap_balance, symbol)})
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Pay From Bank / Cash Account *</Label>
                <AccountQuickAddSelect allowedSubtypes={QUICK_ADD_SUBTYPES.bank} value={payAccountId} onChange={(v) => setPayAccountId(v)}>
                  {bankAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.code} — {a.name}
                    </option>
                  ))}
                </AccountQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Payment Date</Label>
                <Input type="date" value={payDate} onChange={(e) => setPayDate(e.target.value)} />
              </div>
              <div className="space-y-1">
                <Label>Method &amp; Ref</Label>
                <div className="flex gap-2">
                  <Select
                    value={payMethod}
                    onChange={(e) => setPayMethod(e.target.value as PaymentMethod)}
                  >
                    <option value="bank_transfer">Bank Transfer</option>
                    <option value="cash">Cash</option>
                    <option value="cheque">Cheque</option>
                    <option value="card">Card</option>
                    <option value="other">Other</option>
                  </Select>
                  <Input
                    placeholder="Ref #"
                    value={payRef}
                    onChange={(e) => setPayRef(e.target.value)}
                  />
                </div>
              </div>
            </div>

            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Open Bill</TableHead>
                  <TableHead className="text-right">Balance Due</TableHead>
                  <TableHead className="w-36 text-right">Amount to Pay</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {openVendorBills.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={3} className="py-4 text-center text-xs text-muted-foreground">
                      No open posted bills for selected vendor.
                    </TableCell>
                  </TableRow>
                ) : (
                  openVendorBills.map((ob) => (
                    <TableRow key={ob.id}>
                      <TableCell className="font-mono text-xs">
                        {ob.bill_number} (Due {ob.due_date})
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(ob.balance_due, symbol)}
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0"
                          max={ob.balance_due}
                          step="any"
                          className="text-right font-mono"
                          value={allocMap[ob.id] ?? ""}
                          onChange={(e) =>
                            setAllocMap((prev) => ({ ...prev, [ob.id]: e.target.value }))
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
            <Button variant="outline" onClick={() => setPayOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                !payVendorId ||
                Object.values(allocMap).every((v) => (Number(v) || 0) <= 0) ||
                createPayMut.isPending
              }
              onClick={() => createPayMut.mutate()}
            >
              {createPayMut.isPending ? "Recording..." : "Record Payment"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Bill Detail Dialog */}
      <Dialog open={Boolean(detailBillId)} onOpenChange={(o) => !o && setDetailBillId(null)}>
        <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              Vendor Bill {detailQuery.data?.bill_number ?? ""}
            </DialogTitle>
            <DialogDescription>
              3-Way matching breakdown, retroactive WAC adjustments, and Price Variances.
            </DialogDescription>
          </DialogHeader>
          {detailQuery.data && (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-3 text-xs">
                <div>
                  <span className="text-muted-foreground">Vendor:</span>{" "}
                  <strong>{detailQuery.data.vendor_name}</strong>
                </div>
                <div>
                  <span className="text-muted-foreground">Status:</span>{" "}
                  <strong className="capitalize">{detailQuery.data.status}</strong>
                </div>
                <div>
                  <span className="text-muted-foreground">Balance Due:</span>{" "}
                  <strong className="font-mono">
                    {formatCurrency(detailQuery.data.balance_due, symbol)}
                  </strong>
                </div>
              </div>
              {detailQuery.data.discrepancy_notes && (
                <Alert variant="warning">{detailQuery.data.discrepancy_notes}</Alert>
              )}
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Description</TableHead>
                    <TableHead className="text-right">Qty</TableHead>
                    <TableHead className="text-right">Unit Price</TableHead>
                    <TableHead className="text-right">WAC Reval</TableHead>
                    <TableHead className="text-right">PPV</TableHead>
                    <TableHead className="text-right">Total</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {detailQuery.data.lines.map((ln) => (
                    <TableRow key={ln.id}>
                      <TableCell className="text-xs">
                        <div>{ln.description}</div>
                        <div className="text-muted-foreground">
                          Matched: {formatNumber(ln.matched_receipt_qty)} • Excess:{" "}
                          {formatNumber(ln.unreceived_excess_qty)}
                        </div>
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatQuantity(ln.quantity, ln.unit_of_measure, ln.entry)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatCurrency(typedPrice(ln.unit_price, ln.entry), symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatCurrency(ln.inventory_reval_amount, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatCurrency(ln.ppv_amount, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono font-medium">
                        {formatCurrency(ln.line_total, symbol)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <AttachmentsPanel
                entityType="vendor_bill"
                entityId={detailQuery.data.id}
                canWrite={canWrite}
                title="Vendor invoice"
              />
              {detailQuery.data.advance_applications.length > 0 && (
                <div className="space-y-1">
                  <div className="text-xs font-semibold">Advances applied</div>
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Advance</TableHead>
                        <TableHead>Date</TableHead>
                        <TableHead className="text-right">Amount</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {detailQuery.data.advance_applications.map((ap) => (
                        <TableRow key={ap.id} className={ap.is_reversed ? "opacity-50" : ""}>
                          <TableCell className="font-mono text-xs">
                            {ap.advance_number}
                            {ap.is_reversed && " (un-applied)"}
                          </TableCell>
                          <TableCell className="text-xs">{ap.application_date}</TableCell>
                          <TableCell className="text-right font-mono text-xs">
                            {formatCurrency(ap.amount, symbol)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Reversal Dialog */}
      <Dialog open={Boolean(reverseTarget)} onOpenChange={(o) => !o && setReverseTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse {reverseTarget?.label}</DialogTitle>
            <DialogDescription>
              Posted records cannot be deleted or edited; a compensating reversal entry will restore
              balances cleanly.
            </DialogDescription>
          </DialogHeader>
          {reverseMut.isError && <Alert variant="destructive">{reverseMut.error.message}</Alert>}
          <Textarea
            placeholder="Reason for reversal (min 3 characters)..."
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
              {reverseMut.isPending ? "Reversing..." : "Confirm Reversal"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
