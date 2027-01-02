import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";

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
import type { ReturnPick } from "@/features/pos/returns";
import { useShortcuts } from "@/features/pos/useShortcuts";
import { SaleError } from "@/features/sales/SaleError";
import { connected } from "@/features/stock-counts/countApi";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { minPriceOverride } from "@/lib/prices";
import { fromScaled } from "@/lib/units";
import type { CounterReturnOut, PosApproval, PricedCart, PricedReturn } from "@/types/api";

interface ReturnCheckoutProps {
  pick: ReturnPick;
  /** New goods: null while they cannot be sold, empty when the customer only brings goods back. */
  lines: Record<string, unknown>[] | null;
  locationId: string;
  billDiscount: Discount;
  onBillDiscount: (discount: Discount) => void;
  onChangeGoods: () => void;
  onStop: () => void;
  onDone: (done: CounterReturnOut) => void;
  /** The server calculated exactly this cart of new goods. */
  onPriced: (cart: PricedCart) => void;
}

/** Goods that come back, with or without new ones, and the difference in money. */
export function ReturnCheckout({
  pick,
  lines,
  locationId,
  billDiscount,
  onBillDiscount,
  onChangeGoods,
  onStop,
  onDone,
  onPriced,
}: ReturnCheckoutProps) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const post = useCashPost();
  const money = (v: string | bigint) =>
    formatCurrency(typeof v === "bigint" ? fromScaled(v, 2) : v, symbol);
  const isExchange = lines === null || lines.length > 0;

  const [payLater, setPayLater] = useState(false);
  const [override, setOverride] = useState<{ reason: string; for: string } | null>(null);
  const [approval, setApproval] = useState<{ given: PosApproval; for: string } | null>(null);
  const [asking, setAsking] = useState(false);

  // ------------------------------------------------------------------------ the amounts
  const discountWrong = isExchange && badDiscount(billDiscount);
  const cart = {
    location_id: locationId || null,
    lines: lines ?? [],
    ...discountFields(billDiscount, "bill_discount_"),
  };
  const base = JSON.stringify(cart);
  const body = {
    invoice_id: pick.bill.invoice.id,
    lines: pick.lines,
    new_bill: isExchange
      ? { ...cart, ...minPriceOverride(override?.for === base ? override.reason : undefined) }
      : null,
  };
  const request = JSON.stringify(body);
  const settled = useSettled(request, 250);
  const canPrice = lines !== null && !discountWrong && settled === request;
  const priceQuery = useQuery({
    queryKey: ["pos", "price-return", settled],
    queryFn: () =>
      connected(
        apiRequest<PricedReturn>("/pos/returns/price", { method: "POST", body: settled })
      ),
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
  const toGive = priced ? paisa(priced.to_give_back) : null;
  const newBill = priced?.new_bill;
  useEffect(() => {
    if (newBill) onPriced(newBill);
  }, [newBill, onPriced]);

  // ----------------------------------------------------------------------- the money
  const later = payLater && (priced?.may_keep_credit ?? false) && (toPay ?? 0n) > 0n;
  const pay = usePayments({ target: toPay, later });
  const give = usePayments({
    target: toGive,
    isRefund: true,
    mayKeepCredit: priced?.may_keep_credit,
  });
  const { due } = pay;
  const problem = (toPay ?? 0n) > 0n ? pay.problem : (toGive ?? 0n) > 0n ? give.problem : null;
  const ready = priced !== undefined && problem === null;

  // -------------------------------------------------------------------- the approval
  const needs = [
    ...(priced?.needs_approval ?? []).map((n) => n.message),
    ...(due > 0n && !hasPermission("pos:approve") ? [`${money(due)} is paid later`] : []),
  ];
  const bill = { ...body, due_amount: fromScaled(due, 2) };
  // The value of the goods counts too: another person may change the old bill meanwhile.
  const billKey = JSON.stringify([bill, priced?.goods, priced?.settles_due]);
  const given = approval?.for === billKey ? approval.given : null;

  const saveMut = useMutation<CounterReturnOut, Error>({
    mutationKey: CHECKOUT,
    mutationFn: () =>
      post<CounterReturnOut>("/pos/returns", {
        ...bill,
        reason: pick.reason,
        refunds: (toGive ?? 0n) > 0n ? give.body : [],
        keep_credit: fromScaled((toGive ?? 0n) > 0n ? give.kept : 0n, 2),
        payments: (toPay ?? 0n) > 0n ? pay.body : [],
        cash_tendered: (toPay ?? 0n) > 0n ? pay.tendered : null,
        approval_id: needs.length > 0 ? given?.id : null,
      }),
    onSuccess: (done) => {
      for (const key of ["items", "sales", "accounting", "banking", "cash"]) {
        queryClient.invalidateQueries({ queryKey: [key] });
      }
      queryClient.invalidateQueries({ queryKey: ["pos", "credit"] });
      onDone(done);
    },
    onError: (error) => {
      if (!(error instanceof ApiError)) return;
      if (error.code === "approval_required") setApproval(null);
      queryClient.invalidateQueries({ queryKey: ["pos", "price-return"] });
    },
  });
  const error = priceQuery.isError && canPrice ? priceQuery.error : saveMut.error;

  const complete = () => {
    if (!ready || saveMut.isPending) return;
    if (needs.length > 0 && !given) setAsking(true);
    else saveMut.mutate();
  };
  useShortcuts({ "Ctrl+Enter": complete });

  const values = new Map(shown?.lines.map((l) => [l.sales_invoice_line_id, l.amount]));
  const lostOffers = [...new Set(shown?.lines.flatMap((l) => l.lost_offer ?? []))];
  const label =
    toPay !== null && toPay > 0n
      ? `Complete exchange, ${money(toPay)} to pay`
      : toGive !== null && toGive > give.kept
        ? `Give back ${money(toGive - give.kept)}`
        : "Complete";
  return (
    <div className="space-y-3">
      <section aria-label="Goods that come back" className="space-y-2 rounded-md border p-3">
        <p className="text-sm font-medium">Comes back from {pick.bill.invoice.invoice_number}</p>
        <ul className="space-y-1 text-sm">
          {pick.goods.map((g) => (
            <li key={g.lineId} className="flex justify-between gap-2">
              <span className="min-w-0">
                {g.name}, {g.quantity}
                {!g.isGood && <span className="text-destructive"> (not for sale)</span>}
              </span>
              <span className="shrink-0 tabular-nums">
                {values.has(g.lineId) ? money(values.get(g.lineId) ?? "0") : "…"}
              </span>
            </li>
          ))}
        </ul>
        {lostOffers.length > 0 && (
          <p className="text-sm text-muted-foreground">
            Sold with the offer {lostOffers.map((name) => `"${name}"`).join(", ")}. The goods the
            customer keeps do not earn it in full any more, so less money goes back. To swap goods,
            take all of them back and add the new ones to the cart.
          </p>
        )}
        <div className="flex gap-2">
          <Button type="button" size="sm" variant="outline" onClick={onChangeGoods}>
            Change
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={onStop}>
            Stop the return
          </Button>
        </div>
      </section>
      {!isExchange && (
        <p className="text-sm text-muted-foreground">
          For an exchange, add the new goods to the cart. Only the difference is paid.
        </p>
      )}
      {isExchange && (
        <div className="space-y-1">
          <Label htmlFor="bill-discount">Discount on the new goods</Label>
          <DiscountInput
            id="bill-discount"
            label="Discount on the new goods"
            value={billDiscount}
            onChange={onBillDiscount}
          />
        </div>
      )}

      <div
        className={`space-y-1 rounded-md bg-muted p-3 text-sm ${priced || !shown ? "" : "opacity-60"}`}
      >
        {Number(shown?.new_bill?.offer_discount) > 0 && (
          <AmountRow label="Saved with offers" value={money(shown?.new_bill?.offer_discount ?? "0")} />
        )}
        {shown?.new_bill && <AmountRow label="New goods" value={money(shown.new_bill.to_pay)} />}
        {shown && <AmountRow label="Goods back" value={`-${money(shown.goods)}`} />}
        {shown && Number(shown.settles_due) > 0 && (
          <AmountRow label="Taken off what was still owed" value={money(shown.settles_due)} />
        )}
        <div className="flex justify-between gap-2 text-lg font-semibold">
          <span>{Number(shown?.to_pay) > 0 ? "To pay" : "To give back"}</span>
          <span className="tabular-nums" data-testid="difference">
            {money(
              Number(shown?.to_pay) > 0 ? (shown?.to_pay ?? "0") : (shown?.to_give_back ?? "0")
            )}
          </span>
        </div>
      </div>

      {(toGive ?? 0n) > 0n && <PaymentFields pay={give} />}
      {(toPay ?? 0n) > 0n && (
        <div className="space-y-3">
          <PaymentFields pay={pay} />
          {priced?.may_keep_credit && (
            <label className="flex cursor-pointer items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={payLater}
                onChange={(e) => setPayLater(e.target.checked)}
              />
              The customer pays the rest later
            </label>
          )}
          {due > 0n && <AmountRow label="Due" value={money(due)} strong />}
          <CashReceived pay={pay} />
        </div>
      )}

      {discountWrong && <Alert variant="destructive">Check the discount.</Alert>}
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
      {ready && <ApprovalNotice needs={needs} given={given} what="this return" />}
      {ready && needs.length > 0 && !given ? (
        <Button className="h-12 w-full text-base" onClick={complete}>
          <ShieldCheck className="mr-2 h-5 w-5" /> Ask for approval
        </Button>
      ) : (
        <Button
          className="h-12 w-full text-base"
          disabled={!ready || saveMut.isPending}
          onClick={complete}
        >
          {saveMut.isPending ? "Saving…" : label}
        </Button>
      )}
      {asking && (
        <ApprovalDialog
          what="this return"
          needs={needs}
          path="/pos/returns/approvals"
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
