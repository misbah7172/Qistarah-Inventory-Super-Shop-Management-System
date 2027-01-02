import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Calculator, Plus } from "lucide-react";
import { useState } from "react";

import { AccountQuickAddSelect } from "@/components/common/QuickAddEntity";
import { formatCurrency } from "@/components/common/StockStatusBadge";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import { paisa, refreshCash, usePaymentModes } from "@/features/pos/cashApi";
import { connected } from "@/features/stock-counts/countApi";
import { QUICK_ADD_SUBTYPES } from "@/lib/accounts";
import { apiRequest } from "@/lib/api";
import { resolveWriteBranch, useOnBranchSwitch } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import { trimDecimal } from "@/lib/prices";
import type { BankAccountSummary, Counter, CounterList, PaymentMode, SafeAccount } from "@/types/api";

/** Cash and bank accounts that are not a cash drawer. */
function useMoneyChoices() {
  const { hasPermission } = useAuth();
  const query = useQuery({
    queryKey: ["banking", "accounts"],
    queryFn: () => connected(apiRequest<BankAccountSummary[]>("/banking/accounts")),
    enabled: hasPermission("banking:read"),
  });
  return (query.data ?? []).filter((a) => a.is_active && !a.counter_id);
}

function MoneyAccountSelect({ id, value, onChange, current }: {
  id: string;
  value: string;
  onChange: (value: string) => void;
  /** Shown even when the person may not list the accounts. */
  current?: { id: string; name: string } | null;
}) {
  const accounts = useMoneyChoices();
  return (
    <AccountQuickAddSelect
      id={id}
      allowedSubtypes={QUICK_ADD_SUBTYPES.bank}
      value={value}
      onChange={onChange}
    >
      <option value="">Choose an account</option>
      {current && !accounts.some((a) => a.id === current.id) && (
        <option value={current.id}>{current.name}</option>
      )}
      {accounts.map((a) => (
        <option key={a.id} value={a.id}>
          {a.code} - {a.name}
        </option>
      ))}
    </AccountQuickAddSelect>
  );
}

