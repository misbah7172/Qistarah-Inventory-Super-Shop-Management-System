import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Building2, Calculator, Eye, Plus, Undo2 } from "lucide-react";
import { useMemo, useState } from "react";

import { BranchBadge } from "@/components/common/BranchBadge";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import {
  AccountQuickAddSelect,
  LocationQuickAddSelect,
  PartyQuickAddSelect,
} from "@/components/common/QuickAddEntity";
import { QUICK_ADD_SUBTYPES } from "@/lib/accounts";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type {
  Account,
  DepreciationPreviewOut,
  DepreciationRunOut,
  FixedAssetAcquisitionMode,
  FixedAssetOut,
  FixedAssetScheduleLine,
  FixedAssetStatus,
  Location,
  VendorSummary,
} from "@/types/api";

const STATUS_VARIANT: Record<
  FixedAssetStatus,
  "success" | "secondary" | "outline" | "destructive"
> = {
  active: "success",
  fully_depreciated: "secondary",
  disposed: "outline",
  voided: "destructive",
};

const CONTROL_SUBTYPES = new Set([
  "inventory",
  "inventory_in_transit",
  "shipped_not_invoiced",
  "accounts_receivable",
  "accounts_payable",
  "grni",
  "prepaid_unreceived",
  "vendor_advance",
]);

const today = () => new Date().toISOString().slice(0, 10);

function lastMonthEnd(): string {
  const d = new Date();
  const end = new Date(Date.UTC(d.getFullYear(), d.getMonth(), 0));
  return end.toISOString().slice(0, 10);
}

function newKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random()}`;
}

interface AssetForm {
  name: string;
  category: string;
  tag_number: string;
  location_id: string;
  vendor_id: string;
  acquisition_date: string;
  in_service_date: string;
  cost: string;
  salvage_value: string;
  useful_life_months: string;
  acquisition_mode: FixedAssetAcquisitionMode;
  acquisition_offset_account_id: string;
  asset_account_id: string;
  accumulated_depreciation_account_id: string;
  depreciation_expense_account_id: string;
  opening_accumulated_depreciation: string;
  opening_depreciated_through: string;
}

const emptyForm = (): AssetForm => ({
  name: "",
  category: "",
  tag_number: "",
  location_id: "",
  vendor_id: "",
  acquisition_date: today(),
  in_service_date: "",
  cost: "",
  salvage_value: "",
  useful_life_months: "36",
  acquisition_mode: "post_journal",
  acquisition_offset_account_id: "",
  asset_account_id: "",
  accumulated_depreciation_account_id: "",
  depreciation_expense_account_id: "",
  opening_accumulated_depreciation: "",
  opening_depreciated_through: "",
});

export function FixedAssetsPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canWrite = hasPermission("fixed_assets:write");
  const canDepreciate = hasPermission("fixed_assets:depreciate");
  const money = (v: string | null | undefined) => formatCurrency(v ?? "0", symbol);

  const [statusFilter, setStatusFilter] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [form, setForm] = useState<AssetForm>(emptyForm);
  const [createKey, setCreateKey] = useState(newKey);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [runOpen, setRunOpen] = useState(false);
  const [periodEnd, setPeriodEnd] = useState(lastMonthEnd);
  const [action, setAction] = useState<"dispose" | "void" | "undo" | null>(null);
  const [disposalDate, setDisposalDate] = useState(today);
  const [proceeds, setProceeds] = useState("");
  const [proceedsAccount, setProceedsAccount] = useState("");
  const [reason, setReason] = useState("");
  const [reverseRun, setReverseRun] = useState<DepreciationRunOut | null>(null);

  const set = (patch: Partial<AssetForm>) => setForm((f) => ({ ...f, ...patch }));

  const assetsQuery = useQuery({
    queryKey: ["fixed-assets", "list", statusFilter],
    queryFn: () =>
      apiRequest<FixedAssetOut[]>(
        `/fixed-assets${statusFilter ? `?status=${statusFilter}` : ""}`
      ),
  });
  const runsQuery = useQuery({
    queryKey: ["fixed-assets", "runs"],
    queryFn: () => apiRequest<DepreciationRunOut[]>("/fixed-assets/depreciation/runs"),
  });
  const needsLookups = createOpen || action === "dispose";
  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: needsLookups,
  });
  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: createOpen,
  });
  const vendorsQuery = useQuery({
    queryKey: ["payables", "vendors"],
    queryFn: () => apiRequest<VendorSummary[]>("/payables/vendors"),
    enabled: createOpen && hasPermission("payables:read"),
  });
  const detailQuery = useQuery({
    queryKey: ["fixed-assets", "detail", detailId],
    queryFn: () => apiRequest<FixedAssetOut>(`/fixed-assets/${detailId}`),
    enabled: !!detailId,
  });
  const scheduleQuery = useQuery({
    queryKey: ["fixed-assets", "schedule", detailId],
    queryFn: () => apiRequest<FixedAssetScheduleLine[]>(`/fixed-assets/${detailId}/schedule`),
    enabled: !!detailId,
  });
  const previewQuery = useQuery({
    queryKey: ["fixed-assets", "preview", periodEnd],
    queryFn: () =>
      apiRequest<DepreciationPreviewOut>(
        `/fixed-assets/depreciation/preview?period_end=${periodEnd}`
      ),
    enabled: runOpen && !!periodEnd,
  });

  const accounts = useMemo(
    () => (accountsQuery.data ?? []).filter((a) => a.is_active),
    [accountsQuery.data]
  );
  const bySubtype = (s: string) => accounts.filter((a) => a.account_subtype === s);
  const offsetAccounts = accounts.filter(
    (a) =>
      !CONTROL_SUBTYPES.has(a.account_subtype) &&
      a.account_subtype !== "fixed_asset" &&
      a.account_subtype !== "accumulated_depreciation"
  );
  const proceedsAccounts = offsetAccounts.filter(
    (a) => a.account_subtype !== "opening_balance_equity"
  );
  const expenseAccounts = accounts.filter((a) => a.account_type === "expense");

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["fixed-assets"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["banking"] });
  };

  const createMut = useMutation<FixedAssetOut, ApiError>({
    mutationFn: () =>
      apiRequest<FixedAssetOut>("/fixed-assets", {
        method: "POST",
        headers: { "Idempotency-Key": createKey },
        body: JSON.stringify({
          name: form.name.trim(),
          category: form.category.trim() || null,
          tag_number: form.tag_number.trim() || null,
          location_id: form.location_id || null,
          vendor_id: form.vendor_id || null,
          acquisition_date: form.acquisition_date,
          in_service_date: form.in_service_date || null,
          cost: form.cost,
          salvage_value: form.salvage_value || "0",
          useful_life_months: Number(form.useful_life_months),
          acquisition_mode: form.acquisition_mode,
          acquisition_offset_account_id:
            form.acquisition_mode === "post_journal"
              ? form.acquisition_offset_account_id || null
              : null,
          asset_account_id: form.asset_account_id || null,
          accumulated_depreciation_account_id: form.accumulated_depreciation_account_id || null,
          depreciation_expense_account_id: form.depreciation_expense_account_id || null,
          opening_accumulated_depreciation: form.opening_accumulated_depreciation || "0",
          opening_depreciated_through: form.opening_depreciated_through || null,
        }),
      }),
    onSuccess: () => {
      setCreateOpen(false);
      invalidate();
    },
  });

  const runMut = useMutation<DepreciationRunOut[], ApiError>({
    mutationFn: () =>
      apiRequest<DepreciationRunOut[]>("/fixed-assets/depreciation/run", {
        method: "POST",
        body: JSON.stringify({ period_end: periodEnd }),
      }),
    onSuccess: () => {
      setRunOpen(false);
      invalidate();
    },
  });

  const reverseMut = useMutation<DepreciationRunOut, ApiError>({
    mutationFn: () =>
      apiRequest<DepreciationRunOut>(
        `/fixed-assets/depreciation/runs/${reverseRun?.id}/reverse`,
        { method: "POST", body: JSON.stringify({ reason: reason.trim() }) }
      ),
    onSuccess: () => {
      setReverseRun(null);
      invalidate();
    },
  });

  const actionMut = useMutation<FixedAssetOut, ApiError>({
    mutationFn: () => {
      if (action === "dispose") {
        return apiRequest<FixedAssetOut>(`/fixed-assets/${detailId}/dispose`, {
          method: "POST",
          body: JSON.stringify({
            disposal_date: disposalDate,
            proceeds: proceeds || "0",
            proceeds_account_id: proceedsAccount || null,
            notes: reason.trim() || null,
          }),
        });
      }
      const path = action === "void" ? "void" : "undo-disposal";
      return apiRequest<FixedAssetOut>(`/fixed-assets/${detailId}/${path}`, {
        method: "POST",
        body: JSON.stringify({ reason: reason.trim() }),
      });
    },
    onSuccess: () => {
      setAction(null);
      invalidate();
    },
  });

  const openCreate = () => {
    setForm(emptyForm());
    setCreateKey(newKey());
    createMut.reset();
    setCreateOpen(true);
  };
  const openAction = (a: "dispose" | "void" | "undo") => {
    setReason("");
    setProceeds("");
    setProceedsAccount("");
    setDisposalDate(today());
    actionMut.reset();
    setAction(a);
  };

  const assets = assetsQuery.data ?? [];
  const totals = assets
    .filter((a) => a.status === "active" || a.status === "fully_depreciated")
    .reduce(
      (t, a) => ({
        cost: t.cost + Number(a.cost),
        accum: t.accum + Number(a.accumulated_depreciation),
        book: t.book + Number(a.book_value),
      }),
      { cost: 0, accum: 0, book: 0 }
    );
  const detail = detailQuery.data;
  const live = detail && (detail.status === "active" || detail.status === "fully_depreciated");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold">
            <Building2 className="h-6 w-6" /> Fixed Assets
          </h1>
        </div>
        <div className="flex gap-2">
          {canDepreciate && (
            <Button variant="outline" onClick={() => { runMut.reset(); setRunOpen(true); }}>
              <Calculator className="mr-2 h-4 w-4" /> Run depreciation
            </Button>
          )}
          {canWrite && (
            <Button onClick={openCreate}>
              <Plus className="mr-2 h-4 w-4" /> New asset
            </Button>
          )}
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        {[
          ["Cost (in use)", totals.cost],
          ["Accumulated depreciation", totals.accum],
          ["Net book value", totals.book],
        ].map(([label, v]) => (
          <Card key={label as string}>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm font-medium text-muted-foreground">{label}</CardTitle>
            </CardHeader>
            <CardContent className="text-2xl font-semibold">
              {formatCurrency(String(v), symbol)}
            </CardContent>
          </Card>
        ))}
      </div>

      <Tabs defaultValue="register">
        <TabsList>
          <TabsTrigger value="register">Register</TabsTrigger>
          <TabsTrigger value="runs">Depreciation runs</TabsTrigger>
        </TabsList>

        <TabsContent value="register" className="space-y-3">
          <div className="flex items-center gap-2">
            <Label htmlFor="fa-status">Status</Label>
            <Select
              id="fa-status"
              className="w-48"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="">All</option>
              <option value="active">Active</option>
              <option value="fully_depreciated">Fully depreciated</option>
              <option value="disposed">Disposed</option>
              <option value="voided">Voided</option>
            </Select>
          </div>
          {assetsQuery.isError && (
            <Alert variant="destructive">{(assetsQuery.error as Error).message}</Alert>
          )}
          <Card>
            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead>Asset</TableHead>
                  <TableHead>Category</TableHead>
                  <TableHead>In service</TableHead>
                  <TableHead className="text-right">Cost</TableHead>
                  <TableHead className="text-right">Monthly</TableHead>
                  <TableHead className="text-right">Accumulated</TableHead>
                  <TableHead className="text-right">Book value</TableHead>
                  <TableHead>Through</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead />
                </TableRow>
              </TableHeader>
              <TableBody>
                {assets.length === 0 && (
                  <TableRow>
                    <TableCell colSpan={10} className="text-center text-muted-foreground">
                      {assetsQuery.isLoading ? "Loading…" : "No fixed assets yet."}
                    </TableCell>
                  </TableRow>
                )}
                {assets.map((a) => (
                  <TableRow key={a.id}>
                    <TableCell>
                      <div className="font-medium">{a.name}</div>
                      <div className="text-xs text-muted-foreground">
                        {a.asset_number}
                        {a.tag_number ? ` · ${a.tag_number}` : ""}
                        <BranchBadge code={a.branch_code} />
                      </div>
                    </TableCell>
                    <TableCell>{a.category ?? "—"}</TableCell>
                    <TableCell>{a.in_service_date}</TableCell>
                    <TableCell className="text-right">{money(a.cost)}</TableCell>
                    <TableCell className="text-right">{money(a.monthly_depreciation)}</TableCell>
                    <TableCell className="text-right">
                      {money(a.accumulated_depreciation)}
                    </TableCell>
                    <TableCell className="text-right">{money(a.book_value)}</TableCell>
                    <TableCell>{a.depreciated_through ?? "—"}</TableCell>
                    <TableCell>
                      <Badge variant={STATUS_VARIANT[a.status]}>
                        {a.status.replace("_", " ")}
                      </Badge>
                    </TableCell>
                    <TableCell>
                      <Button size="sm" variant="ghost" onClick={() => setDetailId(a.id)}>
                        <Eye className="h-4 w-4" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Card>
        </TabsContent>

        <TabsContent value="runs">
          <Card>
            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead>Run</TableHead>
                  <TableHead>Month ending</TableHead>
                  <TableHead className="text-right">Assets</TableHead>
                  <TableHead className="text-right">Amount</TableHead>
                  <TableHead>By</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead />
                </TableRow>
              </TableHeader>
              <TableBody>
                {(runsQuery.data ?? []).length === 0 && (
                  <TableRow>
                    <TableCell colSpan={7} className="text-center text-muted-foreground">
                      No depreciation runs yet.
                    </TableCell>
                  </TableRow>
                )}
                {(runsQuery.data ?? []).map((r) => (
                  <TableRow key={r.id}>
                    <TableCell className="font-medium">{r.run_number}</TableCell>
                    <TableCell>{r.period_end}</TableCell>
                    <TableCell className="text-right">{r.asset_count}</TableCell>
                    <TableCell className="text-right">{money(r.total_amount)}</TableCell>
                    <TableCell>{r.created_by_username ?? "—"}</TableCell>
                    <TableCell>
                      <Badge variant={r.status === "posted" ? "success" : "outline"}>
                        {r.status}
                      </Badge>
                      {r.reversal_reason && (
                        <div className="text-xs text-muted-foreground">{r.reversal_reason}</div>
                      )}
                    </TableCell>
                    <TableCell>
                      {canDepreciate && r.status === "posted" && (
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => {
                            setReason("");
                            reverseMut.reset();
                            setReverseRun(r);
                          }}
                        >
                          <Undo2 className="mr-1 h-4 w-4" /> Reverse
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Card>
        </TabsContent>
      </Tabs>

      {/* ---- create */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle>New fixed asset</DialogTitle>
            <DialogDescription>
              Straight-line monthly depreciation from the in-service month (full-month
              convention). Leave accounts blank to use 1500 / 1550 / 6200.
            </DialogDescription>
          </DialogHeader>
          <div className="grid max-h-[65vh] gap-3 overflow-y-auto pr-1 sm:grid-cols-2">
            <div className="space-y-1 sm:col-span-2">
              <Label>Name</Label>
              <Input value={form.name} onChange={(e) => set({ name: e.target.value })} />
            </div>
            <div className="space-y-1">
              <Label>Category</Label>
              <Input
                value={form.category}
                placeholder="Vehicles, IT equipment…"
                onChange={(e) => set({ category: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Tag / serial</Label>
              <Input
                value={form.tag_number}
                onChange={(e) => set({ tag_number: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Location</Label>
              <LocationQuickAddSelect
                value={form.location_id}
                onChange={(v) => set({ location_id: v })}
              >
                <option value="">—</option>
                {(locationsQuery.data ?? []).map((l) => (
                  <option key={l.id} value={l.id}>
                    {l.code} - {l.name}
                  </option>
                ))}
              </LocationQuickAddSelect>
            </div>
            <div className="space-y-1">
              <Label>Vendor</Label>
              <PartyQuickAddSelect partyType="vendor" value={form.vendor_id} onChange={(v) => set({ vendor_id: v })}>
                <option value="">—</option>
                {(vendorsQuery.data ?? []).map((v) => (
                  <option key={v.recipient.id} value={v.recipient.id}>
                    {v.recipient.name}
                  </option>
                ))}
              </PartyQuickAddSelect>
            </div>
            <div className="space-y-1">
              <Label>Acquisition date</Label>
              <Input
                type="date"
                value={form.acquisition_date}
                onChange={(e) => set({ acquisition_date: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>In-service date (optional)</Label>
              <Input
                type="date"
                value={form.in_service_date}
                onChange={(e) => set({ in_service_date: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Cost</Label>
              <Input
                inputMode="decimal"
                value={form.cost}
                onChange={(e) => set({ cost: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Salvage value</Label>
              <Input
                inputMode="decimal"
                value={form.salvage_value}
                placeholder="0"
                onChange={(e) => set({ salvage_value: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Useful life (months)</Label>
              <Input
                inputMode="numeric"
                value={form.useful_life_months}
                onChange={(e) => set({ useful_life_months: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Acquisition accounting</Label>
              <Select
                value={form.acquisition_mode}
                onChange={(e) =>
                  set({ acquisition_mode: e.target.value as FixedAssetAcquisitionMode })
                }
              >
                <option value="post_journal">Post journal now (paid / opening balance)</option>
                <option value="already_recorded">Already recorded (e.g. via vendor bill)</option>
              </Select>
            </div>
            {form.acquisition_mode === "post_journal" && (
              <div className="space-y-1 sm:col-span-2">
                <Label>Paid from / offset account</Label>
                <AccountQuickAddSelect
                  allowedSubtypes={QUICK_ADD_SUBTYPES.assetOffset}
                  value={form.acquisition_offset_account_id}
                  onChange={(v) => set({ acquisition_offset_account_id: v })}
                >
                  <option value="">Select…</option>
                  {offsetAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.code} - {a.name}
                    </option>
                  ))}
                </AccountQuickAddSelect>
              </div>
            )}
            <div className="space-y-1">
              <Label>Asset account</Label>
              <AccountQuickAddSelect
                allowedSubtypes={QUICK_ADD_SUBTYPES.fixedAsset}
                value={form.asset_account_id}
                onChange={(v) => set({ asset_account_id: v })}
              >
                <option value="">Default (1500)</option>
                {bySubtype("fixed_asset").map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} - {a.name}
                  </option>
                ))}
              </AccountQuickAddSelect>
            </div>
            <div className="space-y-1">
              <Label>Accumulated depreciation account</Label>
              <AccountQuickAddSelect
                allowedSubtypes={QUICK_ADD_SUBTYPES.accumulatedDepreciation}
                value={form.accumulated_depreciation_account_id}
                onChange={(v) => set({ accumulated_depreciation_account_id: v })}
              >
                <option value="">Default (1550)</option>
                {bySubtype("accumulated_depreciation").map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} - {a.name}
                  </option>
                ))}
              </AccountQuickAddSelect>
            </div>
            <div className="space-y-1">
              <Label>Depreciation expense account</Label>
              <AccountQuickAddSelect
                allowedSubtypes={QUICK_ADD_SUBTYPES.expense}
                value={form.depreciation_expense_account_id}
                onChange={(v) => set({ depreciation_expense_account_id: v })}
              >
                <option value="">Default (6200)</option>
                {expenseAccounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} - {a.name}
                  </option>
                ))}
              </AccountQuickAddSelect>
            </div>
            <div />
            <div className="space-y-1">
              <Label>Opening accumulated depreciation</Label>
              <Input
                inputMode="decimal"
                placeholder="0 (imported assets only)"
                value={form.opening_accumulated_depreciation}
                onChange={(e) => set({ opening_accumulated_depreciation: e.target.value })}
              />
            </div>
            <div className="space-y-1">
              <Label>Opening depreciation through</Label>
              <Input
                type="date"
                value={form.opening_depreciated_through}
                onChange={(e) => set({ opening_depreciated_through: e.target.value })}
              />
            </div>
          </div>
          {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                createMut.isPending || !form.name.trim() || !form.cost || !form.useful_life_months
              }
              onClick={() => createMut.mutate()}
            >
              Save asset
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ---- run depreciation */}
      <Dialog open={runOpen} onOpenChange={setRunOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Run depreciation</DialogTitle>
            <DialogDescription>
              Posts every pending month up to the selected month end, one journal per month
              (Dr Depreciation Expense / Cr Accumulated Depreciation). Months must be open.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1">
            <Label>Through month ending</Label>
            <Input type="date" value={periodEnd} onChange={(e) => setPeriodEnd(e.target.value)} />
          </div>
          <div className="max-h-72 overflow-y-auto rounded border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Month</TableHead>
                  <TableHead>Asset</TableHead>
                  <TableHead className="text-right">Amount</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(previewQuery.data?.lines ?? []).length === 0 && (
                  <TableRow>
                    <TableCell colSpan={3} className="text-center text-muted-foreground">
                      {previewQuery.isLoading ? "Calculating…" : "Nothing to depreciate."}
                    </TableCell>
                  </TableRow>
                )}
                {(previewQuery.data?.lines ?? []).map((l) => (
                  <TableRow key={`${l.asset_id}-${l.period_end}`}>
                    <TableCell>{l.period_end}</TableCell>
                    <TableCell>
                      {l.asset_number} {l.asset_name}
                    </TableCell>
                    <TableCell className="text-right">{money(l.amount)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          <div className="text-right font-semibold">
            Total: {money(previewQuery.data?.total_amount)}
          </div>
          {previewQuery.isError && (
            <Alert variant="destructive">{(previewQuery.error as Error).message}</Alert>
          )}
          {runMut.isError && <Alert variant="destructive">{runMut.error.message}</Alert>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setRunOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={runMut.isPending || !(previewQuery.data?.lines ?? []).length}
              onClick={() => runMut.mutate()}
            >
              Post depreciation
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ---- reverse run */}
      <Dialog open={!!reverseRun} onOpenChange={(o) => !o && setReverseRun(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse {reverseRun?.run_number}</DialogTitle>
            <DialogDescription>
              Posts a reversing journal. Only the latest month for each asset can be reversed,
              and not for disposed assets.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1">
            <Label>Reason</Label>
            <Input value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          {reverseMut.isError && <Alert variant="destructive">{reverseMut.error.message}</Alert>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setReverseRun(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={reverseMut.isPending || reason.trim().length < 3}
              onClick={() => reverseMut.mutate()}
            >
              Reverse run
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ---- detail */}
      <Dialog open={!!detailId} onOpenChange={(o) => !o && setDetailId(null)}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle>
              {detail ? `${detail.asset_number} — ${detail.name}` : "Fixed asset"}
            </DialogTitle>
            <DialogDescription>
              {detail &&
                `${detail.asset_account_name} · ${detail.accumulated_depreciation_account_name} · ${detail.depreciation_expense_account_name}`}
            </DialogDescription>
          </DialogHeader>
          {detail && (
            <div className="space-y-4">
              <div className="grid gap-2 text-sm sm:grid-cols-4">
                <div>
                  <div className="text-muted-foreground">Cost</div>
                  {money(detail.cost)}
                </div>
                <div>
                  <div className="text-muted-foreground">Salvage</div>
                  {money(detail.salvage_value)}
                </div>
                <div>
                  <div className="text-muted-foreground">Life</div>
                  {detail.useful_life_months} months
                </div>
                <div>
                  <div className="text-muted-foreground">Book value</div>
                  {money(detail.book_value)}
                </div>
                <div>
                  <div className="text-muted-foreground">Location</div>
                  {detail.location_name ?? "—"}
                </div>
                <div>
                  <div className="text-muted-foreground">Vendor</div>
                  {detail.vendor_name ?? "—"}
                </div>
                <div>
                  <div className="text-muted-foreground">Status</div>
                  <Badge variant={STATUS_VARIANT[detail.status]}>
                    {detail.status.replace("_", " ")}
                  </Badge>
                </div>
                {detail.disposal_date && (
                  <div>
                    <div className="text-muted-foreground">Disposed</div>
                    {detail.disposal_date} · gain/loss {money(detail.disposal_gain_loss)}
                  </div>
                )}
                {detail.void_reason && (
                  <div className="sm:col-span-4">
                    <div className="text-muted-foreground">Void reason</div>
                    {detail.void_reason}
                  </div>
                )}
              </div>
              <div className="max-h-72 overflow-y-auto rounded border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Month</TableHead>
                      <TableHead className="text-right">Depreciation</TableHead>
                      <TableHead className="text-right">Accumulated</TableHead>
                      <TableHead className="text-right">Book value</TableHead>
                      <TableHead>Status</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(scheduleQuery.data ?? []).map((s) => (
                      <TableRow key={`${s.status}-${s.period_end}`}>
                        <TableCell>{s.period_end}</TableCell>
                        <TableCell className="text-right">{money(s.amount)}</TableCell>
                        <TableCell className="text-right">{money(s.accumulated)}</TableCell>
                        <TableCell className="text-right">{money(s.book_value)}</TableCell>
                        <TableCell>
                          <Badge
                            variant={
                              s.status === "posted"
                                ? "success"
                                : s.status === "opening"
                                  ? "secondary"
                                  : "outline"
                            }
                          >
                            {s.status}
                          </Badge>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            </div>
          )}
          <DialogFooter>
            {canWrite && live && (
              <>
                <Button variant="outline" onClick={() => openAction("void")}>
                  <Ban className="mr-2 h-4 w-4" /> Void
                </Button>
                <Button onClick={() => openAction("dispose")}>Dispose / sell</Button>
              </>
            )}
            {canWrite && detail?.status === "disposed" && (
              <Button variant="outline" onClick={() => openAction("undo")}>
                <Undo2 className="mr-2 h-4 w-4" /> Undo disposal
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* ---- dispose / void / undo */}
      <Dialog open={!!action} onOpenChange={(o) => !o && setAction(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {action === "dispose"
                ? "Dispose of asset"
                : action === "void"
                  ? "Void asset"
                  : "Undo disposal"}
            </DialogTitle>
            <DialogDescription>
              {action === "dispose"
                ? "Depreciation must be posted through the month before disposal. The difference between proceeds and book value is booked to 4900 Gain / Loss on Asset Disposal."
                : action === "void"
                  ? "For assets entered by mistake with no depreciation posted. The acquisition journal is reversed."
                  : "Reverses the disposal journal and returns the asset to the register."}
            </DialogDescription>
          </DialogHeader>
          {action === "dispose" ? (
            <div className="space-y-3">
              <div className="space-y-1">
                <Label>Disposal date</Label>
                <Input
                  type="date"
                  value={disposalDate}
                  onChange={(e) => setDisposalDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Sale proceeds</Label>
                <Input
                  inputMode="decimal"
                  placeholder="0 (scrapped)"
                  value={proceeds}
                  onChange={(e) => setProceeds(e.target.value)}
                />
              </div>
              {Number(proceeds) > 0 && (
                <div className="space-y-1">
                  <Label>Proceeds deposited to</Label>
                  <AccountQuickAddSelect
                    allowedSubtypes={QUICK_ADD_SUBTYPES.assetOffset}
                    value={proceedsAccount}
                    onChange={(v) => setProceedsAccount(v)}
                  >
                    <option value="">Select…</option>
                    {proceedsAccounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.code} - {a.name}
                      </option>
                    ))}
                  </AccountQuickAddSelect>
                </div>
              )}
              <div className="space-y-1">
                <Label>Notes</Label>
                <Input value={reason} onChange={(e) => setReason(e.target.value)} />
              </div>
            </div>
          ) : (
            <div className="space-y-1">
              <Label>Reason</Label>
              <Input value={reason} onChange={(e) => setReason(e.target.value)} />
            </div>
          )}
          {actionMut.isError && <Alert variant="destructive">{actionMut.error.message}</Alert>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setAction(null)}>
              Cancel
            </Button>
            <Button
              variant={action === "dispose" ? "default" : "destructive"}
              disabled={
                actionMut.isPending ||
                (action !== "dispose" && reason.trim().length < 3) ||
                (action === "dispose" && Number(proceeds) > 0 && !proceedsAccount)
              }
              onClick={() => actionMut.mutate()}
            >
              Confirm
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
