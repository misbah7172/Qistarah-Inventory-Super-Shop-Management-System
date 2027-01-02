import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Landmark, Plus, RotateCcw } from "lucide-react";
import { useState } from "react";

import { BranchBadge } from "@/components/common/BranchBadge";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import { AccountQuickAddSelect } from "@/components/common/QuickAddEntity";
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
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type {
  Account,
  BankAccountSummary,
  BankRegister,
  BankTransactionOut,
  BankTransactionType,
} from "@/types/api";

// Mirrors backend CONTROL_ACCOUNT_SUBTYPES (+ cash_bank: use a transfer instead).
const NON_OFFSET_SUBTYPES = new Set([
  "cash_bank",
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

const TYPE_LABEL: Record<BankTransactionType, string> = {
  deposit: "Deposit (receive money)",
  withdrawal: "Withdrawal (spend money)",
  transfer: "Transfer between accounts",
};

const today = () => new Date().toISOString().slice(0, 10);

export function BankingPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canWrite = hasPermission("banking:write");

  const [pickedId, setPickedId] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");

  const [createOpen, setCreateOpen] = useState(false);
  const [txnType, setTxnType] = useState<BankTransactionType>("deposit");
  const [bankId, setBankId] = useState("");
  const [toBankId, setToBankId] = useState("");
  const [offsetId, setOffsetId] = useState("");
  const [amount, setAmount] = useState("");
  const [txnDate, setTxnDate] = useState(today);
  const [payee, setPayee] = useState("");
  const [reference, setReference] = useState("");
  const [memo, setMemo] = useState("");

  const [reverseTarget, setReverseTarget] = useState<BankTransactionOut | null>(null);
  const [reverseReason, setReverseReason] = useState("");

  const bankAccountsQuery = useQuery({
    queryKey: ["banking", "accounts"],
    queryFn: () => apiRequest<BankAccountSummary[]>("/banking/accounts"),
  });
  const bankAccounts = bankAccountsQuery.data ?? [];

  const selectedId = pickedId || bankAccounts[0]?.id || "";

  const registerQuery = useQuery({
    queryKey: ["banking", "register", selectedId, dateFrom, dateTo],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (dateFrom) qs.set("date_from", dateFrom);
      if (dateTo) qs.set("date_to", dateTo);
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      return apiRequest<BankRegister>(`/banking/accounts/${selectedId}/register${suffix}`);
    },
    enabled: Boolean(selectedId),
  });

  const txnsQuery = useQuery({
    queryKey: ["banking", "transactions"],
    queryFn: () => apiRequest<BankTransactionOut[]>("/banking/transactions"),
  });

  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
    enabled: createOpen,
  });
  const offsetAccounts = (accountsQuery.data ?? []).filter(
    (a) => a.is_active && !NON_OFFSET_SUBTYPES.has(a.account_subtype)
  );
  const activeBanks = bankAccounts.filter((b) => b.is_active);

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ["banking"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
  };

  const openCreate = (type: BankTransactionType) => {
    setTxnType(type);
    setBankId(selectedId || activeBanks[0]?.id || "");
    setToBankId("");
    setOffsetId("");
    setAmount("");
    setTxnDate(today());
    setPayee("");
    setReference("");
    setMemo("");
    setCreateOpen(true);
  };

  const createMut = useMutation<BankTransactionOut, ApiError>({
    mutationFn: () =>
      apiRequest<BankTransactionOut>("/banking/transactions", {
        method: "POST",
        headers: { "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({
          transaction_type: txnType,
          bank_account_id: bankId,
          to_bank_account_id: txnType === "transfer" ? toBankId || null : null,
          offset_account_id: txnType === "transfer" ? null : offsetId || null,
          amount,
          transaction_date: txnDate || null,
          payee_name: payee.trim() || null,
          reference_number: reference.trim() || null,
          memo: memo.trim() || null,
        }),
      }),
    onSuccess: () => {
      setCreateOpen(false);
      invalidate();
    },
  });

  const reverseMut = useMutation<BankTransactionOut, ApiError>({
    mutationFn: () =>
      apiRequest<BankTransactionOut>(`/banking/transactions/${reverseTarget?.id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reason: reverseReason.trim() }),
      }),
    onSuccess: () => {
      setReverseTarget(null);
      setReverseReason("");
      invalidate();
    },
  });

  const register = registerQuery.data;
  const canSubmit =
    Boolean(bankId) &&
    Number(amount) > 0 &&
    (txnType === "transfer" ? Boolean(toBankId) && toBankId !== bankId : Boolean(offsetId));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Landmark className="h-5 w-5" />
            Bank Transactions
          </h1>
        </div>
        {canWrite && (
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => openCreate("deposit")}>
              <Plus className="h-4 w-4" />
              Deposit
            </Button>
            <Button variant="outline" onClick={() => openCreate("withdrawal")}>
              <Plus className="h-4 w-4" />
              Withdrawal
            </Button>
            <Button variant="outline" onClick={() => openCreate("transfer")}>
              <Plus className="h-4 w-4" />
              Transfer
            </Button>
          </div>
        )}
      </div>

      {bankAccountsQuery.isError && (
        <Alert variant="destructive">{(bankAccountsQuery.error as Error).message}</Alert>
      )}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {bankAccounts.map((b) => (
          <button
            key={b.id}
            type="button"
            onClick={() => setPickedId(b.id)}
            className={`rounded-lg border p-4 text-left transition hover:border-primary ${
              b.id === selectedId ? "border-primary bg-primary/5" : "bg-card"
            }`}
          >
            <div className="flex items-center justify-between">
              <span className="font-medium">
                {b.code} — {b.name}
              </span>
              {b.counter_id && <Badge variant="outline">Cash drawer</Badge>}
              {!b.is_active && <Badge variant="secondary">Inactive</Badge>}
            </div>
            <div className="mt-2 font-mono text-lg font-semibold">
              {formatCurrency(b.gl_balance, symbol)}
            </div>
            {b.balance_scope === "branch_activity" && (
              <div
                className="text-xs text-muted-foreground"
                title="Net of this branch's postings on the shared account; the company bank balance is shown under All branches"
              >
                Branch net activity (not the bank balance)
              </div>
            )}
            <div className="mt-1 text-xs text-muted-foreground">
              {b.counter_id
                ? "Counted when the drawer is closed"
                : b.balance_scope === "branch_activity"
                ? "Reconciliation: company-wide (All branches)"
                : b.last_reconciled_date
                ? `Reconciled to ${b.last_reconciled_date} (${formatCurrency(
                    b.last_reconciled_balance,
                    symbol
                  )})`
                : "Never reconciled"}{" "}
              • {b.uncleared_count} uncleared
            </div>
          </button>
        ))}
      </div>

      <Tabs defaultValue="register">
        <TabsList>
          <TabsTrigger value="register">Register</TabsTrigger>
          <TabsTrigger value="transactions">Bank Transactions</TabsTrigger>
        </TabsList>

        <TabsContent value="register" className="space-y-3">
          <div className="flex flex-wrap items-end gap-3">
            <div className="space-y-1">
              <Label>From</Label>
              <Input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>To</Label>
              <Input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
            </div>
            {register && (
              <div className="ml-auto text-sm text-muted-foreground">
                Opening {formatCurrency(register.opening_balance, symbol)} • Closing{" "}
                <span className="font-mono font-semibold text-foreground">
                  {formatCurrency(register.closing_balance, symbol)}
                </span>
              </div>
            )}
          </div>
          <Card>
            <CardContent className="p-0">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Date</TableHead>
                    <TableHead>Entry / Source</TableHead>
                    <TableHead>Payee / Memo</TableHead>
                    <TableHead className="text-right">Payment</TableHead>
                    <TableHead className="text-right">Deposit</TableHead>
                    <TableHead className="text-right">Balance</TableHead>
                    <TableHead>Status</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(register?.lines ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                        {selectedId ? "No transactions in this range." : "Select a bank account."}
                      </TableCell>
                    </TableRow>
                  ) : (
                    register?.lines.map((ln) => (
                      <TableRow key={ln.journal_line_id}>
                        <TableCell className="font-mono text-xs">{ln.entry_date}</TableCell>
                        <TableCell className="text-xs">
                          <div className="font-mono font-semibold">{ln.entry_number}</div>
                          <div className="capitalize text-muted-foreground">
                            {ln.source_type.replace(/_/g, " ")}
                            {ln.source_reference ? ` • ${ln.source_reference}` : ""}
                          </div>
                        </TableCell>
                        <TableCell className="text-xs">
                          {ln.payee && <div className="font-medium">{ln.payee}</div>}
                          <div className="text-muted-foreground">{ln.description ?? ln.memo}</div>
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {Number(ln.payment) > 0 ? formatCurrency(ln.payment, symbol) : ""}
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          {Number(ln.deposit) > 0 ? formatCurrency(ln.deposit, symbol) : ""}
                        </TableCell>
                        <TableCell className="text-right font-mono font-semibold">
                          {formatCurrency(ln.running_balance, symbol)}
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={
                              ln.cleared_status === "reconciled"
                                ? "success"
                                : ln.cleared_status === "cleared"
                                  ? "warning"
                                  : "outline"
                            }
                            className="capitalize"
                          >
                            {ln.cleared_status}
                          </Badge>
                        </TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="transactions">
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Manual bank transactions</CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Number</TableHead>
                    <TableHead>Date</TableHead>
                    <TableHead>Type</TableHead>
                    <TableHead>Account</TableHead>
                    <TableHead>Category / To</TableHead>
                    <TableHead>Payee</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">Amount</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(txnsQuery.data ?? []).length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={9} className="py-8 text-center text-muted-foreground">
                        No manual bank transactions yet.
                      </TableCell>
                    </TableRow>
                  ) : (
                    txnsQuery.data?.map((t) => (
                      <TableRow key={t.id}>
                        <TableCell className="font-mono text-xs font-semibold">
                          {t.transaction_number}
                          <BranchBadge code={t.branch_code} />
                        </TableCell>
                        <TableCell className="font-mono text-xs">{t.transaction_date}</TableCell>
                        <TableCell className="capitalize">{t.transaction_type}</TableCell>
                        <TableCell className="text-xs">{t.bank_account_name}</TableCell>
                        <TableCell className="text-xs">
                          {t.to_bank_account_name ?? t.offset_account_name}
                        </TableCell>
                        <TableCell className="text-xs">{t.payee_name ?? "—"}</TableCell>
                        <TableCell>
                          <Badge
                            variant={t.status === "reversed" ? "destructive" : "success"}
                            className="capitalize"
                          >
                            {t.status}
                          </Badge>
                        </TableCell>
                        <TableCell className="text-right font-mono font-semibold">
                          {formatCurrency(t.amount, symbol)}
                        </TableCell>
                        <TableCell className="text-right">
                          {canWrite && t.status === "posted" && (
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => {
                                setReverseReason("");
                                setReverseTarget(t);
                              }}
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

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{TYPE_LABEL[txnType]}</DialogTitle>
            <DialogDescription>Posts immediately to the General Ledger.</DialogDescription>
          </DialogHeader>
          {createMut.isError && <Alert variant="destructive">{createMut.error.message}</Alert>}
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label>Type</Label>
              <Select
                value={txnType}
                onChange={(e) => setTxnType(e.target.value as BankTransactionType)}
              >
                <option value="deposit">Deposit</option>
                <option value="withdrawal">Withdrawal</option>
                <option value="transfer">Transfer</option>
              </Select>
            </div>
            <div className="space-y-1">
              <Label>Date *</Label>
              <Input type="date" value={txnDate} onChange={(e) => setTxnDate(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label>{txnType === "transfer" ? "From account *" : "Bank / cash account *"}</Label>
              <AccountQuickAddSelect allowedSubtypes={QUICK_ADD_SUBTYPES.bank} value={bankId} onChange={(v) => setBankId(v)}>
                <option value="">Select account...</option>
                {activeBanks.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.code} — {b.name}
                  </option>
                ))}
              </AccountQuickAddSelect>
            </div>
            {txnType === "transfer" ? (
              <div className="space-y-1">
                <Label>To account *</Label>
                <AccountQuickAddSelect allowedSubtypes={QUICK_ADD_SUBTYPES.bank} value={toBankId} onChange={(v) => setToBankId(v)}>
                  <option value="">Select account...</option>
                  {activeBanks
                    .filter((b) => b.id !== bankId)
                    .map((b) => (
                      <option key={b.id} value={b.id}>
                        {b.code} — {b.name}
                      </option>
                    ))}
                </AccountQuickAddSelect>
              </div>
            ) : (
              <div className="space-y-1">
                <Label>Category account *</Label>
                <AccountQuickAddSelect allowedSubtypes={QUICK_ADD_SUBTYPES.bankOffset} value={offsetId} onChange={(v) => setOffsetId(v)}>
                  <option value="">Select account...</option>
                  {offsetAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.code} — {a.name}
                    </option>
                  ))}
                </AccountQuickAddSelect>
              </div>
            )}
            <div className="space-y-1">
              <Label>Amount ({symbol}) *</Label>
              <Input
                type="number"
                min="0.01"
                step="0.01"
                className="text-right font-mono"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
              />
            </div>
            {txnType !== "transfer" && (
              <div className="space-y-1">
                <Label>Payee / Received from</Label>
                <Input value={payee} onChange={(e) => setPayee(e.target.value)} />
              </div>
            )}
            <div className="space-y-1">
              <Label>Reference #</Label>
              <Input value={reference} onChange={(e) => setReference(e.target.value)} />
            </div>
          </div>
          <div className="space-y-1">
            <Label>Memo</Label>
            <Textarea value={memo} onChange={(e) => setMemo(e.target.value)} />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!canSubmit || createMut.isPending}
              onClick={() => createMut.mutate()}
            >
              Save &amp; Post
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(reverseTarget)} onOpenChange={(o) => !o && setReverseTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse {reverseTarget?.transaction_number}</DialogTitle>
            <DialogDescription>
              Posts a compensating journal. Transactions cleared in a reconciliation must be
              uncleared first.
            </DialogDescription>
          </DialogHeader>
          {reverseMut.isError && <Alert variant="destructive">{reverseMut.error.message}</Alert>}
          <Textarea
            placeholder="Reversal reason..."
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
