import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  CreditCard,
  Eye,
  Plus,
  Printer,
  ReceiptText,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  Truck,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { BranchBadge } from "@/components/common/BranchBadge";
import { AttachmentsPanel } from "@/components/common/Attachments";
import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { BatchSummary } from "@/components/common/BatchPicker";
import {
  AccountQuickAddSelect,
  LocationQuickAddSelect,
  PartyQuickAddSelect,
} from "@/components/common/QuickAddEntity";
import { useOwnDrawerAccount } from "@/features/pos/cashApi";
import { QUICK_ADD_SUBTYPES, moneyAccounts } from "@/lib/accounts";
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
import { COSTS_PERMISSION } from "@/lib/costs";
import {
  SalesLineEditor,
  hasBatchProblem,
  hasMissingPrice,
  newSalesLine,
  salesLineBody,
  withListPrices,
  type SalesDraftLine,
} from "@/features/sales/SalesLineEditor";
import { Pager } from "@/features/stock-counts/Pager";
import { PrintDialog } from "@/features/prints/PrintDialog";
import { SaleError } from "@/features/sales/SaleError";
import { ApiError, apiRequest } from "@/lib/api";
import { chosenBody } from "@/lib/batches";
import { useOnBranchSwitch } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import { businessToday, minPriceOverride, useListPrices } from "@/lib/prices";
import { useServerSort } from "@/lib/tableSort";
import { formatQuantity } from "@/lib/units";
import type {
  Account,
  CustomerPaymentOut,
  CustomerSummary,
  ItemWithStock,
  Location,
  PaginatedResponse,
  PaymentMethod,
  ReceivablesReconciliationOut,
  SalesInvoiceDetail,
  SalesInvoiceSummary,
  ShipmentSummary,
} from "@/types/api";

