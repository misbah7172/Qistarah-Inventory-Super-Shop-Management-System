import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Banknote, Pencil, Plus, RotateCcw, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { BranchBadge } from "@/components/common/BranchBadge";
import { AttachmentPicker, AttachmentsPanel, uploadAttachments } from "@/components/common/Attachments";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import {
  AccountQuickAddSelect,
  LocationQuickAddSelect,
  PartyQuickAddSelect,
} from "@/components/common/QuickAddEntity";
import { QUICK_ADD_SUBTYPES, moneyAccounts } from "@/lib/accounts";
import { useOwnDrawerAccount } from "@/features/pos/cashApi";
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
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type {
  Account,
  ExpenseOut,
  Location,
  PaymentMethod,
  VendorSummary,
} from "@/types/api";

const CONTROL_SUBTYPES = new Set([
  "inventory",
  "accounts_receivable",
  "accounts_payable",
  "grni",
  "prepaid_unreceived",
  "vendor_advance",
  "opening_balance_equity",
]);

interface ExpenseLineDraft {
  account_id: string;
  location_id: string;
  amount: string;
}

/** Fields that post to the ledger: changing any of them replaces the expense. */
function financialKey(
  vendorId: string,
  date: string,
  paymentAccountId: string,
  lines: ExpenseLineDraft[]
): string {
  return JSON.stringify([
    vendorId || null,
    date,
    paymentAccountId,
    lines.map((l) => [l.account_id, l.location_id || null, Number(l.amount) || 0]),
  ]);
}

function categoriesLabel(exp: ExpenseOut): string {
  const seen = new Set<string>();
  const parts: string[] = [];
  for (const ln of exp.lines) {
    if (seen.has(ln.account_id)) continue;
    seen.add(ln.account_id);
    parts.push(`${ln.account_code} — ${ln.account_name}`);
  }
  return parts.join(", ");
}

