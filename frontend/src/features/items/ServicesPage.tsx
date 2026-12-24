import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarClock, Download, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { ConfirmDeleteDialog } from "@/components/common/ConfirmDeleteDialog";
import { RecipientSelectField } from "@/components/common/QuickAddSelects";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import { SpecValue } from "@/components/SpecValue";
import { ItemQuickAddSelect } from "@/components/common/QuickAddEntity";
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
import { COSTS_PERMISSION } from "@/lib/costs";
import { ItemsCataloguePage } from "@/features/items/ItemsCataloguePage";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type {
  ItemWithStock,
  PaginatedResponse,
  Recipient,
  ServiceSubscription,
} from "@/types/api";

function addCalendarMonthsIso(startIso: string, months: number): string {
  if (!startIso) return "";
  const [yStr, mStr, dStr] = startIso.split("-");
  const y = Number(yStr);
  const m = Number(mStr);
  const d = Number(dStr);
  if (!y || !m || !d) return "";
  const total = y * 12 + (m - 1) + months;
  const targetYear = Math.floor(total / 12);
  const targetMonth = (total % 12) + 1;
  const lastDay = new Date(targetYear, targetMonth, 0).getDate();
  const targetDay = Math.min(d, lastDay);
  return `${targetYear}-${String(targetMonth).padStart(2, "0")}-${String(targetDay).padStart(2, "0")}`;
}

export function renewalBadgeVariant(
  renewalStatus: string
): "success" | "warning" | "destructive" | "secondary" {
  switch (renewalStatus) {
    case "overdue":
      return "destructive";
    case "due_soon":
      return "warning";
    case "active":
      return "success";
    default:
      return "secondary";
  }
}

export function formatRenewalStatus(sub: ServiceSubscription): string {
  if (sub.renewal_status === "overdue") {
    return `Overdue (${Math.abs(sub.days_until_renewal)}d)`;
  }
  if (sub.renewal_status === "due_soon") {
    return `Due in ${sub.days_until_renewal}d`;
  }
  if (sub.renewal_status === "active") {
    return `Active (${sub.days_until_renewal}d left)`;
  }
  return sub.renewal_status;
}

