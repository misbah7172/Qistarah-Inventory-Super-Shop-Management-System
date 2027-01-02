import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useAuth } from "@/features/auth/useAuth";
import { errorText, paisa, useCashPost, usePaymentModes } from "@/features/pos/cashApi";
import { DiscountInput } from "@/features/pos/DiscountInput";
import { badDiscount, discountFields, type Discount } from "@/features/pos/discount";
import { useShortcuts } from "@/features/pos/useShortcuts";
import { SaleError } from "@/features/sales/SaleError";
import { connected, newKey } from "@/features/stock-counts/countApi";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { minPriceOverride } from "@/lib/prices";
import { fromScaled } from "@/lib/units";
import type { CheckoutOut, PosApproval, PricedCart } from "@/types/api";

/** Mutation key: the cart of the page is locked while a bill is saved. */
export const CHECKOUT = ["pos", "checkout"];

interface Part {
  key: string;
  /** "" = cash. */
  modeId: string;
  /** Empty: what is left to pay. */
  amount: string;
  reference: string;
}

const newPart = (): Part => ({ key: newKey(), modeId: "", amount: "", reference: "" });

function useSettled(value: string, ms: number): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

interface CounterCheckoutProps {
  /** Lines for the server, or null while the cart cannot be sold. */
  lines: Record<string, unknown>[] | null;
  customerId: string;
  locationId: string;
  /** Of the page, because it goes on hold with the lines. */
  billDiscount: Discount;
  onBillDiscount: (discount: Discount) => void;
  onDone: (sale: CheckoutOut) => void;
}