export function ExpensesPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const canWrite = hasPermission("expenses:write");

  const [formOpen, setFormOpen] = useState(false);
  const [editTarget, setEditTarget] = useState<ExpenseOut | null>(null);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [reverseTarget, setReverseTarget] = useState<ExpenseOut | null>(null);
  const [reverseReason, setReverseReason] = useState("");

  const [vendorId, setVendorId] = useState("");
  const [payeeName, setPayeeName] = useState("");
  const [expenseDate, setExpenseDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [paymentAccountId, setPaymentAccountId] = useState("");
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("bank_transfer");
  const [referenceNumber, setReferenceNumber] = useState("");
  const [description, setDescription] = useState("");
  const [editReason, setEditReason] = useState("");
  const [lines, setLines] = useState<ExpenseLineDraft[]>([]);
  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const [uploadErrors, setUploadErrors] = useState<string[]>([]);
  const [originalKey, setOriginalKey] = useState("");

  const expensesQuery = useQuery({
    queryKey: ["expenses"],
    queryFn: () => apiRequest<ExpenseOut[]>("/expenses"),
  });

  const accountsQuery = useQuery({
    queryKey: ["accounting", "accounts"],
    queryFn: () => apiRequest<Account[]>("/accounting/accounts"),
  });

  const vendorsQuery = useQuery({
    queryKey: ["payables", "vendors"],
    queryFn: () => apiRequest<VendorSummary[]>("/payables/vendors"),
    enabled: formOpen,
  });

  const locationsQuery = useQuery({
    queryKey: ["locations"],
    queryFn: () => apiRequest<Location[]>("/locations"),
    enabled: formOpen,
  });

  const ownDrawer = useOwnDrawerAccount();
  const bankAccounts = moneyAccounts(accountsQuery.data, ownDrawer);
  const expenseAccounts = (accountsQuery.data ?? []).filter(
    (a) => a.is_active && !CONTROL_SUBTYPES.has(a.account_subtype)
  );
  const defaultExpenseAccount = () =>
    expenseAccounts.find((a) => a.code === "6000")?.id ?? expenseAccounts[0]?.id ?? "";

  const expenses = expensesQuery.data ?? [];
  const detail = expenses.find((e) => e.id === detailId) ?? null;

  // Deep link from the Documents page: /expenses?expenseId=...
  const [searchParams, setSearchParams] = useSearchParams();
  useEffect(() => {
    const qpExpense = searchParams.get("expenseId");
    if (qpExpense) {
      setDetailId(qpExpense);
      setSearchParams({}, { replace: true });
    }
  }, [searchParams, setSearchParams]);

  const openCreate = () => {
    setEditTarget(null);
    setVendorId("");
    setPayeeName("");
    setExpenseDate(new Date().toISOString().slice(0, 10));
    setPaymentAccountId(
      bankAccounts.find((a) => a.code === "1010")?.id ?? bankAccounts[0]?.id ?? ""
    );
    setPaymentMethod("bank_transfer");
    setReferenceNumber("");
    setDescription("");
    setEditReason("");
    setLines([{ account_id: defaultExpenseAccount(), location_id: "", amount: "" }]);
    setPendingFiles([]);
    setUploadErrors([]);
    setOriginalKey("");
    setFormOpen(true);
  };

  const openEdit = (exp: ExpenseOut) => {
    const draftLines = exp.lines.map((ln) => ({
      account_id: ln.account_id,
      location_id: ln.location_id ?? "",
      amount: String(Number(ln.amount)),
    }));
    setEditTarget(exp);
    setVendorId(exp.vendor_id ?? "");
    setPayeeName(exp.payee_name);
    setExpenseDate(exp.expense_date);
    setPaymentAccountId(exp.payment_account_id);
    setPaymentMethod(exp.payment_method as PaymentMethod);
    setReferenceNumber(exp.reference_number ?? "");
    // Older expenses kept their text on the lines; show it so it is not lost on save.
    setDescription(
      exp.notes ?? Array.from(new Set(exp.lines.map((ln) => ln.description))).join("\n")
    );
    setEditReason("");
    setLines(draftLines);
    setPendingFiles([]);
    setUploadErrors([]);
    setOriginalKey(
      financialKey(exp.vendor_id ?? "", exp.expense_date, exp.payment_account_id, draftLines)
    );
    setDetailId(null);
    setFormOpen(true);
  };

  const invalidateAll = () => {
    queryClient.invalidateQueries({ queryKey: ["expenses"] });
    queryClient.invalidateQueries({ queryKey: ["accounting"] });
    queryClient.invalidateQueries({ queryKey: ["banking"] });
    queryClient.invalidateQueries({ queryKey: ["attachments"] });
  };

  const willReplace =
    Boolean(editTarget) &&
    financialKey(vendorId, expenseDate, paymentAccountId, lines) !== originalKey;

  const saveMut = useMutation<ExpenseOut, ApiError>({
    mutationFn: async () => {
      const body = {
        vendor_id: vendorId || null,
        payee_name: payeeName.trim() || null,
        expense_date: expenseDate || null,
        payment_account_id: paymentAccountId || null,
        payment_method: paymentMethod,
        reference_number: referenceNumber.trim() || null,
        notes: description.trim() || null,
        lines: lines.map((l) => ({
          account_id: l.account_id,
          location_id: l.location_id || null,
          amount: l.amount,
        })),
        ...(editTarget ? { edit_reason: editReason.trim() || null } : {}),
      };
      const saved = await apiRequest<ExpenseOut>(
        editTarget ? `/expenses/${editTarget.id}` : "/expenses",
        { method: editTarget ? "PUT" : "POST", body: JSON.stringify(body) }
      );
      if (pendingFiles.length > 0) {
        setUploadErrors(await uploadAttachments("expense", saved.id, pendingFiles));
      }
      return saved;
    },
    onSuccess: (saved) => {
      setFormOpen(false);
      setPendingFiles([]);
      invalidateAll();
      setDetailId(saved.id);
    },
  });

  const reverseMut = useMutation<ExpenseOut, ApiError>({
    mutationFn: () =>
      apiRequest<ExpenseOut>(`/expenses/${reverseTarget?.id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reason: reverseReason.trim() }),
      }),
    onSuccess: () => {
      setReverseTarget(null);
      setReverseReason("");
      invalidateAll();
    },
  });

  const totalDraftSum = lines.reduce((s, l) => s + (Number(l.amount) || 0), 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <Banknote className="h-5 w-5" />
            Expenses (QuickBooks Direct Paid)
          </h1>
        </div>
        {canWrite && (
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" />
            New Expense
          </Button>
        )}
      </div>

      {uploadErrors.length > 0 && (
        <Alert variant="warning">
          Expense saved, but some files were not attached:
          {uploadErrors.map((e) => (
            <div key={e}>{e}</div>
          ))}
        </Alert>
      )}

      <Card>
        <CardContent className="p-0">
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Expense #</TableHead>
                <TableHead>Date / Ref</TableHead>
                <TableHead>Payee</TableHead>
                <TableHead>Paid From</TableHead>
                <TableHead>Categories</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right">Total</TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {expenses.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={8} className="py-8 text-center text-muted-foreground">
                    No direct expenses recorded yet.
                  </TableCell>
                </TableRow>
              ) : (
                expenses.map((exp) => (
                  <TableRow key={exp.id}>
                    <TableCell>
                      <button
                        type="button"
                        className="font-mono text-xs font-semibold text-primary underline-offset-2 hover:underline"
                        onClick={() => setDetailId(exp.id)}
                      >
                        {exp.expense_number}
                      </button>
                      <BranchBadge code={exp.branch_code} />
                    </TableCell>
                    <TableCell className="text-xs">
                      <div className="font-mono">{exp.expense_date}</div>
                      <div className="capitalize text-muted-foreground">
                        {exp.payment_method.replace(/_/g, " ")}
                        {exp.reference_number ? ` • ${exp.reference_number}` : ""}
                      </div>
                    </TableCell>
                    <TableCell className="font-medium">{exp.payee_name}</TableCell>
                    <TableCell className="text-xs">
                      {exp.payment_account_code} — {exp.payment_account_name}
                    </TableCell>
                    <TableCell className="text-xs">{categoriesLabel(exp)}</TableCell>
                    <TableCell>
                      <Badge
                        variant={exp.status === "reversed" ? "destructive" : "success"}
                        className="capitalize"
                      >
                        {exp.replaced_by_expense_number ? "Edited" : exp.status}
                      </Badge>
                      {exp.replaced_by_expense_number && (
                        <div className="mt-0.5 text-[11px] text-muted-foreground">
                          → {exp.replaced_by_expense_number}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono font-semibold">
                      {formatCurrency(exp.total_amount, symbol)}
                    </TableCell>
                    <TableCell className="text-right">
                      {canWrite && exp.status === "posted" && (
                        <div className="inline-flex items-center gap-1">
                          <Button size="sm" variant="ghost" onClick={() => openEdit(exp)}>
                            <Pencil className="h-3.5 w-3.5" />
                            Edit
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className="text-destructive"
                            onClick={() => {
                              setReverseTarget(exp);
                              setReverseReason("");
                            }}
                          >
                            <RotateCcw className="h-3.5 w-3.5" />
                            Reverse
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

      {/* Create / Edit */}
      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {editTarget ? `Edit Expense — ${editTarget.expense_number}` : "Record Immediate Expense"}
            </DialogTitle>
            <DialogDescription>
              Posts Dr Expense / Asset Account and Cr Bank / Cash Account automatically.
            </DialogDescription>
          </DialogHeader>
          {saveMut.isError && <Alert variant="destructive">{saveMut.error.message}</Alert>}
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label>Vendor (Optional)</Label>
                <PartyQuickAddSelect
                  partyType="vendor"
                  value={vendorId}
                  onChange={(v, created) => {
                    const id = v;
                    setVendorId(id);
                    const name =
                      created?.name ??
                      vendorsQuery.data?.find((x) => x.recipient.id === id)?.recipient.name;
                    if (name && !payeeName.trim()) setPayeeName(name);
                  }}
                >
                  <option value="">Walk-in / Other Payee...</option>
                  {(vendorsQuery.data ?? []).map((v) => (
                    <option key={v.recipient.id} value={v.recipient.id}>
                      {v.recipient.name}
                    </option>
                  ))}
                </PartyQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>To/Receiver *</Label>
                <Input
                  value={payeeName}
                  onChange={(e) => setPayeeName(e.target.value)}
                  placeholder="e.g. DHL Express / Electric Co"
                />
              </div>
              <div className="space-y-1">
                <Label>Payment Account *</Label>
                <AccountQuickAddSelect
                  allowedSubtypes={QUICK_ADD_SUBTYPES.bank}
                  value={paymentAccountId}
                  onChange={(v) => setPaymentAccountId(v)}
                >
                  {bankAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.code} — {a.name}
                    </option>
                  ))}
                </AccountQuickAddSelect>
              </div>
              <div className="space-y-1">
                <Label>Date / Method / Ref</Label>
                <div className="flex gap-2">
                  <Input
                    type="date"
                    value={expenseDate}
                    onChange={(e) => setExpenseDate(e.target.value)}
                  />
                  <Select
                    value={paymentMethod}
                    onChange={(e) => setPaymentMethod(e.target.value as PaymentMethod)}
                  >
                    <option value="bank_transfer">Bank Transfer</option>
                    <option value="cash">Cash</option>
                    <option value="card">Card</option>
                    <option value="cheque">Cheque</option>
                    <option value="other">Other</option>
                  </Select>
                  <Input
                    placeholder="Ref #"
                    value={referenceNumber}
                    onChange={(e) => setReferenceNumber(e.target.value)}
                  />
                </div>
              </div>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <Label>Expense Category Lines</Label>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    setLines((prev) => [
                      ...prev,
                      { account_id: defaultExpenseAccount(), location_id: "", amount: "" },
                    ])
                  }
                >
                  <Plus className="h-3.5 w-3.5" />
                  Add Line
                </Button>
              </div>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Expense Account</TableHead>
                    <TableHead>Warehouse</TableHead>
                    <TableHead className="w-40 text-right">Amount *</TableHead>
                    <TableHead className="w-10" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {lines.map((ln, idx) => (
                    <TableRow key={idx}>
                      <TableCell>
                        <AccountQuickAddSelect
                          value={ln.account_id}
                          onChange={(v) =>
                            setLines((prev) =>
                              prev.map((x, i) => (i === idx ? { ...x, account_id: v } : x))
                            )
                          }
                        >
                          {expenseAccounts.map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.code} — {a.name}
                            </option>
                          ))}
                        </AccountQuickAddSelect>
                      </TableCell>
                      <TableCell>
                        <LocationQuickAddSelect
                          value={ln.location_id}
                          onChange={(v) =>
                            setLines((prev) =>
                              prev.map((x, i) => (i === idx ? { ...x, location_id: v } : x))
                            )
                          }
                        >
                          <option value="">General</option>
                          {(locationsQuery.data ?? []).map((loc) => (
                            <option key={loc.id} value={loc.id}>
                              {loc.code}
                            </option>
                          ))}
                        </LocationQuickAddSelect>
                      </TableCell>
                      <TableCell>
                        <Input
                          type="number"
                          min="0.01"
                          step="any"
                          className="text-right font-mono"
                          value={ln.amount}
                          onChange={(e) =>
                            setLines((prev) =>
                              prev.map((x, i) => (i === idx ? { ...x, amount: e.target.value } : x))
                            )
                          }
                        />
                      </TableCell>
                      <TableCell>
                        {lines.length > 1 && (
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label="Remove line"
                            onClick={() => setLines((prev) => prev.filter((_, i) => i !== idx))}
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <div className="text-right font-mono text-sm font-semibold">
                Total Expense: {formatCurrency(totalDraftSum, symbol)}
              </div>
            </div>

            <div className="space-y-1">
              <Label>Description *</Label>
              <Textarea
                rows={5}
                value={description}
                placeholder="What was purchased or paid for..."
                onChange={(e) => setDescription(e.target.value)}
              />
            </div>

            {editTarget ? (
              <AttachmentsPanel entityType="expense" entityId={editTarget.id} canWrite={canWrite} />
            ) : (
              <AttachmentPicker files={pendingFiles} onChange={setPendingFiles} />
            )}

            {willReplace && (
              <div className="space-y-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-xs">
                <div>
                  Amount, account, warehouse, vendor, date or payment account changed:{" "}
                  <strong>{editTarget?.expense_number}</strong> will be reversed and a corrected
                  expense posted in its place.
                </div>
                <Input
                  placeholder="Reason for the change (optional)"
                  value={editReason}
                  onChange={(e) => setEditReason(e.target.value)}
                />
              </div>
            )}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setFormOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={
                (!vendorId && !payeeName.trim()) ||
                !description.trim() ||
                lines.some((l) => !l.account_id || (Number(l.amount) || 0) <= 0) ||
                saveMut.isPending
              }
              onClick={() => saveMut.mutate()}
            >
              {saveMut.isPending
                ? "Saving..."
                : editTarget
                  ? willReplace
                    ? "Save Correction"
                    : "Save Changes"
                  : "Save & Post Expense"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Detail (click on the expense number) */}
      <Dialog open={Boolean(detail)} onOpenChange={(o) => !o && setDetailId(null)}>
        <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto">
          {detail && (
            <>
              <DialogHeader>
                <DialogTitle className="flex flex-wrap items-center gap-2">
                  Expense {detail.expense_number}
                  <Badge
                    variant={detail.status === "reversed" ? "destructive" : "success"}
                    className="capitalize"
                  >
                    {detail.replaced_by_expense_number ? "Edited" : detail.status}
                  </Badge>
                </DialogTitle>
                <DialogDescription>
                  {detail.payee_name} • {detail.expense_date} • paid from{" "}
                  {detail.payment_account_code} — {detail.payment_account_name} (
                  {detail.payment_method.replace(/_/g, " ")}
                  {detail.reference_number ? `, ${detail.reference_number}` : ""})
                </DialogDescription>
              </DialogHeader>
              <div className="space-y-4 text-sm">
                {(detail.replaces_expense_id || detail.replaced_by_expense_id) && (
                  <div className="rounded-md border bg-muted/40 p-2 text-xs">
                    {detail.replaces_expense_id && (
                      <div>
                        Correction of{" "}
                        <button
                          type="button"
                          className="font-mono font-semibold text-primary hover:underline"
                          onClick={() => setDetailId(detail.replaces_expense_id)}
                        >
                          {detail.replaces_expense_number}
                        </button>
                      </div>
                    )}
                    {detail.replaced_by_expense_id && (
                      <div>
                        Replaced by{" "}
                        <button
                          type="button"
                          className="font-mono font-semibold text-primary hover:underline"
                          onClick={() => setDetailId(detail.replaced_by_expense_id)}
                        >
                          {detail.replaced_by_expense_number}
                        </button>
                      </div>
                    )}
                  </div>
                )}
                {detail.status === "reversed" && detail.reversal_reason && (
                  <Alert variant="warning">Reversed: {detail.reversal_reason}</Alert>
                )}
                <div className="space-y-1">
                  <div className="text-xs font-semibold text-muted-foreground">Description</div>
                  <p className="whitespace-pre-wrap">
                    {detail.notes ||
                      Array.from(new Set(detail.lines.map((ln) => ln.description))).join("\n")}
                  </p>
                </div>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Category</TableHead>
                      <TableHead>Warehouse</TableHead>
                      <TableHead className="text-right">Amount</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {detail.lines.map((ln) => (
                      <TableRow key={ln.id}>
                        <TableCell className="text-xs">
                          {ln.account_code} — {ln.account_name}
                        </TableCell>
                        <TableCell className="text-xs">{ln.location_code ?? "General"}</TableCell>
                        <TableCell className="text-right font-mono text-xs">
                          {formatCurrency(ln.amount, symbol)}
                        </TableCell>
                      </TableRow>
                    ))}
                    <TableRow>
                      <TableCell colSpan={2} className="text-right text-xs font-semibold">
                        Total
                      </TableCell>
                      <TableCell className="text-right font-mono font-semibold">
                        {formatCurrency(detail.total_amount, symbol)}
                      </TableCell>
                    </TableRow>
                  </TableBody>
                </Table>
                <AttachmentsPanel
                  entityType="expense"
                  entityId={detail.id}
                  canWrite={canWrite && detail.status === "posted"}
                />
                <div className="text-[11px] text-muted-foreground">
                  Recorded by {detail.created_by_username} on{" "}
                  {new Date(detail.created_at).toLocaleString()}
                </div>
              </div>
              {canWrite && detail.status === "posted" && (
                <DialogFooter>
                  <Button variant="outline" onClick={() => openEdit(detail)}>
                    <Pencil className="h-3.5 w-3.5" />
                    Edit
                  </Button>
                </DialogFooter>
              )}
            </>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(reverseTarget)} onOpenChange={(o) => !o && setReverseTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Reverse Expense — {reverseTarget?.expense_number}</DialogTitle>
            <DialogDescription>
              Posts a compensating reversal restoring Cash / Bank balance.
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