export function ServicesPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canWrite = hasPermission("items:write");
  const canSeeCosts = hasPermission(COSTS_PERMISSION);

  const [search, setSearch] = useState("");
  const [directionFilter, setDirectionFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [actionMsg, setActionMsg] = useState<{
    kind: "success" | "destructive";
    text: string;
  } | null>(null);

  const [createOpen, setCreateOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<ServiceSubscription | null>(null);

  const todayIso = useMemo(() => new Date().toISOString().slice(0, 10), []);
  const [serviceItemId, setServiceItemId] = useState("");
  const [direction, setDirection] = useState<"customer" | "vendor">("customer");
  const [recipientId, setRecipientId] = useState("");
  const [partyName, setPartyName] = useState("");
  const [referenceLabel, setReferenceLabel] = useState("");
  const [periodMonths, setPeriodMonths] = useState("12");
  const [periodsPerCycle, setPeriodsPerCycle] = useState("1");
  const [startDate, setStartDate] = useState(todayIso);
  const [recurringCost, setRecurringCost] = useState("0");
  const [recurringPrice, setRecurringPrice] = useState("");
  const [autoRenew, setAutoRenew] = useState(true);
  const [notes, setNotes] = useState("");

  const subsQuery = useQuery({
    queryKey: ["service-subscriptions", { search, directionFilter, statusFilter }],
    queryFn: () => {
      const params = new URLSearchParams();
      if (search.trim()) params.set("search", search.trim());
      if (directionFilter) params.set("direction", directionFilter);
      if (statusFilter) params.set("status_filter", statusFilter);
      const q = params.toString();
      return apiRequest<ServiceSubscription[]>(
        `/service-subscriptions${q ? `?${q}` : ""}`
      );
    },
  });

  const serviceItemsQuery = useQuery({
    queryKey: ["items", "services-for-subs"],
    queryFn: () =>
      apiRequest<PaginatedResponse<ItemWithStock>>(
        "/items?item_type=service&page=1&page_size=200"
      ),
  });

  const recipientsQuery = useQuery({
    queryKey: ["recipients", "for-services"],
    queryFn: () => apiRequest<Recipient[]>("/recipients"),
    enabled: createOpen,
  });

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["service-subscriptions"] });
    queryClient.invalidateQueries({ queryKey: ["report"] });
  };

  const createMut = useMutation<ServiceSubscription, ApiError>({
    mutationFn: () =>
      apiRequest<ServiceSubscription>("/service-subscriptions", {
        method: "POST",
        body: JSON.stringify({
          service_item_id: serviceItemId,
          recipient_id: recipientId || null,
          party_name: partyName.trim() || null,
          direction,
          reference_label: referenceLabel.trim() || null,
          billing_period_months: Number(periodMonths || "12"),
          periods_per_cycle: Number(periodsPerCycle || "1"),
          start_date: startDate || null,
          recurring_cost: canSeeCosts && recurringCost.trim() ? recurringCost.trim() : null,
          recurring_price: recurringPrice.trim() ? recurringPrice.trim() : null,
          auto_renew: autoRenew,
          notes: notes.trim() || null,
        }),
      }),
    onSuccess: (created) => {
      setCreateOpen(false);
      setActionMsg({
        kind: "success",
        text: `Created recurring subscription ${created.subscription_code} (next renewal: ${created.next_renewal_date}).`,
      });
      invalidateAll();
    },
  });

  const renewMut = useMutation<
    ServiceSubscription,
    ApiError,
    { id: string; periodMonths: number }
  >({
    mutationFn: ({ id }) =>
      apiRequest<ServiceSubscription>(`/service-subscriptions/${id}/renew`, {
        method: "POST",
        body: JSON.stringify({ periods: 1 }),
      }),
    onSuccess: (updated) => {
      setActionMsg({
        kind: "success",
        text: `Renewed ${updated.subscription_code} (+${updated.billing_period_months} mo). Next renewal: ${updated.next_renewal_date}.`,
      });
      invalidateAll();
    },
    onError: (err) => setActionMsg({ kind: "destructive", text: err.message }),
  });

  const statusMut = useMutation<
    ServiceSubscription,
    ApiError,
    { id: string; status: "active" | "paused" | "cancelled" }
  >({
    mutationFn: ({ id, status }) =>
      apiRequest<ServiceSubscription>(`/service-subscriptions/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: (updated) => {
      setActionMsg({
        kind: "success",
        text: `Updated ${updated.subscription_code} to ${updated.status}.`,
      });
      invalidateAll();
    },
    onError: (err) => setActionMsg({ kind: "destructive", text: err.message }),
  });

  const deleteMut = useMutation<void, ApiError, string>({
    mutationFn: (id) =>
      apiRequest(`/service-subscriptions/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeleteTarget(null);
      setActionMsg({ kind: "success", text: "Subscription deleted." });
      invalidateAll();
    },
    onError: (err) => {
      setDeleteTarget(null);
      setActionMsg({ kind: "destructive", text: err.message });
    },
  });

  const subs = subsQuery.data ?? [];
  const activeCount = subs.filter((s) => s.status === "active").length;
  const dueSoonCount = subs.filter((s) => s.renewal_status === "due_soon").length;
  const overdueCount = subs.filter((s) => s.renewal_status === "overdue").length;
  const activeClientPriceTotal = subs
    .filter((s) => s.status === "active" && s.direction === "customer" && s.recurring_price)
    .reduce((acc, s) => acc + Number(s.recurring_price || 0), 0);

  const previewNextRenewal = addCalendarMonthsIso(
    startDate,
    Math.max(1, Number(periodMonths || "12")) * Math.max(1, Number(periodsPerCycle || "1"))
  );

  const openCreateModal = () => {
    const firstSvc = serviceItemsQuery.data?.items?.[0];
    setServiceItemId(firstSvc?.id ?? "");
    setDirection("customer");
    setRecipientId("");
    setPartyName("");
    setReferenceLabel("");
    setPeriodMonths(String(firstSvc?.billing_period_months ?? 12));
    setPeriodsPerCycle("1");
    setStartDate(todayIso);
    setRecurringCost(firstSvc?.unit_cost ?? "0");
    setRecurringPrice(firstSvc?.selling_price ?? "");
    setAutoRenew(true);
    setNotes("");
    createMut.reset();
    setCreateOpen(true);
  };

  const handleExportSubscriptionsCsv = () => {
    const p = new URLSearchParams();
    if (directionFilter) p.set("direction", directionFilter);
    if (statusFilter) p.set("status_filter", statusFilter);
    if (search.trim()) p.set("search", search.trim());
    const qs = p.toString();
    window.location.href = `/api/service-subscriptions/export${qs ? `?${qs}` : ""}`;
  };

  return (
    <div className="space-y-4">
      <Tabs defaultValue="catalogue">
        <TabsList>
          <TabsTrigger value="catalogue">Service Catalogue</TabsTrigger>
          <TabsTrigger value="recurring">
            Recurring Renewals ({activeCount})
          </TabsTrigger>
        </TabsList>

        <TabsContent value="catalogue">
          <ItemsCataloguePage
            title="Services"
            fixedItemType="service"
          />
        </TabsContent>

        <TabsContent value="recurring" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h1 className="text-xl font-semibold tracking-tight">
                Recurring Service Schedules &amp; Renewals
              </h1>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" onClick={handleExportSubscriptionsCsv}>
                <Download className="h-4 w-4" />
                Export CSV
              </Button>
              {canWrite && (
                <Button onClick={openCreateModal}>
                  <Plus className="h-4 w-4" />
                  Add Recurring Service
                </Button>
              )}
            </div>
          </div>

          {actionMsg && (
            <Alert variant={actionMsg.kind === "success" ? "success" : "destructive"}>
              {actionMsg.text}
            </Alert>
          )}

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>Active Subscriptions</CardDescription>
                <CardTitle className="font-mono text-2xl">{activeCount}</CardTitle>
              </CardHeader>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>Due Within 30 Days</CardDescription>
                <CardTitle className="font-mono text-2xl text-amber-600">
                  {dueSoonCount}
                </CardTitle>
              </CardHeader>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>Overdue Renewals</CardDescription>
                <CardTitle className="font-mono text-2xl text-destructive">
                  {overdueCount}
                </CardTitle>
              </CardHeader>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>Active Client Cycle Value</CardDescription>
                <CardTitle className="font-mono text-2xl">
                  {formatCurrency(activeClientPriceTotal, symbol)}
                </CardTitle>
              </CardHeader>
            </Card>
          </div>

          <Card>
            <CardContent className="pt-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <Input
                  placeholder="Search subscription, service, client, or domain..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
                <Select
                  value={directionFilter}
                  onChange={(e) => setDirectionFilter(e.target.value)}
                >
                  <option value="">All Directions (Client &amp; Vendor)</option>
                  <option value="customer">Customer Subscriptions</option>
                  <option value="vendor">Vendor Renewals</option>
                </Select>
                <Select
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                >
                  <option value="">All Renewal States</option>
                  <option value="overdue">Overdue</option>
                  <option value="due_soon">Due Within 30 Days</option>
                  <option value="active">Active</option>
                  <option value="paused">Paused</option>
                  <option value="cancelled">Cancelled</option>
                </Select>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Code</TableHead>
                    <TableHead>Service</TableHead>
                    <TableHead>Client / Vendor</TableHead>
                    <TableHead>Period</TableHead>
                    <TableHead>Next Renewal</TableHead>
                    <TableHead className="text-right">Cost / Price</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {subsQuery.isLoading ? (
                    <TableRow>
                      <TableCell colSpan={8} className="py-8 text-center text-muted-foreground">
                        Loading recurring schedules...
                      </TableCell>
                    </TableRow>
                  ) : subs.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={8} className="py-8 text-center text-muted-foreground">
                        No recurring services found yet. Create a recurring Service item or click{" "}
                        <strong>Add Recurring Service</strong>.
                      </TableCell>
                    </TableRow>
                  ) : (
                    subs.map((s) => (
                      <TableRow key={s.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          {s.subscription_code}
                        </TableCell>
                        <TableCell>
                          <Link
                            to={`/inventory/${s.service_item_id}`}
                            className="font-medium text-primary hover:underline"
                          >
                            {s.service_name}
                          </Link>
                          <div className="font-mono text-xs text-muted-foreground">
                            {s.service_sku}
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex items-center gap-1.5">
                            <Badge variant="outline" className="text-[10px] capitalize">
                              {s.direction === "customer" ? "Client" : "Vendor"}
                            </Badge>
                            <span className="font-medium">{s.party_name}</span>
                          </div>
                          {s.reference_label && (
                            <div className="font-mono text-xs text-muted-foreground">
                              <SpecValue value={s.reference_label} />
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          Every {s.billing_period_months} mo
                          {s.renewal_count > 0 && (
                            <div className="text-[11px] text-muted-foreground">
                              Renewed {s.renewal_count}×
                            </div>
                          )}
                        </TableCell>
                        <TableCell className="font-mono text-xs">
                          <div>{s.next_renewal_date}</div>
                          <div className="text-[11px] text-muted-foreground">
                            Start: {s.start_date}
                          </div>
                        </TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {canSeeCosts && <div>Cost: {formatCurrency(s.recurring_cost, symbol)}</div>}
                          {s.recurring_price && (
                            <div className="font-semibold">
                              Price: {formatCurrency(s.recurring_price, symbol)}
                            </div>
                          )}
                        </TableCell>
                        <TableCell>
                          <Badge variant={renewalBadgeVariant(s.renewal_status)}>
                            {formatRenewalStatus(s)}
                          </Badge>
                        </TableCell>
                        <TableCell className="text-right">
                          {canWrite && (
                            <div className="inline-flex items-center gap-1">
                              {s.status !== "cancelled" && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={renewMut.isPending}
                                  onClick={() =>
                                    renewMut.mutate({
                                      id: s.id,
                                      periodMonths: s.billing_period_months,
                                    })
                                  }
                                >
                                  <RefreshCw className="h-3.5 w-3.5" />
                                  Renew (+{s.billing_period_months}m)
                                </Button>
                              )}
                              {s.status === "active" && (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() =>
                                    statusMut.mutate({ id: s.id, status: "paused" })
                                  }
                                >
                                  Pause
                                </Button>
                              )}
                              {s.status !== "active" && (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() =>
                                    statusMut.mutate({ id: s.id, status: "active" })
                                  }
                                >
                                  Activate
                                </Button>
                              )}
                              {s.status !== "cancelled" && (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() =>
                                    statusMut.mutate({ id: s.id, status: "cancelled" })
                                  }
                                >
                                  Cancel
                                </Button>
                              )}
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive hover:text-destructive"
                                onClick={() => setDeleteTarget(s)}
                                title="Delete subscription"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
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

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <CalendarClock className="h-4 w-4" />
              Add Recurring Service Schedule
            </DialogTitle>
            <DialogDescription>
              Schedule a 12-month or custom-period domain, hosting, or software service renewal.
            </DialogDescription>
          </DialogHeader>

          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              createMut.mutate();
            }}
          >
            {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}

            <div className="space-y-1">
              <Label>Service Item *</Label>
              <ItemQuickAddSelect
                allowedTypes={["service"]}
                value={serviceItemId}
                onChange={(v, created) => {
                  const id = v;
                  setServiceItemId(id);
                  const found =
                    created ?? (serviceItemsQuery.data?.items ?? []).find((x) => x.id === id);
                  if (found) {
                    setPeriodMonths(String(found.billing_period_months ?? 12));
                    setRecurringCost(found.unit_cost ?? "0");
                    setRecurringPrice(found.selling_price ?? "");
                  }
                }}
              >
                <option value="">Select service...</option>
                {(serviceItemsQuery.data?.items ?? []).map((it) => (
                  <option key={it.id} value={it.id}>
                    {it.sku} — {it.name} (
                    {it.is_recurring ? `${it.billing_period_months ?? 12} mo` : "One-time"})
                  </option>
                ))}
              </ItemQuickAddSelect>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Direction</Label>
                <Select
                  value={direction}
                  onChange={(e) => setDirection(e.target.value as "customer" | "vendor")}
                >
                  <option value="customer">Customer Subscription (Sales)</option>
                  <option value="vendor">Vendor Renewal (Expense)</option>
                </Select>
              </div>
              <div className="space-y-1">
                <Label>Saved Client / Vendor</Label>
                <RecipientSelectField
                  value={recipientId}
                  onChange={(rid) => {
                    setRecipientId(rid);
                    const rec = (recipientsQuery.data ?? []).find((r) => r.id === rid);
                    if (rec) setPartyName(rec.company_name || rec.name);
                  }}
                  recipients={recipientsQuery.data ?? []}
                  defaultType={direction === "vendor" ? "vendor" : "customer"}
                  allowTypeSelection
                  emptyLabel="Enter name manually..."
                  addLabel="+ Add new client / vendor..."
                  onCreated={(rec) => setPartyName(rec.company_name || rec.name)}
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Client / Vendor Name *</Label>
                <Input
                  value={partyName}
                  onChange={(e) => setPartyName(e.target.value)}
                  placeholder="Enter client or vendor name"
                />
              </div>
              <div className="space-y-1">
                <Label>Domain / Reference (optional)</Label>
                <Input
                  value={referenceLabel}
                  onChange={(e) => setReferenceLabel(e.target.value)}
                  placeholder="e.g. example.com or License Key"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1">
                <Label>Period (Months)</Label>
                <Input
                  type="number"
                  min="1"
                  max="120"
                  value={periodMonths}
                  onChange={(e) => setPeriodMonths(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Cycles Included</Label>
                <Input
                  type="number"
                  min="1"
                  max="60"
                  value={periodsPerCycle}
                  onChange={(e) => setPeriodsPerCycle(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Start Date</Label>
                <Input
                  type="date"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                />
              </div>
            </div>

            {previewNextRenewal && (
              <div className="rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
                Next Renewal Date: <span className="font-mono font-semibold text-foreground">{previewNextRenewal}</span>
              </div>
            )}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {canSeeCosts && (
                <div className="space-y-1">
                  <Label>Recurring Cost ({symbol})</Label>
                  <Input
                    type="number"
                    min="0"
                    step="any"
                    value={recurringCost}
                    onChange={(e) => setRecurringCost(e.target.value)}
                  />
                </div>
              )}
              <div className="space-y-1">
                <Label>Recurring Price ({symbol})</Label>
                <Input
                  type="number"
                  min="0"
                  step="any"
                  placeholder="Optional"
                  value={recurringPrice}
                  onChange={(e) => setRecurringPrice(e.target.value)}
                />
              </div>
            </div>

            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={autoRenew}
                onChange={(e) => setAutoRenew(e.target.checked)}
              />
              Auto-Renew Enabled
            </label>

            <div className="space-y-1">
              <Label>Notes</Label>
              <Textarea
                rows={2}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Optional renewal instructions..."
              />
            </div>

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                Cancel
              </Button>
              <Button
                type="submit"
                disabled={!serviceItemId || !partyName.trim() || createMut.isPending}
              >
                {createMut.isPending ? "Saving..." : "Save Schedule"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <ConfirmDeleteDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(o) => !o && setDeleteTarget(null)}
        title={`Delete Subscription ${deleteTarget?.subscription_code ?? ""}`}
        description="Permanently delete this recurring service schedule?"
        isDeleting={deleteMut.isPending}
        onConfirm={() => deleteTarget && deleteMut.mutate(deleteTarget.id)}
      />
    </div>
  );
}
