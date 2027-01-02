import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Plus, Repeat, Square, Trash2, Zap } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { BranchBadge } from "@/components/common/BranchBadge";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import {
  AccountQuickAddSelect,
  ItemQuickAddSelect,
  PartyQuickAddSelect,
} from "@/components/common/QuickAddEntity";
import { UnitPicker } from "@/components/common/UnitPicker";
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
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { lineFields, priceInUnit, type LineUnit } from "@/lib/units";
import type {
  Account,
  CustomerSummary,
  ItemWithStock,
  PaginatedResponse,
  RecurringFrequency,
  RecurringRunDueResult,
  RecurringRunOut,
  RecurringTemplateOut,
  RecurringTemplateType,
  VendorSummary,
} from "@/types/api";

const TYPE_LABEL: Record<RecurringTemplateType, string> = {
  journal_entry: "Journal entry",
  vendor_bill: "Vendor bill",
  sales_invoice: "Sales invoice",
};

const DOC_LINK: Record<RecurringTemplateType, string> = {
  journal_entry: "/accounting",
  vendor_bill: "/bills",
  sales_invoice: "/invoices",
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
  "opening_balance_equity",
]);

interface DraftLine {
  account_id: string;
  item_id: string;
  description: string;
  debit: string;
  credit: string;
  quantity: string;
  unit_price: string;
  /** Unit of the quantity and price (sales lines). */
  unit: LineUnit;
}

const emptyLine = (): DraftLine => ({
  account_id: "",
  item_id: "",
  description: "",
  debit: "",
  credit: "",
  quantity: "1",
  unit_price: "",
  unit: null,
});

const today = () => new Date().toISOString().slice(0, 10);

function scheduleText(t: RecurringTemplateOut): string {
  const unit = t.frequency.replace("ly", "").replace("dai", "day");
  const every = t.interval_count === 1 ? t.frequency : `every ${t.interval_count} ${unit}s`;
  const limit = t.max_occurrences
    ? `, ${t.max_occurrences} times`
    : t.end_date
      ? `, until ${t.end_date}`
      : "";
  return `${every} from ${t.start_date}${limit}`;
}