/** Discount, payments and approval of a counter sale. The server calculates the bill. */
export function CounterCheckout({
  lines,
  customerId,
  locationId,
  billDiscount,
  onBillDiscount,
  onDone,
}: CounterCheckoutProps) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const post = useCashPost();
  const modes = usePaymentModes().data ?? [];
  const money = (v: string | bigint) =>
    formatCurrency(typeof v === "bigint" ? fromScaled(v, 2) : v, symbol);

  const [parts, setParts] = useState<Part[]>(() => [newPart()]);
  const [payLater, setPayLater] = useState(false);
  const [received, setReceived] = useState("");
  const [override, setOverride] = useState<{ reason: string; for: string } | null>(null);
  const [approval, setApproval] = useState<{ given: PosApproval; for: string } | null>(null);
  const [asking, setAsking] = useState(false);
  const paymentRef = useRef<HTMLDivElement>(null);

  // ------------------------------------------------------------------------ the bill
  const discountWrong = badDiscount(billDiscount);
  const base = JSON.stringify({
    customer_id: customerId || null,
    location_id: locationId || null,
    lines: lines ?? [],
    ...discountFields(billDiscount, "bill_discount_"),
  });
  const cart: Record<string, unknown> = {
    ...JSON.parse(base),
    ...minPriceOverride(override?.for === base ? override.reason : undefined),
  };
  const request = JSON.stringify(cart);
  const settled = useSettled(request, 250);
  const canPrice = lines !== null && !discountWrong && settled === request;
  const priceQuery = useQuery({
    queryKey: ["pos", "price", settled],
    queryFn: () =>
      connected(apiRequest<PricedCart>("/pos/price", { method: "POST", body: settled })),
    enabled: canPrice,
    placeholderData: (prev) => prev,
    retry: false,
    gcTime: 0,
  });
  const shown = lines === null ? undefined : priceQuery.data;
  const priced =
    canPrice && !priceQuery.isPlaceholderData && !priceQuery.isFetching && !priceQuery.isError
      ? priceQuery.data
      : undefined;
  const toPay = priced ? paisa(priced.to_pay) : null;

  // -------------------------------------------------------------------- the payments
  const later = payLater && customerId !== "";
  const cash = modes.find((m) => m.kind === "cash");
  const entered = parts.map((p) => ({
    ...p,
    mode: modes.find((m) => m.id === p.modeId) ?? cash,
    blank: p.amount.trim() === "",
    value: p.amount.trim() === "" ? 0n : paisa(p.amount),
  }));
  const sum = entered.reduce((total, p) => total + (p.value ?? 0n), 0n);
  const rest = (toPay ?? 0n) - sum;
  const blanks = entered.filter((p) => p.blank).length;
  const payments = entered
    .map((p) => ({ ...p, value: p.blank && !later && blanks === 1 ? rest : (p.value ?? 0n) }))
    .filter((p) => !(later && p.blank));
  const due = later && rest > 0n ? rest : 0n;
  const cashParts = payments.filter((p) => p.mode?.kind === "cash");
  const cashAmount = cashParts[0]?.value ?? 0n;
  const receivedAmount = received.trim() ? paisa(received) : null;
  const change = receivedAmount === null ? null : receivedAmount - cashAmount;

  let problem: string | null = null;
  if (toPay !== null) {
    const noId = payments.find((p) => p.mode?.requires_reference && !p.reference.trim());
    if (toPay <= 0n) problem = "The bill must be more than zero.";
    else if (entered.some((p) => p.value === null || (!p.blank && p.value <= 0n)))
      problem = "Check the payment amounts (at most 2 decimals).";
    else if (!later && blanks > 1) problem = "Enter the amount of each payment.";
    else if (rest < 0n) problem = `The payments are ${money(-rest)} too much.`;
    else if (!later && blanks === 1 && rest === 0n)
      problem = "Nothing is left for the last payment. Remove it.";
    else if (!later && blanks === 0 && rest > 0n) problem = `${money(rest)} is still missing.`;
    else if (cashParts.length > 1) problem = "Enter the cash as one amount.";
    else if (payments.some((p) => !p.mode)) problem = "Choose a payment method.";
    else if (noId) problem = `Enter the transaction ID of the ${noId.mode?.name} payment.`;
    else if (received.trim() && receivedAmount === null) problem = "Check the cash received.";
    else if (change !== null && change < 0n && cashAmount > 0n)
      problem = `The cash is ${money(-change)} short.`;
  }

  // -------------------------------------------------------------------- the approval
  const needs = [
    ...(priced?.needs_approval ?? []).map((n) => n.message),
    ...(due > 0n && !hasPermission("pos:approve") ? [`${money(due)} is paid later`] : []),
  ];
  const bill = { ...cart, due_amount: fromScaled(due, 2) };
  const billKey = JSON.stringify(bill);
  const given = approval?.for === billKey ? approval.given : null;
  const ready = toPay !== null && problem === null;

  const saleMut = useMutation<CheckoutOut, Error>({
    mutationKey: CHECKOUT,
    mutationFn: () =>
      post<CheckoutOut>("/pos/checkout", {
        ...bill,
        payments: payments.map((p) => ({
          payment_mode_id: p.mode?.id,
          amount: fromScaled(p.value, 2),
          reference: p.reference.trim() || null,
        })),
        cash_tendered: received.trim() && cashAmount > 0n ? received.trim() : null,
        approval_id: needs.length > 0 ? given?.id : null,
      }),
    onSuccess: (sale) => {
      for (const key of ["items", "sales", "accounting", "banking", "cash"]) {
        queryClient.invalidateQueries({ queryKey: [key] });
      }
      onDone(sale);
    },
    onError: (error) => {
      if (!(error instanceof ApiError)) return;
      if (error.code === "approval_required") setApproval(null);
      queryClient.invalidateQueries({ queryKey: ["pos", "price"] });
    },
  });
  const error = priceQuery.isError && canPrice ? priceQuery.error : saleMut.error;
  const setPart = (key: string, patch: Partial<Part>) =>
    setParts((all) => all.map((p) => (p.key === key ? { ...p, ...patch } : p)));
  const single = parts.length === 1;

  const complete = () => {
    if (!ready || saleMut.isPending) return;
    if (needs.length > 0 && !given) setAsking(true);
    else saleMut.mutate();
  };
  const isExactCash =
    single && !later && !received.trim() && entered[0].blank && entered[0].mode?.kind === "cash";
  const payExactCash = () => {
    if (isExactCash) return complete();
    // Something else was entered: show the change first, the next press completes the sale.
    setParts([newPart()]);
    setPayLater(false);
    setReceived("");
  };
  useShortcuts({
    F8: () => {
      const box = paymentRef.current;
      (box?.querySelector<HTMLElement>("input[inputmode=decimal]") ??
        box?.querySelector<HTMLElement>("button, input"))?.focus();
    },
    F9: payExactCash,
    "Ctrl+Enter": complete,
  });

  return (
    <div className="space-y-3">
      <div className="space-y-1">
        <Label htmlFor="bill-discount">Discount on the bill</Label>
        <DiscountInput
          id="bill-discount"
          label="Discount on the bill"
          value={billDiscount}
          onChange={onBillDiscount}
        />
      </div>

      <div
        className={`space-y-1 rounded-md bg-muted p-3 text-sm ${priced || !shown ? "" : "opacity-60"}`}
      >
        {shown && Number(shown.line_discount) + Number(shown.bill_discount) > 0 && (
          <>
            <Row label="Goods" value={money(shown.subtotal)} />
            {Number(shown.line_discount) > 0 && (
              <Row label="Discount on products" value={`-${money(shown.line_discount)}`} />
            )}
            {Number(shown.bill_discount) > 0 && (
              <Row label="Discount on the bill" value={`-${money(shown.bill_discount)}`} />
            )}
          </>
        )}
        <div className="flex justify-between text-lg font-semibold">
          <span>To pay</span>
          <span className="tabular-nums" data-testid="to-pay">
            {money(shown?.to_pay ?? "0")}
          </span>
        </div>
      </div>

      <div ref={paymentRef} className="space-y-3">
        <div className="space-y-2">
          {entered.map((p, index) => (
            <div key={p.key} className={single ? "space-y-2" : "space-y-2 rounded-md border p-2"}>
              {single ? (
                <div className="space-y-1">
                  <Label>Payment</Label>
                  <div role="group" aria-label="Payment method" className="grid grid-cols-2 gap-2">
                    {modes.map((m) => (
                      <Button
                        key={m.id}
                        type="button"
                        variant={m.id === p.mode?.id ? "default" : "outline"}
                        aria-pressed={m.id === p.mode?.id}
                        className="h-11"
                        onClick={() => setPart(p.key, { modeId: m.id })}
                      >
                        {m.name}
                      </Button>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="flex gap-2">
                  <Select
                    aria-label={`Method of payment ${index + 1}`}
                    value={p.mode?.id ?? ""}
                    onChange={(e) => setPart(p.key, { modeId: e.target.value })}
                  >
                    {modes.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name}
                      </option>
                    ))}
                  </Select>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Remove payment ${index + 1}`}
                    onClick={() => setParts((all) => all.filter((x) => x.key !== p.key))}
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </div>
              )}
              {(!single || later) && (
                <div className="space-y-1">
                  <Label htmlFor={`amount-${p.key}`}>{later ? "Paid now" : "Amount"}</Label>
                  <Input
                    id={`amount-${p.key}`}
                    inputMode="decimal"
                    placeholder={
                      later ? "0" : blanks === 1 && p.blank && rest > 0n ? fromScaled(rest, 2) : ""
                    }
                    value={p.amount}
                    onChange={(e) => setPart(p.key, { amount: e.target.value })}
                  />
                </div>
              )}
              {p.mode && p.mode.kind !== "cash" && !(later && p.blank) && (
                <div className="space-y-1">
                  <Label htmlFor={`trx-${p.key}`}>
                    Transaction ID{p.mode.requires_reference ? " *" : ""}
                  </Label>
                  <Input
                    id={`trx-${p.key}`}
                    maxLength={64}
                    value={p.reference}
                    onChange={(e) => setPart(p.key, { reference: e.target.value })}
                  />
                </div>
              )}
            </div>
          ))}
          {parts.length < 10 && modes.length > 1 && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="w-full"
              onClick={() => setParts((all) => [...all, newPart()])}
            >
              <Plus className="mr-1 h-4 w-4" /> {single ? "Split payment" : "Add a payment"}
            </Button>
          )}
        </div>

        {customerId !== "" ? (
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={payLater}
              onChange={(e) => setPayLater(e.target.checked)}
            />
            The customer pays the rest later
          </label>
        ) : (
          <p className="text-xs text-muted-foreground">
            To let a customer pay later, choose the customer first.
          </p>
        )}
        {due > 0n && <Row label="Due" value={money(due)} strong />}

        {cashAmount > 0n && (
          <div className="space-y-1">
            <Label htmlFor="cash-received">Cash received</Label>
            <Input
              id="cash-received"
              inputMode="decimal"
              placeholder={fromScaled(cashAmount, 2)}
              value={received}
              onChange={(e) => setReceived(e.target.value)}
            />
            {change !== null && change >= 0n && <Row label="Change" value={money(change)} strong />}
          </div>
        )}
      </div>

      {discountWrong && <Alert variant="destructive">Check the discount on the bill.</Alert>}
      {problem && <Alert variant="destructive">{problem}</Alert>}
      {error instanceof ApiError ? (
        <SaleError
          error={error}
          pending={priceQuery.isFetching}
          onApprove={(reason) => setOverride({ reason, for: base })}
        />
      ) : (
        error && <Alert variant="destructive">{errorText(error)}</Alert>
      )}
      {ready && needs.length > 0 && (
        <Alert variant={given ? "default" : "warning"}>
          {given ? (
            <p>Approved by {given.approved_by_name}.</p>
          ) : (
            <>
              <p className="font-medium">A manager must approve this bill:</p>
              <ul className="list-disc pl-5">
                {needs.map((text) => (
                  <li key={text}>{text}</li>
                ))}
              </ul>
            </>
          )}
        </Alert>
      )}
      {ready && needs.length > 0 && !given ? (
        <Button className="h-12 w-full text-base" onClick={complete}>
          <ShieldCheck className="mr-2 h-5 w-5" /> Ask for approval
        </Button>
      ) : (
        <Button
          className="h-12 w-full text-base"
          disabled={!ready || saleMut.isPending}
          onClick={complete}
        >
          {saleMut.isPending
            ? "Saving…"
            : toPay !== null && toPay > 0n
              ? `Complete sale ${money(toPay)}`
              : "Complete sale"}
        </Button>
      )}
      <p className="hidden text-center text-xs text-muted-foreground lg:block">
        F8 payment, F9 exact cash, Ctrl+Enter complete
      </p>
      {asking && (
        <ApprovalDialog
          needs={needs}
          bill={bill}
          onClose={() => setAsking(false)}
          onApproved={(result) => {
            setApproval({ given: result, for: billKey });
            setAsking(false);
          }}
        />
      )}
    </div>
  );
}

function Row({ label, value, strong }: { label: string; value: string; strong?: boolean }) {
  return (
    <div className={`flex justify-between text-sm ${strong ? "font-semibold" : ""}`}>
      <span>{label}</span>
      <span className="tabular-nums">{value}</span>
    </div>
  );
}

interface ApprovalDialogProps {
  needs: string[];
  bill: Record<string, unknown>;
  onClose: () => void;
  onApproved: (approval: PosApproval) => void;
}

/** A second person types their own password; the cashier stays signed in. */
function ApprovalDialog({ needs, bill, onClose, onApproved }: ApprovalDialogProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const askMut = useMutation<PosApproval, Error>({
    mutationFn: () =>
      connected(
        apiRequest<PosApproval>("/pos/approvals", {
          method: "POST",
          body: JSON.stringify({ ...bill, username: username.trim(), password }),
        })
      ),
    onSuccess: onApproved,
    onError: () => setPassword(""),
  });
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Approve this bill</DialogTitle>
        </DialogHeader>
        <form
          className="space-y-3"
          autoComplete="off"
          onSubmit={(e) => {
            e.preventDefault();
            askMut.mutate();
          }}
        >
          <ul className="list-disc pl-5 text-sm">
            {needs.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
          <p className="text-sm text-muted-foreground">
            A manager or the owner types their own username and password. It counts for this bill
            only.
          </p>
          <div className="space-y-1">
            <Label htmlFor="approver-name">Username</Label>
            <Input
              id="approver-name"
              autoFocus
              autoComplete="off"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="approver-password">Password</Label>
            <Input
              id="approver-password"
              type="password"
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          {askMut.error && <Alert variant="destructive">{askMut.error.message}</Alert>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={!username.trim() || !password || askMut.isPending}>
              {askMut.isPending ? "Checking…" : "Approve"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
