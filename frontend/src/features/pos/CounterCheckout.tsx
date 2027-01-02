import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { useAuth } from "@/features/auth/useAuth";
import { ApprovalDialog, ApprovalNotice } from "@/features/pos/Approval";
import { errorText, paisa, useCashPost } from "@/features/pos/cashApi";
import { DiscountInput } from "@/features/pos/DiscountInput";
import { badDiscount, discountFields, type Discount } from "@/features/pos/discount";
import { AmountRow, CashReceived, PaymentFields } from "@/features/pos/PaymentFields";
import { CHECKOUT, usePayments, useSettled } from "@/features/pos/payments";
import { useShortcuts } from "@/features/pos/useShortcuts";
import { SaleError } from "@/features/sales/SaleError";
import { connected } from "@/features/stock-counts/countApi";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { minPriceOverride } from "@/lib/prices";
import { fromScaled } from "@/lib/units";
import type { CheckoutOut, CustomerCredit, PosApproval, PricedCart } from "@/types/api";

interface CounterCheckoutProps {
  /** Lines for the server, or null while the cart cannot be sold. */
  lines: Record<string, unknown>[] | null;
  customerId: string;
  locationId: string;
  /** Of the page, because it goes on hold with the lines. */
  billDiscount: Discount;
  onBillDiscount: (discount: Discount) => void;
  onDone: (sale: CheckoutOut) => void;
  /** The server calculated exactly this cart. */
  onPriced: (cart: PricedCart) => void;
}

/** Discount, payments and approval of a counter sale. The server calculates the bill. */
export function CounterCheckout({
  lines,
  customerId,
  locationId,
  billDiscount,
  onBillDiscount,
  onDone,
  onPriced,
}: CounterCheckoutProps) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const post = useCashPost();
  const money = (v: string | bigint) =>
    formatCurrency(typeof v === "bigint" ? fromScaled(v, 2) : v, symbol);

  const [payLater, setPayLater] = useState(false);
  const [useCredit, setUseCredit] = useState(false);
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
  useEffect(() => {
    if (priced) onPriced(priced);
  }, [priced, onPriced]);

  // -------------------------------------------------------------------- the payments
  const creditQuery = useQuery({
    queryKey: ["pos", "credit", customerId],
    queryFn: () =>
      connected(apiRequest<CustomerCredit>(`/pos/customers/${customerId}/credit`)),
    enabled: customerId !== "",
  });
  const available = customerId ? (paisa(creditQuery.data?.available ?? "0") ?? 0n) : 0n;
  const credit = !useCredit || toPay === null ? 0n : available < toPay ? available : toPay;
  const later = payLater && customerId !== "";
  const pay = usePayments({ target: toPay === null ? null : toPay - credit, later });
  const { due } = pay;
  const problem = toPay !== null && toPay <= 0n ? "The bill must be more than zero." : pay.problem;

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
        credit_amount: fromScaled(credit, 2),
        payments: pay.body,
        cash_tendered: pay.tendered,
        approval_id: needs.length > 0 ? given?.id : null,
      }),
    onSuccess: (sale) => {
      for (const key of ["items", "sales", "accounting", "banking", "cash"]) {
        queryClient.invalidateQueries({ queryKey: [key] });
      }
      queryClient.invalidateQueries({ queryKey: ["pos", "credit"] });
      onDone(sale);
    },
    onError: (error) => {
      if (!(error instanceof ApiError)) return;
      if (error.code === "approval_required") setApproval(null);
      for (const key of ["price", "credit"]) {
        queryClient.invalidateQueries({ queryKey: ["pos", key] });
      }
    },
  });
  const error = priceQuery.isError && canPrice ? priceQuery.error : saleMut.error;

  const complete = () => {
    if (!ready || saleMut.isPending) return;
    if (needs.length > 0 && !given) setAsking(true);
    else saleMut.mutate();
  };
  const payExactCash = () => {
    if (pay.isExactCash && !useCredit) return complete();
    // Something else was entered: show the change first, the next press completes the sale.
    pay.reset();
    setPayLater(false);
    setUseCredit(false);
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
        {shown && Number(shown.subtotal) > Number(shown.to_pay) && (
          <>
            <AmountRow label="Goods" value={money(shown.subtotal)} />
            {Number(shown.offer_discount) > 0 && (
              <AmountRow label="Offers" value={`-${money(shown.offer_discount)}`} />
            )}
            {Number(shown.line_discount) > 0 && (
              <AmountRow label="Discount on products" value={`-${money(shown.line_discount)}`} />
            )}
            {Number(shown.bill_discount) > 0 && (
              <AmountRow label="Discount on the bill" value={`-${money(shown.bill_discount)}`} />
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
        {available > 0n && (
          <label className="flex cursor-pointer items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={useCredit}
              onChange={(e) => setUseCredit(e.target.checked)}
            />
            Use the credit of this customer ({money(available)})
          </label>
        )}
        {credit > 0n && (
          <>
            <AmountRow label="Paid with credit" value={`-${money(credit)}`} />
            <AmountRow label="Left to pay" value={money((toPay ?? 0n) - credit)} strong />
          </>
        )}
        {(toPay === null || toPay <= 0n || credit < toPay) && <PaymentFields pay={pay} />}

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
        {due > 0n && <AmountRow label="Due" value={money(due)} strong />}

        <CashReceived pay={pay} />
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
      {ready && <ApprovalNotice needs={needs} given={given} what="this bill" />}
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
          what="this bill"
          needs={needs}
          path="/pos/approvals"
          body={bill}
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