function SafeCard({ safe, suggested, canChange }: {
  safe: SafeAccount | null;
  suggested: SafeAccount | null;
  canChange: boolean;
}) {
  const queryClient = useQueryClient();
  const [chosen, setChosen] = useState<string | null>(null);
  const known = safe ?? suggested;
  const value = chosen ?? known?.account_id ?? "";
  const mut = useMutation<SafeAccount, Error>({
    mutationFn: () =>
      connected(
        apiRequest<SafeAccount>("/counters/safe-account", {
          method: "PUT",
          body: JSON.stringify({ account_id: value }),
        })
      ),
    onSuccess: async () => {
      await refreshCash(queryClient);
      setChosen(null);
    },
  });
  return (
    <Card>
      <CardHeader>
        <CardTitle>Where is cash kept outside the drawers?</CardTitle>
        <CardDescription>
          The safe or cash box of this branch. Change money comes from it, and the cash of the
          drawers goes into it. Choose an account that only holds cash.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        {!canChange && (
          <p className="text-sm">
            {safe ? `${safe.code} - ${safe.name}` : "Not chosen yet. Ask the owner to choose it."}
          </p>
        )}
        {canChange && (
          <>
            {!safe && suggested && (
              <p className="text-sm text-muted-foreground">
                Suggested: {suggested.code} - {suggested.name}. Save to confirm it.
              </p>
            )}
            <div className="flex flex-wrap items-end gap-2">
              <div className="min-w-0 flex-1 space-y-1.5 sm:max-w-sm">
                <Label htmlFor="safe-account">Account of the safe</Label>
                <MoneyAccountSelect
                  id="safe-account"
                  value={value}
                  onChange={setChosen}
                  current={known && { id: known.account_id, name: `${known.code} - ${known.name}` }}
                />
              </div>
              <Button
                disabled={!value || value === safe?.account_id || mut.isPending}
                onClick={() => mut.mutate()}
              >
                {mut.isPending ? "Saving..." : "Save safe"}
              </Button>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

function CounterForm({ counter, onClose }: { counter: Counter | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [code, setCode] = useState(counter?.code ?? "");
  const [name, setName] = useState(counter?.name ?? "");
  const [float, setFloat] = useState(counter ? trimDecimal(counter.default_float) : "");
  const [active, setActive] = useState(counter?.is_active ?? true);
  const valid =
    /^[A-Za-z0-9]{1,8}$/.test(code.trim()) && name.trim() !== "" && paisa(float || "0") !== null;
  const mut = useMutation<Counter, Error>({
    mutationFn: () => {
      const body = { name: name.trim(), default_float: float || "0" };
      return connected(
        counter
          ? apiRequest<Counter>(`/counters/${counter.id}`, {
              method: "PATCH",
              body: JSON.stringify({ ...body, is_active: active }),
            })
          : apiRequest<Counter>("/counters", {
              method: "POST",
              body: JSON.stringify({ ...body, code: code.trim() }),
            })
      );
    },
    onSuccess: async () => {
      await refreshCash(queryClient);
      onClose();
    },
  });
  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (valid && !mut.isPending) mut.mutate();
      }}
    >
      {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
      <div className="space-y-1.5">
        <Label htmlFor="counter-code">Short code</Label>
        <Input
          id="counter-code"
          maxLength={8}
          placeholder="C1"
          disabled={counter !== null}
          value={code}
          onChange={(e) => setCode(e.target.value)}
        />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="counter-name">Name</Label>
        <Input
          id="counter-name"
          maxLength={80}
          placeholder="Front counter"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="counter-float">Usual change money</Label>
        <Input
          id="counter-float"
          inputMode="decimal"
          placeholder="2000"
          value={float}
          onChange={(e) => setFloat(e.target.value)}
        />
      </div>
      {counter && (
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} />
          In use
        </label>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" disabled={mut.isPending} onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={!valid || mut.isPending}>
          {mut.isPending ? "Saving..." : "Save counter"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function PaymentModeForm({ mode, onClose }: { mode: PaymentMode; onClose: () => void }) {
  const queryClient = useQueryClient();
  const [account, setAccount] = useState(mode.settlement_account_id ?? "");
  const [charge, setCharge] = useState(trimDecimal(mode.charge_pct));
  const [needsId, setNeedsId] = useState(mode.requires_reference);
  const [active, setActive] = useState(mode.is_active);
  const chargeOk = /^\d{1,2}(\.\d{1,4})?$/.test(charge.trim() || "0");
  const mut = useMutation<PaymentMode, Error>({
    mutationFn: () =>
      connected(
        apiRequest<PaymentMode>(`/payment-modes/${mode.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            settlement_account_id: account || null,
            charge_pct: charge.trim() || "0",
            requires_reference: needsId,
            is_active: active,
          }),
        })
      ),
    onSuccess: async () => {
      await refreshCash(queryClient);
      onClose();
    },
  });
  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (chargeOk && !(active && !account) && !mut.isPending) mut.mutate();
      }}
    >
      {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
      <label className="flex items-center gap-2 text-sm">
        <input
          id="mode-active"
          type="checkbox"
          checked={active}
          onChange={(e) => setActive(e.target.checked)}
        />
        Customers can pay with {mode.name}
      </label>
      <div className="space-y-1.5">
        <Label htmlFor="mode-account">Where does the money arrive?</Label>
        <MoneyAccountSelect
          id="mode-account"
          value={account}
          onChange={setAccount}
          current={
            mode.settlement_account_id
              ? { id: mode.settlement_account_id, name: mode.settlement_account_name ?? "" }
              : null
          }
        />
        {active && !account && (
          <p className="text-sm text-destructive">Choose the account before you switch it on.</p>
        )}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="mode-charge">Charge in %</Label>
        <Input
          id="mode-charge"
          inputMode="decimal"
          className="w-32"
          value={charge}
          onChange={(e) => setCharge(e.target.value)}
        />
        <p className="text-sm text-muted-foreground">
          What {mode.name} keeps of each payment. The shop pays it; the customer pays the normal
          price.
        </p>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={needsId}
          onChange={(e) => setNeedsId(e.target.checked)}
        />
        The cashier must enter the transaction ID
      </label>
      <DialogFooter>
        <Button type="button" variant="outline" disabled={mut.isPending} onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={!chargeOk || (active && !account) || mut.isPending}>
          {mut.isPending ? "Saving..." : "Save method"}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function CountersPage() {
  const { hasPermission, defaultBranchId } = useAuth();
  const { symbol } = useCurrency();
  const canCounters = hasPermission("counters:manage");
  const canModes = hasPermission("payment_modes:manage");
  const canSafe =
    hasPermission("branches:all") || (canCounters && hasPermission("accounting:write"));
  const writeBranch = resolveWriteBranch(defaultBranchId);
  const [editing, setEditing] = useState<Counter | "new" | null>(null);
  const [mode, setMode] = useState<PaymentMode | null>(null);
  useOnBranchSwitch(() => setEditing(null));

  const countersQuery = useQuery({
    queryKey: ["cash", "counters", true],
    queryFn: () => connected(apiRequest<CounterList>("/counters?include_inactive=true")),
    enabled: canCounters,
  });
  const modesQuery = usePaymentModes(true);
  if (!canCounters && !canModes) {
    return <Alert variant="destructive">Your role cannot change counters.</Alert>;
  }
  const data = countersQuery.data;

  return (
    <div className="space-y-4">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <Calculator className="h-5 w-5" />
          Counters &amp; Payment Methods
        </h1>
        <p className="text-sm text-muted-foreground">
          As soon as a branch has a counter, everybody who sells there opens a cash drawer first.
        </p>
      </div>

      {canCounters && !writeBranch && (
        <Alert>Choose one branch at the top of the page to change its safe and counters.</Alert>
      )}
      {countersQuery.isError && (
        <Alert variant="destructive">{countersQuery.error.message}</Alert>
      )}
      {data && writeBranch && (
        <SafeCard
          key={writeBranch}
          safe={data.safe}
          suggested={data.suggested_safe}
          canChange={canSafe}
        />
      )}
      {data && (
        <Card>
          <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
            <CardTitle>Counters</CardTitle>
            <Button
              disabled={!writeBranch || !data.safe}
              title={data.safe ? undefined : "Choose the safe first"}
              onClick={() => setEditing("new")}
            >
              <Plus className="h-4 w-4" />
              Add counter
            </Button>
          </CardHeader>
          <CardContent>
            {data.counters.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                {data.safe || !writeBranch
                  ? "No counters yet."
                  : "No counters yet. Save the account of the safe first."}
              </p>
            ) : (
              <Table sortable>
                <TableHeader>
                  <TableRow>
                    <TableHead>Counter</TableHead>
                    <TableHead>Branch</TableHead>
                    <TableHead className="text-right">Usual change money</TableHead>
                    <TableHead>Now</TableHead>
                    <TableHead />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.counters.map((c) => (
                    <TableRow key={c.id}>
                      <TableCell>
                        <span className="font-medium">{c.code}</span> {c.name}
                      </TableCell>
                      <TableCell>{c.branch_code}</TableCell>
                      <TableCell className="text-right tabular-nums">
                        {formatCurrency(c.default_float, symbol)}
                      </TableCell>
                      <TableCell>
                        {!c.is_active ? (
                          <Badge variant="secondary">Off</Badge>
                        ) : c.opened_by_name ? (
                          <Badge variant="success">Open: {c.opened_by_name}</Badge>
                        ) : (
                          "Closed"
                        )}
                      </TableCell>
                      <TableCell className="text-right">
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={!writeBranch}
                          onClick={() => setEditing(c)}
                        >
                          Edit
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Payment methods</CardTitle>
          <CardDescription>
            For all branches. Cash goes into the cash drawer and is always on.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {modesQuery.isError && <Alert variant="destructive">{modesQuery.error.message}</Alert>}
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Method</TableHead>
                <TableHead>Money arrives in</TableHead>
                <TableHead className="text-right">Charge</TableHead>
                <TableHead>Status</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {(modesQuery.data ?? []).map((m) => (
                <TableRow key={m.id}>
                  <TableCell className="font-medium">{m.name}</TableCell>
                  <TableCell>
                    {m.kind === "cash" ? "Cash drawer" : (m.settlement_account_name ?? "Not chosen")}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {Number(m.charge_pct) === 0 ? "–" : `${trimDecimal(m.charge_pct)}%`}
                  </TableCell>
                  <TableCell>
                    <Badge variant={m.is_active ? "success" : "secondary"}>
                      {m.is_active ? "On" : "Off"}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-right">
                    {canModes && m.kind !== "cash" && (
                      <Button
                        size="sm"
                        variant="outline"
                        aria-label={`Edit ${m.name}`}
                        onClick={() => setMode(m)}
                      >
                        Edit
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Dialog open={editing !== null} onOpenChange={(o) => !o && setEditing(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {editing === "new" || !editing ? "New counter" : `Counter ${editing.code}`}
            </DialogTitle>
            <DialogDescription>
              Each counter has its own cash drawer. The short code cannot be changed later.
            </DialogDescription>
          </DialogHeader>
          {editing && (
            <CounterForm
              counter={editing === "new" ? null : editing}
              onClose={() => setEditing(null)}
            />
          )}
        </DialogContent>
      </Dialog>
      <Dialog open={mode !== null} onOpenChange={(o) => !o && setMode(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{mode?.name}</DialogTitle>
            <DialogDescription>These settings count for every branch.</DialogDescription>
          </DialogHeader>
          {mode && <PaymentModeForm key={mode.id} mode={mode} onClose={() => setMode(null)} />}
        </DialogContent>
      </Dialog>
    </div>
  );
}