export function RecurringPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canWrite = hasPermission("recurring:write");

  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [ttype, setTtype] = useState<RecurringTemplateType>("journal_entry");
  const [frequency, setFrequency] = useState<RecurringFrequency>("monthly");
  const [intervalCount, setIntervalCount] = useState("1");
  const [startDate, setStartDate] = useState(today);
  const [endDate, setEndDate] = useState("");
  const [maxOcc, setMaxOcc] = useState("");
  const [dueDays, setDueDays] = useState("");
  const [memo, setMemo] = useState("");
  const [partyId, setPartyId] = useState("");
  const [lines, setLines] = useState<DraftLine[]>([emptyLine(), emptyLine()]);
  const [runResult, setRunResult] = useState<RecurringRunDueResult | null>(null);

  const templatesQuery = useQuery({
    queryKey: ["recurring", "templates"],
    queryFn: () => apiRequest<RecurringTemplateOut[]>("/recurring/templates"),
  });
  const runsQuery = useQuery({
    queryKey: ["recurring", "runs"],
    queryFn: () => apiRequest<RecurringRunOut[]>("/recurring/runs?limit=50"),
  });
  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: createOpen,
  });
  const vendorsQuery = useQuery({
    queryKey: ["payables", "vendors"],
    queryFn: () => apiRequest<VendorSummary[]>("/payables/vendors"),
    enabled: createOpen && ttype === "vendor_bill",
  });
  const customersQuery = useQuery({
    queryKey: ["sales", "customers"],
    queryFn: () => apiRequest<CustomerSummary[]>("/sales/customers"),
    enabled: createOpen && ttype === "sales_invoice",
  });
  const itemsQuery = useQuery({
    queryKey: ["items", "recurring-picker"],
    queryFn: () => apiRequest<PaginatedResponse<ItemWithStock>>("/items?page=1&page_size=200"),
    enabled: createOpen && ttype === "sales_invoice",
  });

  const accounts = (accountsQuery.data ?? []).filter(
    (a) => a.is_active && (ttype !== "vendor_bill" || !CONTROL_SUBTYPES.has(a.account_subtype))
  );

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["recurring"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["payables"] });
    queryClient.invalidateQueries({ queryKey: ["sales"] });
  };

  const openCreate = () => {
    setName("");
    setTtype("journal_entry");
    setFrequency("monthly");
    setIntervalCount("1");
    setStartDate(today());
    setEndDate("");
    setMaxOcc("");
    setDueDays("");
    setMemo("");
    setPartyId("");
    setLines([emptyLine(), emptyLine()]);
    setCreateOpen(true);
  };

  const buildPayload = (): Record<string, unknown> => {
    const used = lines.filter((l) => l.account_id || l.item_id || l.unit_price || l.debit);
    if (ttype === "journal_entry") {
      return {
        memo: memo.trim(),
        lines: used.map((l) => ({
          account_id: l.account_id,
          debit: l.debit || "0",
          credit: l.credit || "0",
          description: l.description.trim() || null,
        })),
      };
    }
    if (ttype === "vendor_bill") {
      return {
        vendor_id: partyId,
        notes: memo.trim() || null,
        lines: used.map((l) => ({
          account_id: l.account_id,
          description: l.description.trim() || null,
          quantity: l.quantity || "1",
          unit_price: l.unit_price || "0",
        })),
      };
    }
    return {
      customer_id: partyId,
      notes: memo.trim() || null,
      lines: used.map((l) => ({
        item_id: l.item_id,
        description: l.description.trim() || null,
        ...lineFields(
          { unit: l.unit, quantity: l.quantity || "1", price: l.unit_price || null },
          { quantity: "quantity", price: "unit_price" }
        ),
      })),
    };
  };

  const createMut = useMutation<RecurringTemplateOut, ApiError>({
    mutationFn: () =>
      apiRequest<RecurringTemplateOut>("/recurring/templates", {
        method: "POST",
        body: JSON.stringify({
          name: name.trim(),
          template_type: ttype,
          frequency,
          interval_count: Number(intervalCount) || 1,
          start_date: startDate,
          end_date: endDate || null,
          max_occurrences: maxOcc ? Number(maxOcc) : null,
          due_in_days: dueDays ? Number(dueDays) : null,
          payload: buildPayload(),
        }),
      }),
    onSuccess: () => {
      setCreateOpen(false);
      invalidate();
    },
  });

  const patchMut = useMutation<
    RecurringTemplateOut,
    ApiError,
    { id: string; status: "active" | "paused" | "ended" }
  >({
    mutationFn: ({ id, status }) =>
      apiRequest<RecurringTemplateOut>(`/recurring/templates/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: invalidate,
  });

  const deleteMut = useMutation<void, ApiError, string>({
    mutationFn: (id) => apiRequest<void>(`/recurring/templates/${id}`, { method: "DELETE" }),
    onSuccess: invalidate,
  });

  const runMut = useMutation<RecurringRunDueResult, ApiError>({
    mutationFn: () =>
      apiRequest<RecurringRunDueResult>("/recurring/run-due", {
        method: "POST",
        body: JSON.stringify({}),
      }),
    onSuccess: (data) => {
      setRunResult(data);
      invalidate();
    },
  });

  const setLine = (idx: number, patch: Partial<DraftLine>) =>
    setLines((prev) => prev.map((l, i) => (i === idx ? { ...l, ...patch } : l)));

  const jeTotals = lines.reduce(
    (acc, l) => ({ dr: acc.dr + Number(l.debit || 0), cr: acc.cr + Number(l.credit || 0) }),
    { dr: 0, cr: 0 }
  );
  const canSubmit =
    name.trim().length >= 3 &&
    Boolean(startDate) &&
    (ttype === "journal_entry"
      ? memo.trim().length >= 3 && jeTotals.dr > 0 && Math.abs(jeTotals.dr - jeTotals.cr) < 0.005
      : Boolean(partyId));

  const templates = templatesQuery.data ?? [];
  const mutationError = patchMut.error ?? deleteMut.error ?? runMut.error;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Repeat className="h-5 w-5" />
            Recurring Transactions
          </h1>
        </div>
        {canWrite && (
          <div className="flex gap-2">
            <Button variant="outline" disabled={runMut.isPending} onClick={() => runMut.mutate()}>
              <Zap className="h-4 w-4" />
              Generate due drafts
            </Button>
            <Button onClick={openCreate}>
              <Plus className="h-4 w-4" />
              New template
            </Button>
          </div>
        )}
      </div>

      {mutationError && <Alert variant="destructive">{mutationError.message}</Alert>}
      {runResult && (
        <Alert variant={runResult.errors.length ? "destructive" : "default"}>
          {runResult.generated.length} draft(s) created as of {runResult.as_of}.
          {runResult.errors.map((e) => (
            <div key={`${e.template_id}-${e.scheduled_date}`}>
              {e.template_name} ({e.scheduled_date}): {e.error}
            </div>
          ))}
        </Alert>
      )}

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Template</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Schedule</TableHead>
                <TableHead>Next draft</TableHead>
                <TableHead className="text-right">Created</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {templates.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                    No recurring templates yet.
                  </TableCell>
                </TableRow>
              ) : (
                templates.map((t) => (
                  <TableRow key={t.id}>
                    <TableCell>
                      <div className="font-medium">
                        {t.name}
                        <BranchBadge code={t.branch_code} />
                      </div>
                      {t.last_error && (
                        <div className="text-xs text-red-600">Last error: {t.last_error}</div>
                      )}
                    </TableCell>
                    <TableCell className="text-xs">{TYPE_LABEL[t.template_type]}</TableCell>
                    <TableCell className="text-xs capitalize">{scheduleText(t)}</TableCell>
                    <TableCell className="font-mono text-xs">{t.next_run_date ?? "—"}</TableCell>
                    <TableCell className="text-right font-mono">{t.occurrences_generated}</TableCell>
                    <TableCell>
                      <Badge
                        variant={
                          t.status === "active"
                            ? "success"
                            : t.status === "paused"
                              ? "warning"
                              : "secondary"
                        }
                        className="capitalize"
                      >
                        {t.status}
                      </Badge>
                    </TableCell>
                    <TableCell className="space-x-1 text-right">
                      {canWrite && t.status === "active" && (
                        <Button
                          size="sm"
                          variant="ghost"
                          title="Pause"
                          onClick={() => patchMut.mutate({ id: t.id, status: "paused" })}
                        >
                          <Pause className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      {canWrite && t.status === "paused" && (
                        <Button
                          size="sm"
                          variant="ghost"
                          title="Resume"
                          onClick={() => patchMut.mutate({ id: t.id, status: "active" })}
                        >
                          <Play className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      {canWrite && t.status !== "ended" && t.occurrences_generated > 0 && (
                        <Button
                          size="sm"
                          variant="ghost"
                          title="End schedule"
                          onClick={() => patchMut.mutate({ id: t.id, status: "ended" })}
                        >
                          <Square className="h-3.5 w-3.5" />
                        </Button>
                      )}
                      {canWrite && t.occurrences_generated === 0 && (
                        <Button
                          size="sm"
                          variant="ghost"
                          title="Delete"
                          onClick={() => deleteMut.mutate(t.id)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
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

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Generated drafts</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Scheduled</TableHead>
                <TableHead>Template</TableHead>
                <TableHead>Document</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Created by</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(runsQuery.data ?? []).length === 0 ? (
                <TableRow>
                  <TableCell colSpan={5} className="py-6 text-center text-muted-foreground">
                    No drafts generated yet.
                  </TableCell>
                </TableRow>
              ) : (
                runsQuery.data?.map((r) => (
                  <TableRow key={r.id}>
                    <TableCell className="font-mono text-xs">{r.scheduled_date}</TableCell>
                    <TableCell>{r.template_name}</TableCell>
                    <TableCell className="text-xs">
                      <Link className="font-mono text-primary underline" to={DOC_LINK[r.document_type]}>
                        {r.document_number}
                      </Link>{" "}
                      <span className="text-muted-foreground">{TYPE_LABEL[r.document_type]}</span>
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={r.document_status === "draft" ? "warning" : "success"}
                        className="capitalize"
                      >
                        {r.document_status === "draft"
                          ? "Awaiting approval"
                          : (r.document_status ?? "—").replace(/_/g, " ")}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-xs">{r.created_by_username}</TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle>New recurring template</DialogTitle>
            <DialogDescription>
              Each occurrence is created as a draft dated on its schedule date.
            </DialogDescription>
          </DialogHeader>
          {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="space-y-1 sm:col-span-2">
              <Label>Template name *</Label>
              <Input value={name} onChange={(e) => setName(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Type</Label>
              <Select
                value={ttype}
                onChange={(e) => {
                  setTtype(e.target.value as RecurringTemplateType);
                  setPartyId("");
                  setLines([emptyLine(), emptyLine()]);
                }}
              >
                {(Object.keys(TYPE_LABEL) as RecurringTemplateType[]).map((k) => (
                  <option key={k} value={k}>
                    {TYPE_LABEL[k]}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1">
              <Label>Frequency</Label>
              <Select
                value={frequency}
                onChange={(e) => setFrequency(e.target.value as RecurringFrequency)}
              >
                {["daily", "weekly", "monthly", "quarterly", "yearly"].map((f) => (
                  <option key={f} value={f} className="capitalize">
                    {f}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1">
              <Label>Every (interval)</Label>
              <Input
                type="number"
                min="1"
                value={intervalCount}
                onChange={(e) => setIntervalCount(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Start date *</Label>
              <Input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>End date</Label>
              <Input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>Max occurrences</Label>
              <Input
                type="number"
                min="1"
                value={maxOcc}
                onChange={(e) => setMaxOcc(e.target.value)}
              />
            </div>
            {ttype !== "journal_entry" && (
              <div className="space-y-1">
                <Label>Due in (days)</Label>
                <Input
                  type="number"
                  min="0"
                  value={dueDays}
                  onChange={(e) => setDueDays(e.target.value)}
                />
              </div>
            )}
            {ttype === "vendor_bill" && (
              <div className="space-y-1 sm:col-span-2">
                <Label>Vendor *</Label>
                <PartyQuickAddSelect partyType="vendor" value={partyId} onChange={(v) => setPartyId(v)}>
                  <option value="">Select vendor...</option>
                  {(vendorsQuery.data ?? []).map((v) => (
                    <option key={v.recipient.id} value={v.recipient.id}>
                      {v.recipient.name}
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
            )}
            {ttype === "sales_invoice" && (
              <div className="space-y-1 sm:col-span-2">
                <Label>Customer *</Label>
                <PartyQuickAddSelect partyType="customer" value={partyId} onChange={(v) => setPartyId(v)}>
                  <option value="">Select customer...</option>
                  {(customersQuery.data ?? []).map((c) => (
                    <option key={c.recipient.id} value={c.recipient.id}>
                      {c.recipient.name}
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
            )}
          </div>
          <div className="space-y-1">
            <Label>{ttype === "journal_entry" ? "Journal memo *" : "Notes"}</Label>
            <Textarea value={memo} onChange={(e) => setMemo(e.target.value)} />
          </div>

          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{ttype === "sales_invoice" ? "Item" : "Account"}</TableHead>
                <TableHead>Description</TableHead>
                {ttype === "journal_entry" ? (
                  <>
                    <TableHead className="w-28 text-right">Debit</TableHead>
                    <TableHead className="w-28 text-right">Credit</TableHead>
                  </>
                ) : (
                  <>
                    <TableHead className="w-20 text-right">Qty</TableHead>
                    <TableHead className="w-28 text-right">Unit price</TableHead>
                  </>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {lines.map((ln, idx) => (
                <TableRow key={idx}>
                  <TableCell>
                    {ttype === "sales_invoice" ? (
                      <ItemQuickAddSelect
                        value={ln.item_id}
                        onChange={(v) => setLine(idx, { item_id: v, unit: null })}
                      >
                        <option value="">Select item...</option>
                        {(itemsQuery.data?.items ?? []).map((it) => (
                          <option key={it.id} value={it.id}>
                            {it.sku} — {it.name}
                          </option>
                        ))}
                      </ItemQuickAddSelect>
                    ) : (
                      <AccountQuickAddSelect
                        value={ln.account_id}
                        onChange={(v) => setLine(idx, { account_id: v })}
                      >
                        <option value="">Select account...</option>
                        {accounts.map((a) => (
                          <option key={a.id} value={a.id}>
                            {a.code} — {a.name}
                          </option>
                        ))}
                      </AccountQuickAddSelect>
                    )}
                  </TableCell>
                  <TableCell>
                    <Input
                      value={ln.description}
                      onChange={(e) => setLine(idx, { description: e.target.value })}
                    />
                  </TableCell>
                  {ttype === "journal_entry" ? (
                    <>
                      <TableCell>
                        <Input
                          type="number"
                          step="0.01"
                          className="text-right font-mono"
                          value={ln.debit}
                          onChange={(e) => setLine(idx, { debit: e.target.value })}
                        />
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          step="0.01"
                          className="text-right font-mono"
                          value={ln.credit}
                          onChange={(e) => setLine(idx, { credit: e.target.value })}
                        />
                      </TableCell>
                    </>
                  ) : (
                    <>
                      <TableCell>
                        <Input
                          type="number"
                          step="any"
                          className="text-right font-mono"
                          value={ln.quantity}
                          onChange={(e) => setLine(idx, { quantity: e.target.value })}
                        />
                        {ttype === "sales_invoice" && (
                          <UnitPicker
                            units={
                              (itemsQuery.data?.items ?? []).find((it) => it.id === ln.item_id)
                                ?.units
                            }
                            baseUnit={
                              (itemsQuery.data?.items ?? []).find((it) => it.id === ln.item_id)
                                ?.unit_of_measure ?? ""
                            }
                            value={ln.unit}
                            quantity={ln.quantity}
                            onChange={(unit) =>
                              setLine(idx, {
                                unit,
                                unit_price: priceInUnit(ln.unit_price, ln.unit, unit),
                              })
                            }
                          />
                        )}
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          step="0.01"
                          className="text-right font-mono"
                          value={ln.unit_price}
                          onChange={(e) => setLine(idx, { unit_price: e.target.value })}
                        />
                      </TableCell>
                    </>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <div className="flex items-center justify-between">
            <Button
              size="sm"
              variant="outline"
              onClick={() => setLines((prev) => [...prev, emptyLine()])}
            >
              <Plus className="h-3.5 w-3.5" />
              Add line
            </Button>
            {ttype === "journal_entry" && (
              <span
                className={`text-sm font-mono ${
                  Math.abs(jeTotals.dr - jeTotals.cr) < 0.005 ? "" : "text-red-600"
                }`}
              >
                Dr {formatCurrency(jeTotals.dr, symbol)} / Cr {formatCurrency(jeTotals.cr, symbol)}
              </span>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button disabled={!canSubmit || createMut.isPending} onClick={() => createMut.mutate()}>
              Save template
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
