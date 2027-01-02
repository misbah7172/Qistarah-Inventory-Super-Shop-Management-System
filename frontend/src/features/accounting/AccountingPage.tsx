import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  CalendarRange,
  CheckCircle2,
  Lock,
  LockOpen,
  Plus,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { Fragment, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { AccountQuickAddSelect, refreshEntityLists } from "@/components/common/QuickAddEntity";
import { ACCOUNT_TYPES, SUBTYPES_BY_TYPE } from "@/lib/accounts";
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
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type {
  Account,
  AccountSubtype,
  AccountType,
  AccountingPeriod,
  FiscalYear,
  GlReconciliation,
  JournalEntry,
} from "@/types/api";

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

export function AccountingPage() {
  const { hasPermission, canViewAllBranches } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();

  const canRead = hasPermission("accounting:read");
  const canWriteAcc = hasPermission("accounting:write");
  const canPostJe = hasPermission("accounting:post");
  const canClosePeriod = hasPermission("accounting:close_period");

  // Chart of Accounts state
  const [typeFilter, setTypeFilter] = useState<string>("");
  const [includeInactive, setIncludeInactive] = useState(false);
  const [accModalOpen, setAccModalOpen] = useState(false);
  const [accCode, setAccCode] = useState("");
  const [accName, setAccName] = useState("");
  const [accType, setAccType] = useState<AccountType>("expense");
  const [accSubtype, setAccSubtype] = useState<AccountSubtype>("operating_expense");
  const [accDesc, setAccDesc] = useState("");
  const [accBanner, setAccBanner] = useState<{ kind: "success" | "destructive"; text: string } | null>(
    null
  );

  // Journal Entry modal state
  const [jeModalOpen, setJeModalOpen] = useState(false);
  const [jeDate, setJeDate] = useState(todayIso());
  const [jeMemo, setJeMemo] = useState("");
  const [jeRef, setJeRef] = useState("");
  const [jePostNow, setJePostNow] = useState(true);
  const [jeLines, setJeLines] = useState<
    Array<{ account_id: string; debit: string; credit: string; description: string }>
  >([
    { account_id: "", debit: "", credit: "", description: "" },
    { account_id: "", debit: "", credit: "", description: "" },
  ]);
  const [expandedJeId, setExpandedJeId] = useState<string | null>(null);
  const [revTarget, setRevTarget] = useState<JournalEntry | null>(null);
  const [revReason, setRevReason] = useState("");
  const [revDate, setRevDate] = useState(todayIso());

  // Fiscal year & period actions
  const [newFyYear, setNewFyYear] = useState(String(new Date().getFullYear() + 1));
  const [newFyStartMonth, setNewFyStartMonth] = useState("1");
  const [periodTarget, setPeriodTarget] = useState<{
    period: AccountingPeriod;
    action: "close" | "reopen";
  } | null>(null);
  const [periodReason, setPeriodReason] = useState("");

  const accountsQuery = useQuery({
    queryKey: ["accounts", { includeInactive, typeFilter }],
    queryFn: () => {
      const params = new URLSearchParams();
      if (includeInactive) params.set("include_inactive", "true");
      if (typeFilter) params.set("account_type", typeFilter);
      return apiRequest<Account[]>(`/accounting/accounts?${params.toString()}`);
    },
    enabled: canRead,
  });

  const activeAccountsQuery = useQuery({
    queryKey: ["accounts", "active"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: canRead,
  });

  const journalsQuery = useQuery({
    queryKey: ["journal-entries"],
    queryFn: () => apiRequest<JournalEntry[]>("/accounting/journal-entries?limit=150"),
    enabled: canRead,
  });

  const fiscalYearsQuery = useQuery({
    queryKey: ["fiscal-years"],
    queryFn: () => apiRequest<FiscalYear[]>("/accounting/fiscal-years"),
    enabled: canRead,
  });

  const reconcileQuery = useQuery({
    queryKey: ["gl-reconcile"],
    queryFn: () => apiRequest<GlReconciliation>("/accounting/reconcile"),
    // Company-wide check: needs branches:all (the endpoint is 403 otherwise).
    enabled: canRead && canViewAllBranches,
  });

  const createAccMut = useMutation<Account, ApiError>({
    mutationFn: () =>
      apiRequest<Account>("/accounting/accounts", {
        method: "POST",
        body: JSON.stringify({
          code: accCode.trim(),
          name: accName.trim(),
          account_type: accType,
          account_subtype: accSubtype,
          description: accDesc.trim() || null,
        }),
      }),
    onSuccess: (created) => {
      void refreshEntityLists(queryClient, "account");
      setAccModalOpen(false);
      setAccCode("");
      setAccName("");
      setAccDesc("");
      setAccBanner({
        kind: "success",
        text: `Created account ${created.code} — ${created.name}.`,
      });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const toggleAccMut = useMutation<Account, ApiError, { id: string; is_active: boolean }>({
    mutationFn: ({ id, is_active }) =>
      apiRequest<Account>(`/accounting/accounts/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_active }),
      }),
    onSuccess: () => refreshEntityLists(queryClient, "account"),
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const deleteAccMut = useMutation<void, ApiError, string>({
    mutationFn: (id) =>
      apiRequest(`/accounting/accounts/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      void refreshEntityLists(queryClient, "account");
      setAccBanner({ kind: "success", text: "Unused account deleted." });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const createJeMut = useMutation<JournalEntry, ApiError>({
    mutationFn: () => {
      const cleanedLines = jeLines
        .filter((l) => l.account_id && (Number(l.debit) > 0 || Number(l.credit) > 0))
        .map((l) => ({
          account_id: l.account_id,
          debit: Number(l.debit || 0) > 0 ? l.debit : "0",
          credit: Number(l.credit || 0) > 0 ? l.credit : "0",
          description: l.description.trim() || null,
        }));
      return apiRequest<JournalEntry>("/accounting/journal-entries", {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({
          entry_date: jeDate,
          memo: jeMemo.trim(),
          source_reference: jeRef.trim() || null,
          post_immediately: jePostNow,
          lines: cleanedLines,
        }),
      });
    },
    onSuccess: (created) => {
      queryClient.invalidateQueries({ queryKey: ["journal-entries"] });
      void refreshEntityLists(queryClient, "account");
      queryClient.invalidateQueries({ queryKey: ["gl-reconcile"] });
      setJeModalOpen(false);
      setJeMemo("");
      setJeRef("");
      setJeLines([
        { account_id: "", debit: "", credit: "", description: "" },
        { account_id: "", debit: "", credit: "", description: "" },
      ]);
      setAccBanner({
        kind: "success",
        text: `Journal Entry ${created.entry_number} (${created.status}) saved.`,
      });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const postDraftJeMut = useMutation<JournalEntry, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<JournalEntry>(`/accounting/journal-entries/${id}/post`, {
        method: "POST",
      }),
    onSuccess: (posted) => {
      queryClient.invalidateQueries({ queryKey: ["journal-entries"] });
      void refreshEntityLists(queryClient, "account");
      queryClient.invalidateQueries({ queryKey: ["gl-reconcile"] });
      setAccBanner({ kind: "success", text: `Posted journal ${posted.entry_number}.` });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const deleteDraftJeMut = useMutation<void, ApiError, string>({
    mutationFn: (id) =>
      apiRequest(`/accounting/journal-entries/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["journal-entries"] });
      setAccBanner({ kind: "success", text: "Draft journal entry deleted." });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const reverseJeMut = useMutation<JournalEntry, ApiError, string>({
    mutationFn: (id) =>
      apiRequest<JournalEntry>(`/accounting/journal-entries/${id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reversal_date: revDate, reason: revReason.trim() }),
      }),
    onSuccess: (rev) => {
      queryClient.invalidateQueries({ queryKey: ["journal-entries"] });
      void refreshEntityLists(queryClient, "account");
      queryClient.invalidateQueries({ queryKey: ["gl-reconcile"] });
      setRevTarget(null);
      setRevReason("");
      setAccBanner({
        kind: "success",
        text: `Posted compensating reversal entry ${rev.entry_number}.`,
      });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const createFyMut = useMutation<FiscalYear, ApiError>({
    mutationFn: () =>
      apiRequest<FiscalYear>("/accounting/fiscal-years", {
        method: "POST",
        body: JSON.stringify({
          year: Number(newFyYear),
          start_month: Number(newFyStartMonth),
        }),
      }),
    onSuccess: (fy) => {
      queryClient.invalidateQueries({ queryKey: ["fiscal-years"] });
      setAccBanner({ kind: "success", text: `Created fiscal year ${fy.name}.` });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  const periodActionMut = useMutation<FiscalYear, ApiError>({
    mutationFn: () => {
      if (!periodTarget) throw new Error("No period selected");
      return apiRequest<FiscalYear>(
        `/accounting/periods/${periodTarget.period.id}/${periodTarget.action}`,
        {
          method: "POST",
          body: JSON.stringify({ reason: periodReason.trim() }),
        }
      );
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["fiscal-years"] });
      setPeriodTarget(null);
      setPeriodReason("");
      setAccBanner({ kind: "success", text: "Accounting period status updated." });
    },
    onError: (err) => setAccBanner({ kind: "destructive", text: err.message }),
  });

  if (!canRead) {
    return (
      <div className="space-y-4">
        <h1 className="text-xl font-semibold tracking-tight">Accounting &amp; General Ledger</h1>
        <Alert variant="destructive">
          <ShieldAlert className="h-4 w-4" /> Accounting permission required.
        </Alert>
      </div>
    );
  }

  const rec = reconcileQuery.data;
  const jeTotalDebit = jeLines.reduce((s, l) => s + Number(l.debit || 0), 0);
  const jeTotalCredit = jeLines.reduce((s, l) => s + Number(l.credit || 0), 0);
  const jeBalanced =
    jeTotalDebit > 0 && Math.abs(jeTotalDebit - jeTotalCredit) < 0.0001;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <BookOpen className="h-5 w-5 text-primary" />
            Accounting &amp; General Ledger
          </h1>
        </div>
        <div className="flex flex-wrap gap-2">
          {canViewAllBranches && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => reconcileQuery.refetch()}
              disabled={reconcileQuery.isFetching}
            >
              <ShieldCheck className="h-4 w-4" />
              {reconcileQuery.isFetching ? "Verifying..." : "Verify GL Integrity"}
            </Button>
          )}
          {canPostJe && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setAccBanner(null);
                setJeModalOpen(true);
              }}
            >
              <Plus className="h-4 w-4" />
              New Journal Entry
            </Button>
          )}
          {canWriteAcc && (
            <Button
              size="sm"
              onClick={() => {
                setAccBanner(null);
                setAccModalOpen(true);
              }}
            >
              <Plus className="h-4 w-4" />
              New Account
            </Button>
          )}
        </div>
      </div>

      {rec && (
        <Alert
          variant={rec.is_balanced && rec.accounts_reconciled ? "success" : "destructive"}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="flex items-center gap-1.5 font-medium">
              <CheckCircle2 className="h-4 w-4" />
              {rec.is_balanced && rec.accounts_reconciled
                ? `GL Balanced: Total Debits ${formatCurrency(rec.total_posted_debits, symbol)} = Total Credits ${formatCurrency(rec.total_posted_credits, symbol)}`
                : "GL Reconciliation discrepancy detected!"}
            </span>
            <span className="font-mono">
              Inventory Subledger: {formatCurrency(rec.inventory_subledger_value, symbol)} | Inventory GL:{" "}
              {formatCurrency(rec.inventory_gl_balance, symbol)} (Variance:{" "}
              {formatCurrency(rec.inventory_gl_variance, symbol)})
            </span>
            {(rec.branch_imbalances ?? []).length > 0 && (
              <span className="w-full font-mono">
                Unbalanced branches:{" "}
                {(rec.branch_imbalances ?? [])
                  .map((b) => `${b.branch_code} ${formatCurrency(b.difference, symbol)}`)
                  .join(", ")}
              </span>
            )}
            {(rec.drawer_discrepancies ?? []).length > 0 && (
              <span className="w-full font-mono">
                Cash drawers with a wrong balance:{" "}
                {(rec.drawer_discrepancies ?? [])
                  .map((d) => `${d.account_code} ${formatCurrency(d.difference, symbol)}`)
                  .join(", ")}
              </span>
            )}
          </div>
        </Alert>
      )}

      {accBanner && <Alert variant={accBanner.kind}>{accBanner.text}</Alert>}

      <Tabs defaultValue="coa">
        <TabsList>
          <TabsTrigger value="coa">Chart of Accounts</TabsTrigger>
          <TabsTrigger value="journals">Journal Entries</TabsTrigger>
          <TabsTrigger value="periods">Fiscal Years &amp; Periods</TabsTrigger>
        </TabsList>

        <TabsContent value="coa" className="space-y-4">
          <Card>
            <CardContent className="flex flex-wrap items-center gap-3 pt-4">
              <Select
                className="w-56"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="">All Account Types</option>
                {ACCOUNT_TYPES.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label}
                  </option>
                ))}
              </Select>
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={includeInactive}
                  onChange={(e) => setIncludeInactive(e.target.checked)}
                />
                Include inactive accounts
              </label>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Code</TableHead>
                    <TableHead>Account Name</TableHead>
                    <TableHead>Type</TableHead>
                    <TableHead>Detail / Subtype</TableHead>
                    <TableHead>Normal Balance</TableHead>
                    <TableHead className="text-right">Balance</TableHead>
                    <TableHead>Status</TableHead>
                    {canWriteAcc && <TableHead className="text-right">Actions</TableHead>}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(accountsQuery.data ?? []).map((acc) => (
                    <TableRow key={acc.id}>
                      <TableCell className="font-mono font-medium">{acc.code}</TableCell>
                      <TableCell>
                        <div className="font-medium">{acc.name}</div>
                        {acc.description && (
                          <div className="text-xs text-muted-foreground">{acc.description}</div>
                        )}
                      </TableCell>
                      <TableCell className="text-xs uppercase">{acc.account_type}</TableCell>
                      <TableCell className="text-xs capitalize text-muted-foreground">
                        {acc.account_subtype.replace(/_/g, " ")}
                      </TableCell>
                      <TableCell className="text-xs capitalize">{acc.normal_balance}</TableCell>
                      <TableCell className="text-right font-mono font-medium">
                        {formatCurrency(acc.current_balance, symbol)}
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1">
                          <Badge variant={acc.is_active ? "success" : "secondary"}>
                            {acc.is_active ? "Active" : "Inactive"}
                          </Badge>
                          {acc.is_system && (
                            <Badge variant="outline" className="text-[10px]">
                              System
                            </Badge>
                          )}
                        </div>
                      </TableCell>
                      {canWriteAcc && (
                        <TableCell className="text-right">
                          {!acc.is_system && (
                            <div className="inline-flex items-center gap-1">
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() =>
                                  toggleAccMut.mutate({
                                    id: acc.id,
                                    is_active: !acc.is_active,
                                  })
                                }
                              >
                                {acc.is_active ? "Deactivate" : "Activate"}
                              </Button>
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive hover:text-destructive"
                                onClick={() => deleteAccMut.mutate(acc.id)}
                                title="Delete unused account"
                              >
                                <Trash2 className="h-3.5 w-3.5" />
                              </Button>
                            </div>
                          )}
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="journals" className="space-y-4">
          <Card>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Entry #</TableHead>
                    <TableHead>Date</TableHead>
                    <TableHead>Period</TableHead>
                    <TableHead>Source</TableHead>
                    <TableHead>Memo</TableHead>
                    <TableHead className="text-right">Debits = Credits</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(journalsQuery.data ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell
                        colSpan={8}
                        className="py-8 text-center text-sm text-muted-foreground"
                      >
                        No journal entries recorded yet.
                      </TableCell>
                    </TableRow>
                  ) : (
                    journalsQuery.data?.map((je) => {
                      const isOpen = expandedJeId === je.id;
                      return (
                        <Fragment key={je.id}>
                          <TableRow>
                            <TableCell className="font-mono text-xs font-medium">
                              <button
                                type="button"
                                className="text-primary hover:underline"
                                onClick={() =>
                                  setExpandedJeId(isOpen ? null : je.id)
                                }
                              >
                                {je.entry_number}
                              </button>
                            </TableCell>
                            <TableCell className="font-mono text-xs">{je.entry_date}</TableCell>
                            <TableCell className="text-xs text-muted-foreground">
                              {je.period_name}
                            </TableCell>
                            <TableCell className="text-xs capitalize">
                              {je.source_type.replace(/_/g, " ")}
                              {je.is_opening && (
                                <Badge variant="outline" className="ml-1 text-[10px]">
                                  Opening
                                </Badge>
                              )}
                            </TableCell>
                            <TableCell className="max-w-xs text-xs">{je.memo}</TableCell>
                            <TableCell className="text-right font-mono text-xs">
                              {formatCurrency(je.total_debit, symbol)}
                            </TableCell>
                            <TableCell>
                              <Badge
                                variant={
                                  je.status === "posted"
                                    ? "success"
                                    : je.status === "reversed"
                                      ? "secondary"
                                      : "warning"
                                }
                                className="capitalize"
                              >
                                {je.status}
                              </Badge>
                            </TableCell>
                            <TableCell className="text-right">
                              <div className="inline-flex items-center gap-1">
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  onClick={() =>
                                    setExpandedJeId(isOpen ? null : je.id)
                                  }
                                >
                                  {isOpen ? "Hide" : "Lines"}
                                </Button>
                                {canPostJe && je.status === "draft" && (
                                  <>
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      onClick={() => postDraftJeMut.mutate(je.id)}
                                    >
                                      Post
                                    </Button>
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      className="text-destructive"
                                      onClick={() => deleteDraftJeMut.mutate(je.id)}
                                    >
                                      <Trash2 className="h-3.5 w-3.5" />
                                    </Button>
                                  </>
                                )}
                                {canPostJe && je.status === "posted" && (
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    onClick={() => {
                                      setRevReason("");
                                      setRevDate(todayIso());
                                      setRevTarget(je);
                                    }}
                                  >
                                    <RotateCcw className="h-3.5 w-3.5" />
                                    Reverse
                                  </Button>
                                )}
                              </div>
                            </TableCell>
                          </TableRow>
                          {isOpen && (
                            <TableRow data-detail="" className="bg-muted/30">
                              <TableCell colSpan={8} className="p-3">
                                <Table>
                                  <TableHeader>
                                    <TableRow>
                                      <TableHead>#</TableHead>
                                      <TableHead>Account</TableHead>
                                      <TableHead>Description</TableHead>
                                      <TableHead className="text-right">Debit</TableHead>
                                      <TableHead className="text-right">Credit</TableHead>
                                    </TableRow>
                                  </TableHeader>
                                  <TableBody>
                                    {je.lines.map((ln) => (
                                      <TableRow key={ln.id}>
                                        <TableCell className="font-mono text-xs">
                                          {ln.line_no}
                                        </TableCell>
                                        <TableCell className="text-xs font-medium">
                                          <span className="font-mono">{ln.account_code}</span> —{" "}
                                          {ln.account_name}
                                        </TableCell>
                                        <TableCell className="text-xs text-muted-foreground">
                                          {ln.description ?? "—"}
                                        </TableCell>
                                        <TableCell className="text-right font-mono text-xs">
                                          {Number(ln.debit) > 0
                                            ? formatCurrency(ln.debit, symbol)
                                            : ""}
                                        </TableCell>
                                        <TableCell className="text-right font-mono text-xs">
                                          {Number(ln.credit) > 0
                                            ? formatCurrency(ln.credit, symbol)
                                            : ""}
                                        </TableCell>
                                      </TableRow>
                                    ))}
                                    {(je.hidden_lines_count ?? 0) > 0 && (
                                      <TableRow>
                                        <TableCell
                                          colSpan={5}
                                          className="text-xs italic text-muted-foreground"
                                        >
                                          {je.hidden_lines_count} line(s) of other branches
                                          hidden (debits = credits ={" "}
                                          {formatCurrency(je.hidden_total ?? "0", symbol)})
                                        </TableCell>
                                      </TableRow>
                                    )}
                                  </TableBody>
                                </Table>
                              </TableCell>
                            </TableRow>
                          )}
                        </Fragment>
                      );
                    })
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="periods" className="space-y-4">
          {canClosePeriod && (
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="flex items-center gap-2 text-base">
                  <CalendarRange className="h-4 w-4" />
                  Create Fiscal Year (12 Monthly Periods)
                </CardTitle>
              </CardHeader>
              <CardContent className="flex flex-wrap items-end gap-3">
                <div className="space-y-1">
                  <Label className="text-xs">Start Year</Label>
                  <Input
                    type="number"
                    className="w-32"
                    value={newFyYear}
                    onChange={(e) => setNewFyYear(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">Start Month</Label>
                  <Select
                    className="w-48"
                    value={newFyStartMonth}
                    onChange={(e) => setNewFyStartMonth(e.target.value)}
                  >
                    <option value="1">January</option>
                    <option value="4">April</option>
                    <option value="7">July</option>
                    <option value="10">October</option>
                  </Select>
                </div>
                <Button
                  disabled={createFyMut.isPending}
                  onClick={() => createFyMut.mutate()}
                >
                  Create Fiscal Year
                </Button>
              </CardContent>
            </Card>
          )}

          {(fiscalYearsQuery.data ?? []).map((fy) => (
            <Card key={fy.id}>
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between">
                  <div>
                    <CardTitle className="text-base">{fy.name}</CardTitle>
                    <CardDescription className="font-mono text-xs">
                      {fy.start_date} to {fy.end_date}
                    </CardDescription>
                  </div>
                  <Badge variant={fy.status === "open" ? "success" : "secondary"}>
                    {fy.status}
                  </Badge>
                </div>
              </CardHeader>
              <CardContent className="p-0">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Period</TableHead>
                      <TableHead>Start Date</TableHead>
                      <TableHead>End Date</TableHead>
                      <TableHead>Status</TableHead>
                      {canClosePeriod && <TableHead className="text-right">Action</TableHead>}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {fy.periods.map((p) => (
                      <TableRow key={p.id}>
                        <TableCell className="font-medium">{p.name}</TableCell>
                        <TableCell className="font-mono text-xs">{p.start_date}</TableCell>
                        <TableCell className="font-mono text-xs">{p.end_date}</TableCell>
                        <TableCell>
                          <Badge variant={p.status === "open" ? "success" : "secondary"}>
                            {p.status}
                          </Badge>
                        </TableCell>
                        {canClosePeriod && (
                          <TableCell className="text-right">
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => {
                                setPeriodReason("");
                                setPeriodTarget({
                                  period: p,
                                  action: p.status === "open" ? "close" : "reopen",
                                });
                              }}
                            >
                              {p.status === "open" ? (
                                <>
                                  <Lock className="h-3.5 w-3.5" />
                                  Close Period
                                </>
                              ) : (
                                <>
                                  <LockOpen className="h-3.5 w-3.5" />
                                  Reopen
                                </>
                              )}
                            </Button>
                          </TableCell>
                        )}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
          ))}
        </TabsContent>
      </Tabs>

      {/* New Account Dialog */}
      <Dialog open={accModalOpen} onOpenChange={setAccModalOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Add Chart of Accounts Entry</DialogTitle>
            <DialogDescription>
              Create a new GL account (e.g., Bank, Expense, Asset, or Equity account).
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label>Account Code *</Label>
                <Input
                  className="font-mono"
                  placeholder="e.g. 6050"
                  value={accCode}
                  onChange={(e) => setAccCode(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Account Type *</Label>
                <Select
                  value={accType}
                  onChange={(e) => {
                    const nextType = e.target.value as AccountType;
                    setAccType(nextType);
                    setAccSubtype(SUBTYPES_BY_TYPE[nextType][0].value);
                  }}
                >
                  {ACCOUNT_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>
                      {t.label}
                    </option>
                  ))}
                </Select>
              </div>
            </div>
            <div className="space-y-1">
              <Label>Account Name *</Label>
              <Input
                placeholder="e.g. Cloud Server Hosting"
                value={accName}
                onChange={(e) => setAccName(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Detail Type *</Label>
              <Select
                value={accSubtype}
                onChange={(e) => setAccSubtype(e.target.value as AccountSubtype)}
              >
                {SUBTYPES_BY_TYPE[accType].map((s) => (
                  <option key={s.value} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </Select>
            </div>
            <div className="space-y-1">
              <Label>Description (optional)</Label>
              <Textarea value={accDesc} onChange={(e) => setAccDesc(e.target.value)} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAccModalOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!accCode.trim() || !accName.trim() || createAccMut.isPending}
              onClick={() => createAccMut.mutate()}
            >
              {createAccMut.isPending ? "Creating..." : "Create Account"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* New Journal Entry Dialog */}
      <Dialog open={jeModalOpen} onOpenChange={setJeModalOpen}>
        <DialogContent className="max-h-[90vh] max-w-3xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>New Double-Entry Journal</DialogTitle>
            <DialogDescription>
              Debits must equal Credits before posting. Posted entries are immutable and can only be reversed.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="space-y-1">
                <Label>Entry Date *</Label>
                <Input
                  type="date"
                  value={jeDate}
                  onChange={(e) => setJeDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Reference (optional)</Label>
                <Input
                  placeholder="e.g. ADJ-MEMO-1"
                  value={jeRef}
                  onChange={(e) => setJeRef(e.target.value)}
                />
              </div>
              <div className="flex items-end pb-2">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <input
                    type="checkbox"
                    checked={jePostNow}
                    onChange={(e) => setJePostNow(e.target.checked)}
                  />
                  Post immediately to GL
                </label>
              </div>
            </div>
            <div className="space-y-1">
              <Label>Memo *</Label>
              <Input
                placeholder="Explain purpose of this journal entry..."
                value={jeMemo}
                onChange={(e) => setJeMemo(e.target.value)}
              />
            </div>

            <div className="space-y-2 rounded-md border p-3">
              {jeLines.map((line, idx) => (
                <div key={idx} className="grid grid-cols-12 items-center gap-2">
                  <AccountQuickAddSelect
                    className="col-span-5 text-xs"
                    value={line.account_id}
                    onChange={(v) =>
                      setJeLines((prev) =>
                        prev.map((l, i) =>
                          i === idx ? { ...l, account_id: v } : l
                        )
                      )
                    }
                  >
                    <option value="">Select GL account...</option>
                    {(activeAccountsQuery.data ?? []).map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.code} — {a.name}
                      </option>
                    ))}
                  </AccountQuickAddSelect>
                  <Input
                    className="col-span-2 text-right font-mono text-xs"
                    type="number"
                    min="0"
                    step="any"
                    placeholder="Debit"
                    value={line.debit}
                    onChange={(e) =>
                      setJeLines((prev) =>
                        prev.map((l, i) =>
                          i === idx
                            ? {
                                ...l,
                                debit: e.target.value,
                                credit: Number(e.target.value) > 0 ? "" : l.credit,
                              }
                            : l
                        )
                      )
                    }
                  />
                  <Input
                    className="col-span-2 text-right font-mono text-xs"
                    type="number"
                    min="0"
                    step="any"
                    placeholder="Credit"
                    value={line.credit}
                    onChange={(e) =>
                      setJeLines((prev) =>
                        prev.map((l, i) =>
                          i === idx
                            ? {
                                ...l,
                                credit: e.target.value,
                                debit: Number(e.target.value) > 0 ? "" : l.debit,
                              }
                            : l
                        )
                      )
                    }
                  />
                  <Input
                    className="col-span-2 text-xs"
                    placeholder="Line note"
                    value={line.description}
                    onChange={(e) =>
                      setJeLines((prev) =>
                        prev.map((l, i) =>
                          i === idx ? { ...l, description: e.target.value } : l
                        )
                      )
                    }
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="col-span-1"
                    disabled={jeLines.length <= 2}
                    onClick={() =>
                      setJeLines((prev) => prev.filter((_, i) => i !== idx))
                    }
                  >
                    <Trash2 className="h-4 w-4 text-destructive" />
                  </Button>
                </div>
              ))}
              <div className="flex flex-wrap items-center justify-between pt-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    setJeLines((prev) => [
                      ...prev,
                      { account_id: "", debit: "", credit: "", description: "" },
                    ])
                  }
                >
                  <Plus className="h-3.5 w-3.5" />
                  Add Line
                </Button>
                <div className="font-mono text-xs">
                  Debits: {formatCurrency(String(jeTotalDebit), symbol)} | Credits:{" "}
                  {formatCurrency(String(jeTotalCredit), symbol)}{" "}
                  <Badge variant={jeBalanced ? "success" : "destructive"} className="ml-1">
                    {jeBalanced ? "Balanced" : "Out of Balance"}
                  </Badge>
                </div>
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setJeModalOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                jeMemo.trim().length < 3 ||
                (jePostNow && !jeBalanced) ||
                createJeMut.isPending
              }
              onClick={() => createJeMut.mutate()}
            >
              {createJeMut.isPending
                ? "Saving..."
                : jePostNow
                  ? "Post Journal Entry"
                  : "Save Draft"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Reverse JE Dialog */}
      <Dialog open={Boolean(revTarget)} onOpenChange={(o) => !o && setRevTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse Journal — {revTarget?.entry_number}</DialogTitle>
            <DialogDescription>
              Posts an equal and opposite journal entry while preserving the original audit record.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <Label>Reversal Date</Label>
              <Input
                type="date"
                value={revDate}
                onChange={(e) => setRevDate(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>Reason *</Label>
              <Textarea
                placeholder="Explain why this entry is being reversed..."
                value={revReason}
                onChange={(e) => setRevReason(e.target.value)}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRevTarget(null)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              disabled={!revTarget || revReason.trim().length < 3 || reverseJeMut.isPending}
              onClick={() => revTarget && reverseJeMut.mutate(revTarget.id)}
            >
              Confirm Reversal
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Period Close/Reopen Dialog */}
      <Dialog open={Boolean(periodTarget)} onOpenChange={(o) => !o && setPeriodTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {periodTarget?.action === "close" ? "Close" : "Reopen"} Period —{" "}
              {periodTarget?.period.name}
            </DialogTitle>
            <DialogDescription>
              {periodTarget?.action === "close"
                ? "Closing prevents any user from posting entries into this date range."
                : "Reopening allows authorized adjustments to be posted into this period."}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1">
            <Label>Reason *</Label>
            <Textarea
              placeholder="Audit reason..."
              value={periodReason}
              onChange={(e) => setPeriodReason(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPeriodTarget(null)}>
              Cancel
            </Button>
            <Button
              disabled={periodReason.trim().length < 3 || periodActionMut.isPending}
              onClick={() => periodActionMut.mutate()}
            >
              Confirm
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
