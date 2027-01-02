import { useEffect, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { paisa, usePaymentModes } from "@/features/pos/cashApi";
import { newKey } from "@/features/stock-counts/countApi";
import { useCurrency } from "@/lib/currency";
import { fromScaled } from "@/lib/units";
import type { PaymentMode } from "@/types/api";

/** Mutation key: the cart of the page is locked while a bill is saved. */
export const CHECKOUT = ["pos", "checkout"];

/** Money back that stays with the shop, as credit of the customer. */
export const KEEP_CREDIT = "credit";

/** The value after it stayed the same for a moment. */
export function useSettled(value: string, ms: number): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

interface Part {
  key: string;
  /** "" = cash. */
  modeId: string;
  /** Empty: what is left. */
  amount: string;
  reference: string;
}

const newPart = (): Part => ({ key: newKey(), modeId: "", amount: "", reference: "" });

type Mode = Pick<PaymentMode, "id" | "name" | "requires_reference"> & { kind: string };

interface PaymentOptions {
  /** What the payments must add up to, in paisa; null while it is not known. */
  target: bigint | null;
  /** The customer pays the rest another day. */
  later?: boolean;
  /** Money goes to the customer, so there is no cash received and no change. */
  isRefund?: boolean;
  /** Refund: the customer may keep it as credit. */
  mayKeepCredit?: boolean;
}

/** One or more payments that together are the amount of the bill, or what goes back. */
export function usePayments({ target, later = false, isRefund, mayKeepCredit }: PaymentOptions) {
  const { symbol } = useCurrency();
  const money = (v: bigint) => formatCurrency(fromScaled(v, 2), symbol);
  const saved = usePaymentModes().data ?? [];
  const modes: Mode[] =
    isRefund && mayKeepCredit
      ? [
          ...saved,
          { id: KEEP_CREDIT, name: "Keep as credit", kind: KEEP_CREDIT, requires_reference: false },
        ]
      : saved;
  const [parts, setParts] = useState<Part[]>(() => [newPart()]);
  const [received, setReceived] = useState("");

  const cash = modes.find((m) => m.kind === "cash");
  const entered = parts.map((p) => ({
    ...p,
    mode: modes.find((m) => m.id === p.modeId) ?? cash,
    blank: p.amount.trim() === "",
    value: p.amount.trim() === "" ? 0n : paisa(p.amount),
  }));
  const sum = entered.reduce((total, p) => total + (p.value ?? 0n), 0n);
  const rest = (target ?? 0n) - sum;
  const blanks = entered.filter((p) => p.blank).length;
  const nothing = target === 0n && blanks === entered.length;
  const list = nothing
    ? []
    : entered
        .map((p) => ({ ...p, value: p.blank && !later && blanks === 1 ? rest : (p.value ?? 0n) }))
        .filter((p) => !(later && p.blank));
  const due = later && rest > 0n ? rest : 0n;
  const cashParts = list.filter((p) => p.mode?.kind === "cash");
  const cashAmount = cashParts[0]?.value ?? 0n;
  const receivedAmount = received.trim() ? paisa(received) : null;
  const change = receivedAmount === null ? null : receivedAmount - cashAmount;

  let problem: string | null = null;
  if (target !== null && !nothing) {
    const noId = list.find((p) => p.mode?.requires_reference && !p.reference.trim());
    const what = isRefund ? "amounts" : "payments";
    if (entered.some((p) => p.value === null || (!p.blank && p.value <= 0n)))
      problem = "Check the payment amounts (at most 2 decimals).";
    else if (!later && blanks > 1) problem = "Enter the amount of each payment.";
    else if (rest < 0n) problem = `The ${what} are ${money(-rest)} too much.`;
    else if (!later && blanks === 1 && rest === 0n)
      problem = "Nothing is left for the last payment. Remove it.";
    else if (!later && blanks === 0 && rest > 0n) problem = `${money(rest)} is still missing.`;
    else if (cashParts.length > 1) problem = "Enter the cash as one amount.";
    else if (list.some((p) => !p.mode)) problem = "Choose a payment method.";
    else if (noId) problem = `Enter the transaction ID of the ${noId.mode?.name} payment.`;
    else if (isRefund) problem = null;
    else if (received.trim() && receivedAmount === null) problem = "Check the cash received.";
    else if (change !== null && change < 0n && cashAmount > 0n)
      problem = `The cash is ${money(-change)} short.`;
  }

  return {
    modes,
    entered,
    rest,
    blanks,
    due,
    later,
    isRefund: Boolean(isRefund),
    cashAmount: isRefund ? 0n : cashAmount,
    change,
    problem,
    received,
    setReceived,
    setPart: (key: string, patch: Partial<Part>) =>
      setParts((all) => all.map((p) => (p.key === key ? { ...p, ...patch } : p))),
    addPart: () => setParts((all) => [...all, newPart()]),
    removePart: (key: string) => setParts((all) => all.filter((p) => p.key !== key)),
    reset: () => {
      setParts([newPart()]);
      setReceived("");
    },
    /** Everything in cash, without a note of what was handed over. */
    isExactCash:
      parts.length === 1 &&
      !later &&
      !received.trim() &&
      entered[0].blank &&
      entered[0].mode?.kind === "cash",
    /** For the server; credit that is kept is not a payment. */
    body: list
      .filter((p) => p.mode?.kind !== KEEP_CREDIT)
      .map((p) => ({
        payment_mode_id: p.mode?.id,
        amount: fromScaled(p.value, 2),
        reference: p.reference.trim() || null,
      })),
    kept: list.reduce((total, p) => total + (p.mode?.kind === KEEP_CREDIT ? p.value : 0n), 0n),
    tendered: !isRefund && received.trim() && cashAmount > 0n ? received.trim() : null,
  };
}

export type Payments = ReturnType<typeof usePayments>;
