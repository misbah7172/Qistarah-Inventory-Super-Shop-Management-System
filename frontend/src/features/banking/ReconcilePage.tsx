import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, ClipboardCheck, Undo2 } from "lucide-react";
import { useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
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
import type { BankAccountSummary, ReconciliationOut } from "@/types/api";

export function ReconcilePage() {
  const { hasPermission, canViewAllBranches } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  // Bank reconciliation is company-wide (v1): it needs branches:all.
  const companyWide = canViewAllBranches;
  const canReconcile = hasPermission("banking:reconcile") && companyWide;

  const [accountId, setAccountId] = useState("");
  const [statementDate, setStatementDate] = useState(() =>
    new Date().toISOString().slice(0, 10)
  );
  const [endingBalance, setEndingBalance] = useState("");
  const [activeRecId, setActiveRecId] = useState<string | null>(null);
  const [voidTarget, setVoidTarget] = useState<ReconciliationOut | null>(null);
  const [voidReason, setVoidReason] = useState("");

  const accountsQuery = useQuery({
    queryKey: ["banking", "accounts"],
    queryFn: () => apiRequest<BankAccountSummary[]>("/banking/accounts"),
    enabled: companyWide,
  });
  // A cash drawer is counted when it closes; it has no bank statement.
  const accounts = (accountsQuery.data ?? []).filter((a) => !a.counter_id);
  const selected = accounts.find((a) => a.id === accountId);
  const recId = activeRecId ?? selected?.in_progress_reconciliation_id ?? null;

  const recQuery = useQuery({
    queryKey: ["banking", "reconciliation", recId],
    queryFn: () => apiRequest<ReconciliationOut>(`/banking/reconciliations/${recId}`),
    enabled: companyWide && Boolean(recId),
  });
  const rec = recQuery.data;
  const editing = rec?.status === "in_progress";

  const historyQuery = useQuery({
    queryKey: ["banking", "reconciliations", accountId],
    queryFn: () =>
      apiRequest<ReconciliationOut[]>(
        `/banking/reconciliations?bank_account_id=${encodeURIComponent(accountId)}`
      ),
    enabled: companyWide && Boolean(accountId),
  });

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["banking"] });

  const startMut = useMutation<ReconciliationOut, ApiError>({
    mutationFn: () =>
      apiRequest<ReconciliationOut>("/banking/reconciliations", {
        method: "POST",
        body: JSON.stringify({
          bank_account_id: accountId,
          statement_date: statementDate,
          statement_ending_balance: endingBalance,
        }),
      }),
    onSuccess: (data) => {
      setActiveRecId(data.id);
      invalidate();
    },
  });

  const toggleMut = useMutation<ReconciliationOut, ApiError, { ids: string[]; cleared: boolean }>(
    {
      mutationFn: ({ ids, cleared }) =>
        apiRequest<ReconciliationOut>(`/banking/reconciliations/${recId}/lines`, {
          method: "PUT",
          body: JSON.stringify({ journal_line_ids: ids, cleared }),
        }),
      onSuccess: (data) => {
        queryClient.setQueryData(["banking", "reconciliation", recId], data);
      },
    }
  );

  const completeMut = useMutation<ReconciliationOut, ApiError>({
    mutationFn: () =>
      apiRequest<ReconciliationOut>(`/banking/reconciliations/${recId}/complete`, {
        method: "POST",
      }),
    onSuccess: () => {
      setActiveRecId(null);
      invalidate();
    },
  });

  const voidMut = useMutation<ReconciliationOut, ApiError>({
    mutationFn: () =>
      apiRequest<ReconciliationOut>(`/banking/reconciliations/${voidTarget?.id}/void`, {
        method: "POST",
        body: JSON.stringify({ reason: voidReason.trim() }),
      }),
    onSuccess: () => {
      setVoidTarget(null);
      setVoidReason("");
      setActiveRecId(null);
      invalidate();
    },
  });

  const lines = rec?.lines ?? [];
  const unclearedIds = lines.filter((l) => !l.cleared).map((l) => l.journal_line_id);
  const latestCompleted = (historyQuery.data ?? []).find((r) => r.status === "completed");
  const balanced = rec !== undefined && Number(rec.difference) === 0;

  if (!companyWide) {
    return (
      <div className="space-y-6">
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <ClipboardCheck className="h-5 w-5" />
          Reconcile
        </h1>
        <Card>
          <CardContent className="pt-6 text-sm text-muted-foreground">
            Bank reconciliation is company-wide: a bank statement covers every branch&apos;s
            postings on the account. It needs access to all branches; ask a head-office user
            with that access to reconcile.
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <ClipboardCheck className="h-5 w-5" />
          Reconcile
        </h1>
      </div>

      <Card>
        <CardContent className="grid gap-3 pt-6 sm:grid-cols-4">
          <div className="space-y-1 sm:col-span-2">
            <Label>Account</Label>
            <Select
              value={accountId}
              onChange={(e) => {
                setAccountId(e.target.value);
                setActiveRecId(null);
              }}
            >
              <option value="">Select bank / cash account...</option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.code} — {a.name}
                  {a.in_progress_reconciliation_id ? " (in progress)" : ""}
                </option>
              ))}
            </Select>
          </div>
          {selected && !recId && (
            <>
              <div className="space-y-1">
                <Label>Statement ending date</Label>
                <Input
                  type="date"
                  value={statementDate}
                  onChange={(e) => setStatementDate(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <Label>Statement ending balance ({symbol})</Label>
                <Input
                  type="number"
                  step="0.01"
                  className="text-right font-mono"
                  value={endingBalance}
                  onChange={(e) => setEndingBalance(e.target.value)}
                />
              </div>
              <div className="flex items-end gap-3 sm:col-span-4">
                <span className="text-sm text-muted-foreground">
                  Beginning balance:{" "}
                  {formatCurrency(selected.last_reconciled_balance ?? "0", symbol)}
                  {selected.last_reconciled_date
                    ? ` (last reconciled ${selected.last_reconciled_date})`
                    : " (first reconciliation)"}
                </span>
                {canReconcile && (
                  <Button
                    className="ml-auto"
                    disabled={!endingBalance || !statementDate || startMut.isPending}
                    onClick={() => startMut.mutate()}
                  >
                    Start reconciling
                  </Button>
                )}
              </div>
            </>
          )}
        </CardContent>
      </Card>
      {startMut.isError && <Alert variant="destructive">{startMut.error.message}</Alert>}

      {rec && (
        <Card>
          <CardHeader>
            <CardTitle className="flex flex-wrap items-center gap-2 text-base">
              {rec.bank_account_code} — {rec.bank_account_name} • statement{" "}
              {rec.statement_date}
              <Badge variant={editing ? "warning" : "success"} className="capitalize">
                {rec.status.replace("_", " ")}
              </Badge>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-3 text-sm sm:grid-cols-3 lg:grid-cols-6">
              {[
                ["Statement ending", rec.statement_ending_balance],
                ["Beginning", rec.beginning_balance],
                ["Cleared deposits", rec.cleared_deposits],
                ["Cleared payments", rec.cleared_payments],
                ["Cleared balance", rec.cleared_balance],
                ["Difference", rec.difference],
              ].map(([label, value]) => (
                <div key={label} className="rounded-md border p-3">
                  <div className="text-xs text-muted-foreground">{label}</div>
                  <div
                    className={`font-mono font-semibold ${
                      label === "Difference" && Number(value) !== 0 ? "text-red-600" : ""
                    }`}
                  >
                    {formatCurrency(value, symbol)}
                  </div>
                </div>
              ))}
            </div>

            {(toggleMut.isError || completeMut.isError) && (
              <Alert variant="destructive">
                {(toggleMut.error ?? completeMut.error)?.message}
              </Alert>
            )}

            {editing && canReconcile && (
              <div className="flex flex-wrap gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={unclearedIds.length === 0 || toggleMut.isPending}
                  onClick={() => toggleMut.mutate({ ids: unclearedIds, cleared: true })}
                >
                  Select all
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={toggleMut.isPending}
                  onClick={() => {
                    const ids = lines.filter((l) => l.cleared).map((l) => l.journal_line_id);
                    if (ids.length) toggleMut.mutate({ ids, cleared: false });
                  }}
                >
                  Clear all
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setVoidReason("");
                    setVoidTarget(rec);
                  }}
                >
                  Cancel reconciliation
                </Button>
                <Button
                  size="sm"
                  className="ml-auto"
                  disabled={!balanced || completeMut.isPending}
                  onClick={() => completeMut.mutate()}
                >
                  <CheckCircle2 className="h-4 w-4" />
                  Finish now
                </Button>
              </div>
            )}

            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-10" />
                  <TableHead>Date</TableHead>
                  <TableHead>Entry / Source</TableHead>
                  <TableHead>Payee / Memo</TableHead>
                  <TableHead className="text-right">Payment</TableHead>
                  <TableHead className="text-right">Deposit</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {lines.length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={6} className="py-6 text-center text-muted-foreground">
                      No transactions up to the statement date.
                    </TableCell>
                  </TableRow>
                ) : (
                  lines.map((ln) => (
                    <TableRow key={ln.journal_line_id}>
                      <TableCell>
                        <input
                          type="checkbox"
                          className="h-4 w-4"
                          checked={ln.cleared}
                          disabled={!editing || !canReconcile || toggleMut.isPending}
                          onChange={(e) =>
                            toggleMut.mutate({
                              ids: [ln.journal_line_id],
                              cleared: e.target.checked,
                            })
                          }
                        />
                      </TableCell>
                      <TableCell className="font-mono text-xs">{ln.entry_date}</TableCell>
                      <TableCell className="text-xs">
                        <div className="font-mono font-semibold">
                          {ln.entry_number}
                          {ln.branch_code && (
                            <Badge
                              variant="outline"
                              className="ml-1 font-mono text-[10px]"
                              title="Branch of the journal line"
                            >
                              {ln.branch_code}
                            </Badge>
                          )}
                        </div>
                        <div className="capitalize text-muted-foreground">
                          {ln.source_type.replace(/_/g, " ")}
                          {ln.source_reference ? ` • ${ln.source_reference}` : ""}
                        </div>
                      </TableCell>
                      <TableCell className="text-xs">
                        {ln.payee && <div className="font-medium">{ln.payee}</div>}
                        <div className="text-muted-foreground">{ln.description}</div>
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {Number(ln.payment) > 0 ? formatCurrency(ln.payment, symbol) : ""}
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {Number(ln.deposit) > 0 ? formatCurrency(ln.deposit, symbol) : ""}
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}

      {accountId && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Reconciliation history</CardTitle>
          </CardHeader>
          <CardContent className="p-0">
            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead>Statement date</TableHead>
                  <TableHead className="text-right">Beginning</TableHead>
                  <TableHead className="text-right">Ending</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Completed</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(historyQuery.data ?? []).length === 0 ? (
                  <TableRow>
                    <TableCell colSpan={6} className="py-6 text-center text-muted-foreground">
                      No reconciliations yet.
                    </TableCell>
                  </TableRow>
                ) : (
                  historyQuery.data?.map((r) => (
                    <TableRow key={r.id}>
                      <TableCell className="font-mono text-xs">
                        {r.statement_date}
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(r.beginning_balance, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(r.statement_ending_balance, symbol)}
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={
                            r.status === "completed"
                              ? "success"
                              : r.status === "voided"
                                ? "secondary"
                                : "warning"
                          }
                          className="capitalize"
                        >
                          {r.status.replace("_", " ")}
                        </Badge>
                      </TableCell>
                      <TableCell data-sort={r.completed_at ?? ""} className="text-xs">
                        {r.completed_at
                          ? `${r.completed_by_username ?? ""} ${r.completed_at.slice(0, 10)}`
                          : r.void_reason ?? "—"}
                      </TableCell>
                      <TableCell className="space-x-1 text-right">
                        <Button size="sm" variant="ghost" onClick={() => setActiveRecId(r.id)}>
                          View
                        </Button>
                        {canReconcile && latestCompleted?.id === r.id && (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setVoidReason("");
                              setVoidTarget(r);
                            }}
                          >
                            <Undo2 className="h-3.5 w-3.5" />
                            Undo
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
      )}

      <Dialog open={Boolean(voidTarget)} onOpenChange={(o) => !o && setVoidTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {voidTarget?.status === "completed" ? "Undo reconciliation" : "Cancel reconciliation"}
            </DialogTitle>
            <DialogDescription>
              All transactions cleared by this reconciliation become uncleared again. Journals
              are not changed.
            </DialogDescription>
          </DialogHeader>
          {voidMut.isError && <Alert variant="destructive">{voidMut.error.message}</Alert>}
          <Textarea
            placeholder="Reason..."
            value={voidReason}
            onChange={(e) => setVoidReason(e.target.value)}
          />
          <DialogFooter>
            <Button variant="outline" onClick={() => setVoidTarget(null)}>
              Keep
            </Button>
            <Button
              variant="destructive"
              disabled={voidReason.trim().length < 3 || voidMut.isPending}
              onClick={() => voidMut.mutate()}
            >
              Confirm
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