function invStatusVariant(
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

const PAGE_SIZE = 50;

function listUrl(path: string, filters: Record<string, string | number>): string {
  const params = new URLSearchParams({ page_size: String(PAGE_SIZE) });
  Object.entries(filters).forEach(([key, value]) => value && params.set(key, String(value)));
  return `${path}?${params.toString()}`;
}

export function SalesInvoicesPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { hasPermission, canViewAllBranches } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canWrite = hasPermission("sales:write");
  const canPost = hasPermission("sales:post");
  const canPrint = hasPermission("sales:print");
  const canOverride = hasPermission("sales:override_credit_limit");
  const canSeeCosts = hasPermission(COSTS_PERMISSION);

  const [statusFilter, setStatusFilter] = useState("");
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const sort = useServerSort(() => setPage(1));
  const [payPage, setPayPage] = useState(1);
  const paySort = useServerSort(() => setPayPage(1));
  const firstPages = () => {
    setPage(1);
    setPayPage(1);
  };
  useOnBranchSwitch(firstPages);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(typed.trim());
      setPage(1);
      setPayPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [typed]);
  const [createOpen, setCreateOpen] = useState(false);
  const [scanBusy, setScanBusy] = useState(false);
  const [fromShipOpen, setFromShipOpen] = useState(false);
  const [detailInvId, setDetailInvId] = useState<string | null>(null);
  const [printTarget, setPrintTarget] = useState<{ id: string; number: string } | null>(null);
  const [postTarget, setPostTarget] = useState<SalesInvoiceSummary | null>(null);
  const [postOverride, setPostOverride] = useState(false);
  const [postOverrideReason, setPostOverrideReason] = useState("");

  const [reverseTarget, setReverseTarget] = useState<{
    kind: "invoice" | "payment";
    id: string;
    label: string;
  } | null>(null);
  const [reverseReason, setReverseReason] = useState("");

  // Create Invoice state
  const [customerId, setCustomerId] = useState("");
  const [locationId, setLocationId] = useState("");
  const [invoiceDate, setInvoiceDate] = useState(businessToday);
  const [notes, setNotes] = useState("");
  const [postImmediately, setPostImmediately] = useState(false);
  const [allowOverride, setAllowOverride] = useState(false);
  const [overrideReason, setOverrideReason] = useState("");
  const [lines, setLines] = useState<SalesDraftLine[]>([]);

  // Convert From Shipment state
  const [shipId, setShipId] = useState("");
  const [shipCustId, setShipCustId] = useState("");
  const [shipPostNow, setShipPostNow] = useState(true);

  // Payment modal state
  const [payOpen, setPayOpen] = useState(false);
  const [payCustId, setPayCustId] = useState("");
  const [payAccountId, setPayAccountId] = useState("");
  const [payMethod, setPayMethod] = useState<PaymentMethod>("bank_transfer");
  const [payDate, setPayDate] = useState(businessToday);
  const [payRef, setPayRef] = useState("");
  const [allocMap, setAllocMap] = useState<Record<string, string>>({});

  const prices = useListPrices(
    lines.map((l) => l.item_id),
    { customerId, onDate: invoiceDate, enabled: createOpen }
  );
  const pricedLines = withListPrices(lines, prices);

  const invoicesQuery = useQuery({
    queryKey: ["sales", "invoices", "page", { statusFilter, search, sort: sort.param, page }],
    queryFn: () =>
      apiRequest<PaginatedResponse<SalesInvoiceSummary>>(
        listUrl("/sales/invoices/page", { status_filter: statusFilter, search, sort: sort.param, page })
      ),
    placeholderData: keepPreviousData,
  });

  const paymentsQuery = useQuery({
    queryKey: ["sales", "payments", "page", { search, sort: paySort.param, page: payPage }],
    queryFn: () =>
      apiRequest<PaginatedResponse<CustomerPaymentOut>>(
        listUrl("/sales/payments/page", { search, sort: paySort.param, page: payPage })
      ),
    placeholderData: keepPreviousData,
  });

  // The oldest open invoices of the customer who pays.
  const openInvoicesQuery = useQuery({
    queryKey: ["sales", "invoices", "open", payCustId],
    queryFn: () =>
      apiRequest<SalesInvoiceSummary[]>(
        `/sales/invoices?only_open=true&customer_id=${encodeURIComponent(payCustId)}`
      ),
    enabled: payOpen && Boolean(payCustId),
  });

  const reconcileQuery = useQuery({
    queryKey: ["sales", "reconcile"],
    queryFn: () => apiRequest<ReceivablesReconciliationOut>("/sales/reconcile"),
    // Company-wide check: needs branches:all (the endpoint is 403 otherwise).
    enabled: canViewAllBranches,
  });

  const customersQuery = useQuery({
    queryKey: ["sales", "customers"],
    queryFn: () => apiRequest<CustomerSummary[]>("/sales/customers"),
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
  });

  const itemsQuery = useQuery({
    queryKey: ["items", "for-sales"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
  });

  const shipmentsQuery = useQuery({
    queryKey: ["shipments"],
    queryFn: () => apiRequest<ShipmentSummary[]>("/shipments"),
    enabled: fromShipOpen,
  });

  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
  });

  const detailQuery = useQuery({
    queryKey: ["sales", "invoice", detailInvId],
    queryFn: () => apiRequest<SalesInvoiceDetail>(`/sales/invoices/${detailInvId}`),
    enabled: Boolean(detailInvId),
  });

  const allItems = itemsQuery.data?.items ?? [];
  const ownDrawer = useOwnDrawerAccount();
  const bankAccounts = moneyAccounts(accountsQuery.data, ownDrawer);

  const openCreate = (presetCustomerId = "") => {
    createInvMut.reset();
    setCustomerId(presetCustomerId);
    setLocationId(locationsQuery.data?.[0]?.id ?? "");
    setInvoiceDate(businessToday());
    setNotes("");
    setPostImmediately(canPost);
    setAllowOverride(false);
    setOverrideReason("");
    setLines([newSalesLine(`inv-${Date.now()}`, undefined)]);
    setCreateOpen(true);
  };

  useEffect(() => {
    const qpCust = searchParams.get("customerId");
    const qpShip = searchParams.get("shipmentId");
    const qpInvoice = searchParams.get("invoiceId");
    if (qpInvoice) {
      setDetailInvId(qpInvoice);
      setSearchParams({}, { replace: true });
    } else if (qpCust) {
      openCreate(qpCust);
      setSearchParams({}, { replace: true });
    } else if (qpShip) {
      setShipId(qpShip);
      setShipCustId("");
      setFromShipOpen(true);
      setSearchParams({}, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["sales"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["shipments"] });
    queryClient.invalidateQueries({ queryKey: ["balances"] });
    queryClient.invalidateQueries({ queryKey: ["items"] });
    queryClient.invalidateQueries({ queryKey: ["movements"] });
    queryClient.invalidateQueries({ queryKey: ["serials"] });
  };

  const createInvMut = useMutation<SalesInvoiceDetail, ApiError, string | undefined>({
    mutationFn: (reason) =>
      apiRequest<SalesInvoiceDetail>("/sales/invoices", {
        method: "POST",
        body: JSON.stringify({
          customer_id: customerId,
          location_id: locationId || null,
          invoice_date: invoiceDate || null,
          notes: notes.trim() || null,
          post_immediately: postImmediately,
          allow_credit_limit_override: allowOverride,
          credit_limit_override_reason: allowOverride ? overrideReason.trim() || null : null,
          ...minPriceOverride(reason),
          lines: pricedLines.map((l) => ({
            ...salesLineBody(l),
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

  const fromShipMut = useMutation<SalesInvoiceDetail, ApiError, string | undefined>({
    mutationFn: (reason) =>
      apiRequest<SalesInvoiceDetail>("/sales/invoices/from-shipment", {
        method: "POST",
        body: JSON.stringify({
          shipment_id: shipId,
          customer_id: shipCustId || null,
          post_immediately: canPost && shipPostNow,
          ...minPriceOverride(reason),
        }),
      }),
    onSuccess: () => {
      setFromShipOpen(false);
      invalidateAll();
    },
  });

  const postDraftMut = useMutation<SalesInvoiceDetail, ApiError, string | undefined>({
    mutationFn: (reason) =>
      apiRequest<SalesInvoiceDetail>(`/sales/invoices/${postTarget?.id}/post`, {
        method: "POST",
        body: JSON.stringify({
          allow_credit_limit_override: postOverride,
          credit_limit_override_reason: postOverride ? postOverrideReason.trim() || null : null,
          ...minPriceOverride(reason),
        }),
      }),
    onSuccess: () => {
      setPostTarget(null);
      setPostOverride(false);
      setPostOverrideReason("");
      invalidateAll();
    },
  });

  const deleteDraftMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest(`/sales/invoices/${id}`, { method: "DELETE" }),
    onSuccess: invalidateAll,
  });

  const createPayMut = useMutation<CustomerPaymentOut, ApiError>({
    mutationFn: () => {
      const allocs = Object.entries(allocMap)
        .filter(([, amt]) => Number(amt) > 0)
        .map(([invoice_id, amount_applied]) => ({ invoice_id, amount_applied }));
      return apiRequest<CustomerPaymentOut>("/sales/payments", {
        method: "POST",
        body: JSON.stringify({
          customer_id: payCustId,
          payment_date: payDate || null,
          deposit_account_id: payAccountId || null,
          payment_method: payMethod,
          reference_number: payRef.trim() || null,
          allocations: allocs,
        }),
      });
    },
    onSuccess: () => {
      setPayOpen(false);
      setAllocMap({});
      setPayRef("");
      invalidateAll();
    },
  });

  const reverseMut = useMutation<unknown, ApiError>({
    mutationFn: () => {
      if (!reverseTarget) throw new Error("No target");
      const url =
        reverseTarget.kind === "invoice"
          ? `/sales/invoices/${reverseTarget.id}/reverse`
          : `/sales/payments/${reverseTarget.id}/reverse`;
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

  const openPayDialog = (inv?: SalesInvoiceSummary) => {
    setPayCustId(inv?.customer_id ?? "");
    setPayAccountId(bankAccounts.find((a) => a.code === "1010")?.id ?? bankAccounts[0]?.id ?? "");
    setPayMethod("bank_transfer");
    setPayRef("");
    setAllocMap(inv ? { [inv.id]: inv.balance_due } : {});
    setPayOpen(true);
  };

  const invoices = invoicesQuery.data?.items ?? [];
  const payments = paymentsQuery.data?.items ?? [];
  const rec = reconcileQuery.data;
  const openCustInvs = openInvoicesQuery.data ?? [];
  const eligibleShipments = (shipmentsQuery.data ?? []).filter(
    (sh) => sh.status !== "draft" && sh.status !== "cancelled" && !sh.invoice_id
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <ReceiptText className="h-5 w-5" />
            Sales Invoices &amp; Receivables
          </h1>
        </div>
        <div className="flex flex-wrap gap-2">
          {canPost && (
            <Button variant="outline" onClick={() => openPayDialog()}>
              <CreditCard className="h-4 w-4" />
              Receive Payment
            </Button>
          )}
          {canWrite && (
            <Button
              variant="outline"
              onClick={() => {
                setShipId("");
                setShipCustId("");
                setShipPostNow(canPost);
                setFromShipOpen(true);
              }}
            >
              <Truck className="h-4 w-4" />
              Invoice from Shipment
            </Button>
          )}
          {canWrite && (
            <Button onClick={() => openCreate()}>
              <Plus className="h-4 w-4" />
              New Invoice
            </Button>
          )}
        </div>
      </div>

      {rec && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card p-3 text-xs">
          <Badge variant={rec.is_ar_reconciled ? "success" : "destructive"} className="gap-1">
            {rec.is_ar_reconciled ? (
              <ShieldCheck className="h-3.5 w-3.5" />
            ) : (
              <ShieldAlert className="h-3.5 w-3.5" />
            )}
            AR Control (1100): {formatCurrency(rec.ar_gl_balance, symbol)} vs Subledger{" "}
            {formatCurrency(rec.subledger_ar_balance, symbol)}
          </Badge>
          <Badge variant={rec.is_sni_reconciled ? "success" : "destructive"} className="gap-1">
            {rec.is_sni_reconciled ? (
              <ShieldCheck className="h-3.5 w-3.5" />
            ) : (
              <ShieldAlert className="h-3.5 w-3.5" />
            )}
            Shipped Not Invoiced (1400): {formatCurrency(rec.sni_gl_balance, symbol)}
          </Badge>
        </div>
      )}

      <Tabs defaultValue="invoices">
        <TabsList>
          <TabsTrigger value="invoices">Sales Invoices ({formatNumber(invoicesQuery.data?.total ?? 0)})</TabsTrigger>
          <TabsTrigger value="payments">
            Customer Payments ({formatNumber(paymentsQuery.data?.total ?? 0)})
          </TabsTrigger>
        </TabsList>
        <Input
          className="mt-3 max-w-md"
          maxLength={160}
          aria-label="Search"
          placeholder="Search number, customer name or phone..."
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />

        <TabsContent value="invoices" className="space-y-4">
          {invoicesQuery.isError && (
            <Alert variant="destructive">{invoicesQuery.error.message}</Alert>
          )}
          <Select
            className="w-48"
            aria-label="Status"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
          >
            <option value="">All Statuses</option>
            <option value="draft">Draft</option>
            <option value="posted">Posted</option>
            <option value="partially_paid">Partially Paid</option>
            <option value="paid">Paid</option>
            <option value="reversed">Reversed</option>
          </Select>

          <Card>
            <CardContent className="p-0">
              <Table sortable={sort}>
                <TableHeader>
                  <TableRow>
                    <TableHead sortKey="invoice_number">Invoice #</TableHead>
                    <TableHead sortKey="customer">Customer / Source</TableHead>
                    <TableHead sortKey="invoice_date">Dates</TableHead>
                    <TableHead sortKey="status">Status</TableHead>
                    <TableHead sortKey="total" className="text-right">Total</TableHead>
                    {canSeeCosts && (
                      <TableHead sortKey="total_cogs" className="text-right">COGS</TableHead>
                    )}
                    <TableHead sortKey="balance_due" className="text-right">Balance Due</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {invoices.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={canSeeCosts ? 8 : 7} className="py-8 text-center text-muted-foreground">
                        {invoicesQuery.isLoading
                          ? "Loading..."
                          : search || statusFilter
                            ? "No sales invoices match."
                            : "No sales invoices created yet."}
                      </TableCell>
                    </TableRow>
                  ) : (
                    invoices.map((inv) => (
                      <TableRow key={inv.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          {inv.invoice_number}
                          <BranchBadge code={inv.branch_code} />
                        </TableCell>
                        <TableCell>
                          <div className="font-medium">{inv.customer_name}</div>
                          <div className="font-mono text-xs text-muted-foreground">
                            {inv.quotation_number ? `Quote: ${inv.quotation_number}` : ""}
                            {inv.shipment_code ? `Shipment: ${inv.shipment_code}` : ""}
                            {!inv.quotation_number && !inv.shipment_code ? inv.location_code : ""}
                          </div>
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          <div>{inv.invoice_date}</div>
                          <div className="text-muted-foreground">Due: {inv.due_date}</div>
                        </TableCell>
                        <TableCell>
                          <Badge variant={invStatusVariant(inv.status)} className="capitalize">
                            {inv.status.replace(/_/g, " ")}
                          </Badge>
                          {inv.below_min_price && (
                            <Badge variant="destructive" className="ml-1">
                              Below minimum price
                            </Badge>
                          )}
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {formatCurrency(inv.total, symbol)}
                        </TableCell>
                        {canSeeCosts && (
                          <TableCell className="text-right font-mono text-xs text-muted-foreground">
                            {formatCurrency(inv.total_cogs, symbol)}
                          </TableCell>
                        )}
                        <TableCell className="text-right font-mono font-semibold">
                          {formatCurrency(inv.balance_due, symbol)}
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex items-center gap-1">
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => setDetailInvId(inv.id)}
                            >
                              <Eye className="h-3.5 w-3.5" />
                            </Button>
                            {canPrint && inv.status !== "draft" && (
                              <Button
                                size="sm"
                                variant="ghost"
                                aria-label={`Print ${inv.invoice_number}`}
                                onClick={() =>
                                  setPrintTarget({ id: inv.id, number: inv.invoice_number })
                                }
                              >
                                <Printer className="h-3.5 w-3.5" />
                              </Button>
                            )}
                            {canPost && inv.status === "draft" && (
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => {
                                  setPostTarget(inv);
                                  setPostOverride(false);
                                  setPostOverrideReason("");
                                }}
                              >
                                <CheckCircle2 className="h-3.5 w-3.5" />
                                Post
                              </Button>
                            )}
                            {canPost &&
                              (inv.status === "posted" || inv.status === "partially_paid") &&
                              Number(inv.balance_due) > 0 && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => openPayDialog(inv)}
                                >
                                  Collect
                                </Button>
                              )}
                            {canWrite && inv.status === "draft" && (
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive"
                                onClick={() => deleteDraftMut.mutate(inv.id)}
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
                            )}
                            {canPost &&
                              inv.status === "posted" &&
                              Number(inv.amount_paid) === 0 &&
                              Number(inv.amount_credited) === 0 && (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  className="text-destructive"
                                  onClick={() =>
                                    setReverseTarget({
                                      kind: "invoice",
                                      id: inv.id,
                                      label: inv.invoice_number,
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
          <Pager
            page={page}
            pageSize={PAGE_SIZE}
            total={invoicesQuery.data?.total ?? 0}
            onPage={setPage}
          />
        </TabsContent>

        <TabsContent value="payments" className="space-y-4">
          {paymentsQuery.isError && (
            <Alert variant="destructive">{paymentsQuery.error.message}</Alert>
          )}
          <Card>
            <CardContent className="p-0">
              <Table sortable={paySort}>
                <TableHeader>
                  <TableRow>
                    <TableHead sortKey="payment_number">Receipt #</TableHead>
                    <TableHead sortKey="customer">Customer</TableHead>
                    <TableHead sortKey="payment_date">Date / Method</TableHead>
                    <TableHead sortKey="deposit_account">Deposited To</TableHead>
                    <TableHead>Invoices</TableHead>
                    <TableHead sortKey="status">Status</TableHead>
                    <TableHead sortKey="total_amount" className="text-right">Amount</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {payments.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={8} className="py-8 text-center text-muted-foreground">
                        {paymentsQuery.isLoading
                          ? "Loading..."
                          : search
                            ? "No customer payments match."
                            : "No customer payments collected yet."}
                      </TableCell>
                    </TableRow>
                  ) : (
                    payments.map((p) => (
                      <TableRow key={p.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          {p.payment_number}
                          <BranchBadge code={p.branch_code} />
                        </TableCell>
                        <TableCell>{p.customer_name}</TableCell>
                        <TableCell className="text-xs">
                          <div className="font-mono">{p.payment_date}</div>
                          <div className="capitalize text-muted-foreground">
                            {p.payment_method.replace(/_/g, " ")}
                            {p.reference_number ? ` • ${p.reference_number}` : ""}
                          </div>
                        </TableCell>
                        <TableCell className="text-xs">
                          {p.deposit_account_code} — {p.deposit_account_name}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          {p.allocations
                            .map(
                              (a) => `${a.invoice_number} (${formatCurrency(a.amount_applied, symbol)})`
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
          <Pager
            page={payPage}
            pageSize={PAGE_SIZE}
            total={paymentsQuery.data?.total ?? 0}
            onPage={setPayPage}
          />
        </TabsContent>
      </Tabs>

      {/* New Invoice Dialog */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>New Sales Invoice</DialogTitle>
            <DialogDescription>
              Use QuickBooks +/- controls to add/adjust products &amp; services. Posting immediately
              deducts warehouse stock and posts AR, Sales, and COGS entries.
            </DialogDescription>
          </DialogHeader>
          <SaleError
            error={createInvMut.error}
            pending={createInvMut.isPending || scanBusy}
            onApprove={createInvMut.mutate}
          />
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1">
                <Label>Customer *</Label>
                <PartyQuickAddSelect partyType="customer" value={customerId} onChange={(v) => setCustomerId(v)}>
                  <option value="">Select customer...</option>
                  {(customersQuery.data ?? []).map((c) => (
                    <option key={c.recipient.id} value={c.recipient.id}>
                      {c.recipient.name} (AR: {formatCurrency(c.open_ar_balance, symbol)})
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Dispatch Warehouse</Label>
                <LocationQuickAddSelect
                  value={locationId}
                  onChange={(v) => {
                    setLocationId(v);
                    // Chosen batches belong to the stock of the old location.
                    setLines((all) => all.map((l) => ({ ...l, batches: null })));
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
                <Label>Invoice Date</Label>
                <Input
                  type="date"
                  value={invoiceDate}
                  onChange={(e) => setInvoiceDate(e.target.value)}
                />
              </div>
            </div>

            <SalesLineEditor
              showSerials
              stockLocationId={locationId}
              lines={lines}
              prices={prices}
              items={allItems}
              onChange={setLines}
              onBusyChange={setScanBusy}
              saving={createInvMut.isPending}
            />

            {canPost && (
              <div className="space-y-2 rounded-md border p-3 text-xs">
                <label className="flex cursor-pointer items-center gap-2 font-medium">
                  <input
                    type="checkbox"
                    checked={postImmediately}
                    onChange={(e) => setPostImmediately(e.target.checked)}
                  />
                  Post to General Ledger &amp; deduct stock immediately
                </label>
                {postImmediately && canOverride && (
                  <div className="space-y-2 border-t pt-2">
                    <label className="flex cursor-pointer items-center gap-2 text-amber-800">
                      <input
                        type="checkbox"
                        checked={allowOverride}
                        onChange={(e) => setAllowOverride(e.target.checked)}
                      />
                      Admin Override if customer exceeds Credit Limit
                    </label>
                    {allowOverride && (
                      <Input
                        placeholder="Credit limit override reason..."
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
              <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                !customerId ||
                lines.some((l) => !l.item_id || (Number(l.quantity) || 0) <= 0) ||
                prices.pending ||
                hasMissingPrice(pricedLines) ||
                hasBatchProblem(lines) ||
                scanBusy ||
                createInvMut.isPending
              }
              onClick={() => createInvMut.mutate(undefined)}
            >
              {createInvMut.isPending
                ? "Saving..."
                : postImmediately
                  ? "Save & Post Invoice"
                  : "Save Draft"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Invoice From Shipment Dialog */}
      <Dialog open={fromShipOpen} onOpenChange={setFromShipOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Create Sales Invoice from Dispatched Shipment</DialogTitle>
            <DialogDescription>
              Reuses the Shipment&apos;s stock movements and COGS so inventory is never deducted twice.
            </DialogDescription>
          </DialogHeader>
          <SaleError
            error={fromShipMut.error}
            pending={fromShipMut.isPending}
            onApprove={fromShipMut.mutate}
          />
          <div className="space-y-3">
            <div className="space-y-1">
              <Label>Uninvoiced Confirmed Shipment *</Label>
              <Select
                value={shipId}
                onChange={(e) => {
                  const id = e.target.value;
                  setShipId(id);
                  const found = eligibleShipments.find((s) => s.id === id);
                  setShipCustId(found?.recipient_id ?? "");
                }}
              >
                <option value="">Select shipment...</option>
                {eligibleShipments.map((sh) => (
                  <option key={sh.id} value={sh.id}>
                    {sh.shipment_code} — {sh.snap_recipient_name} ({sh.status})
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1">
              <Label>Bill To Customer *</Label>
              <PartyQuickAddSelect partyType="customer" value={shipCustId} onChange={(v) => setShipCustId(v)}>
                <option value="">Select customer...</option>
                {(customersQuery.data ?? []).map((c) => (
                  <option key={c.recipient.id} value={c.recipient.id}>
                    {c.recipient.name}
                  </option>
                ))}
              </PartyQuickAddSelect>
            </div>
            {canPost && (
              <label className="flex cursor-pointer items-center gap-2 text-xs font-medium">
                <input
                  type="checkbox"
                  checked={shipPostNow}
                  onChange={(e) => setShipPostNow(e.target.checked)}
                />
                Post Invoice immediately (Clear Shipped Not Invoiced 1400 -&gt; COGS)
              </label>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFromShipOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!shipId || !shipCustId || fromShipMut.isPending}
              onClick={() => fromShipMut.mutate(undefined)}
            >
              {fromShipMut.isPending ? "Creating..." : "Create Invoice"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Post Draft Invoice Dialog */}
      <Dialog open={Boolean(postTarget)} onOpenChange={(o) => !o && setPostTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Post Sales Invoice — {postTarget?.invoice_number}</DialogTitle>
            <DialogDescription>
              Posts AR Revenue + deducts warehouse stock &amp; recognizes COGS.
            </DialogDescription>
          </DialogHeader>
          <SaleError
            error={postDraftMut.error}
            pending={postDraftMut.isPending}
            onApprove={postDraftMut.mutate}
          />
          {canOverride && (
            <div className="space-y-2 text-xs">
              <label className="flex cursor-pointer items-center gap-2 font-medium">
                <input
                  type="checkbox"
                  checked={postOverride}
                  onChange={(e) => setPostOverride(e.target.checked)}
                />
                Override Credit Limit if exceeded (Admin)
              </label>
              {postOverride && (
                <Input
                  placeholder="Required credit limit override reason..."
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
            <Button disabled={postDraftMut.isPending} onClick={() => postDraftMut.mutate(undefined)}>
              {postDraftMut.isPending ? "Posting..." : "Post Invoice"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Receive Customer Payment Dialog */}
      <Dialog open={payOpen} onOpenChange={setPayOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Receive Customer Payment</DialogTitle>
            <DialogDescription>
              Posts Dr Bank/Cash and credits Accounts Receivable (1100).
            </DialogDescription>
          </DialogHeader>
          {createPayMut.isError && <Alert variant="destructive">{createPayMut.error.message}</Alert>}
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Customer *</Label>
                <PartyQuickAddSelect
                  partyType="customer"
                  value={payCustId}
                  onChange={(v) => {
                    setPayCustId(v);
                    setAllocMap({});
                  }}
                >
                  <option value="">Select customer...</option>
                  {(customersQuery.data ?? []).map((c) => (
                    <option key={c.recipient.id} value={c.recipient.id}>
                      {c.recipient.name} (AR: {formatCurrency(c.open_ar_balance, symbol)})
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Deposit Into Account *</Label>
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
                  <TableHead>Open Invoice</TableHead>
                  <TableHead className="text-right">Balance Due</TableHead>
                  <TableHead className="w-36 text-right">Amount Collected</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {openCustInvs.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={3} className="py-4 text-center text-xs text-muted-foreground">
                      {openInvoicesQuery.isError
                        ? openInvoicesQuery.error.message
                        : openInvoicesQuery.isFetching
                          ? "Loading..."
                          : "No open posted invoices for selected customer."}
                    </TableCell>
                  </TableRow>
                ) : (
                  openCustInvs.map((oi) => (
                    <TableRow key={oi.id}>
                      <TableCell className="font-mono text-xs">
                        {oi.invoice_number} (Due {oi.due_date})
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(oi.balance_due, symbol)}
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0"
                          max={oi.balance_due}
                          step="any"
                          className="text-right font-mono"
                          value={allocMap[oi.id] ?? ""}
                          onChange={(e) =>
                            setAllocMap((prev) => ({ ...prev, [oi.id]: e.target.value }))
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
                !payCustId ||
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

      {/* Invoice Detail Dialog */}
      <Dialog open={Boolean(detailInvId)} onOpenChange={(o) => !o && setDetailInvId(null)}>
        <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Sales Invoice {detailQuery.data?.invoice_number ?? ""}</DialogTitle>
            <DialogDescription>
              Customer revenue, discounts, COGS cost basis, and serial traceability.
            </DialogDescription>
          </DialogHeader>
          {detailQuery.data && (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-3 text-xs">
                <div>
                  <span className="text-muted-foreground">Customer:</span>{" "}
                  <strong>{detailQuery.data.customer_name}</strong>
                </div>
                <div>
                  <span className="text-muted-foreground">Total / Disc (-):</span>{" "}
                  <strong className="font-mono">
                    {formatCurrency(detailQuery.data.total, symbol)} (-
                    {formatCurrency(detailQuery.data.discount_total, symbol)})
                  </strong>
                </div>
                <div>
                  <span className="text-muted-foreground">
                    {canSeeCosts ? "COGS / Balance:" : "Balance:"}
                  </span>{" "}
                  <strong className="font-mono">
                    {canSeeCosts && <>{formatCurrency(detailQuery.data.total_cogs, symbol)} / </>}
                    {formatCurrency(detailQuery.data.balance_due, symbol)}
                  </strong>
                </div>
              </div>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Item &amp; Serials</TableHead>
                    <TableHead className="text-right">Qty</TableHead>
                    <TableHead className="text-right">Net Total</TableHead>
                    {canSeeCosts && (
                      <TableHead className="text-right">COGS</TableHead>
                    )}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {detailQuery.data.lines.map((ln) => (
                    <TableRow key={ln.id}>
                      <TableCell className="text-xs">
                        <div className="font-medium">{ln.description}</div>
                        {ln.below_min_price && (
                          <div className="text-xs text-destructive">Below minimum price</div>
                        )}
                        {ln.min_price_overridden && (
                          <div className="text-xs text-amber-700">
                            Sold below minimum price
                            {ln.min_price_override_reason && `: ${ln.min_price_override_reason}`}
                          </div>
                        )}
                        {ln.serial_numbers.length > 0 && (
                          <div className="font-mono text-muted-foreground">
                            Serials: {ln.serial_numbers.join(", ")}
                          </div>
                        )}
                        <BatchSummary batches={ln.batches} unit={ln.unit_of_measure} />
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatQuantity(ln.quantity, ln.unit_of_measure, ln.entry)}
                        {ln.entry && ` × ${formatCurrency(ln.entry.unit_price, symbol)}`}
                      </TableCell>
                      <TableCell className="text-right font-mono font-medium">
                        {formatCurrency(ln.line_total, symbol)}
                      </TableCell>
                      {canSeeCosts && (
                        <TableCell className="text-right font-mono text-xs text-muted-foreground">
                          {formatCurrency(ln.cogs_total, symbol)}
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <AttachmentsPanel
                entityType="sales_invoice"
                entityId={detailQuery.data.id}
                canWrite={canWrite}
                title="Documents"
              />
            </div>
          )}
        </DialogContent>
      </Dialog>

      {printTarget && (
        <PrintDialog
          kind="bill"
          id={printTarget.id}
          title={printTarget.number}
          startWith="a4"
          onClose={() => setPrintTarget(null)}
        />
      )}

      {/* Reversal Dialog */}
      <Dialog open={Boolean(reverseTarget)} onOpenChange={(o) => !o && setReverseTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse {reverseTarget?.label}</DialogTitle>
            <DialogDescription>
              Posted invoices and payments are immutable; a compensating reversal restores AR, GL,
              and stock cleanly.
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
