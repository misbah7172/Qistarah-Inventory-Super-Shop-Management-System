import { trimDecimal } from "@/lib/prices";
import { toScaled } from "@/lib/units";
import type { Offer, OfferRule } from "@/types/api";

export const MANAGE = "promotions:manage";

export const KINDS: { kind: OfferRule["kind"]; label: string; help: string }[] = [
  { kind: "percent", label: "Percentage off", help: "Every piece gets this percentage off." },
  {
    kind: "buy_get",
    label: "Buy some, get some free",
    help: "Counts pieces of the same product. The cheapest pieces are free.",
  },
  {
    kind: "slab",
    label: "More pieces, more discount",
    help: "The percentage counts for all pieces of the product on the bill.",
  },
  {
    kind: "fixed_price",
    label: "Special price",
    help: "The price of one piece. Goods that cost less already keep their price.",
  },
];

/** "Buy 1, get 1 free" and so on. `money` writes an amount with its currency. */
export function ruleText(rule: OfferRule, money: (value: string) => string): string {
  switch (rule.kind) {
    case "percent":
      return `${trimDecimal(rule.percent)}% off`;
    case "fixed_price":
      return `${money(rule.price)} each`;
    case "buy_get":
      return `Buy ${rule.buy}, get ${rule.free} free`;
    case "slab":
      return rule.steps
        .map((s) => `${trimDecimal(s.percent)}% from ${trimDecimal(s.from_quantity)}`)
        .join(", ");
  }
}

/** What is typed in the form; every value as text. */
export interface RuleDraft {
  kind: OfferRule["kind"];
  percent: string;
  price: string;
  buy: string;
  free: string;
  steps: { from_quantity: string; percent: string }[];
}

export function ruleDraft(rule?: OfferRule): RuleDraft {
  const empty: RuleDraft = {
    kind: rule?.kind ?? "percent",
    percent: "",
    price: "",
    buy: "1",
    free: "1",
    steps: [{ from_quantity: "", percent: "" }],
  };
  switch (rule?.kind) {
    case "percent":
      return { ...empty, percent: trimDecimal(rule.percent) };
    case "fixed_price":
      return { ...empty, price: trimDecimal(rule.price) };
    case "buy_get":
      return { ...empty, buy: String(rule.buy), free: String(rule.free) };
    case "slab":
      return {
        ...empty,
        steps: rule.steps.map((s) => ({
          from_quantity: trimDecimal(s.from_quantity),
          percent: trimDecimal(s.percent),
        })),
      };
    default:
      return empty;
  }
}

const isPercent = (value: string) => {
  const number = toScaled(value, 2);
  return number !== null && number > 0n && number < 10_000n;
};
const isCount = (value: string) => /^[1-9]\d{0,2}$/.test(value.trim());

/** The rule for the server, or what is still wrong. */
export function readRule(draft: RuleDraft): OfferRule | string {
  switch (draft.kind) {
    case "percent":
      return isPercent(draft.percent)
        ? { kind: "percent", percent: draft.percent.trim() }
        : "Enter a percentage between 0 and 100.";
    case "fixed_price": {
      const price = toScaled(draft.price, 2);
      return price !== null && price > 0n
        ? { kind: "fixed_price", price: draft.price.trim() }
        : "Enter the special price.";
    }
    case "buy_get":
      return isCount(draft.buy) && isCount(draft.free)
        ? { kind: "buy_get", buy: Number(draft.buy), free: Number(draft.free) }
        : "Enter how many pieces to buy and how many are free.";
    case "slab": {
      let last = { quantity: 0n, percent: 0n };
      for (const step of draft.steps) {
        const next = {
          quantity: toScaled(step.from_quantity, 4) ?? 0n,
          percent: toScaled(step.percent, 2) ?? 0n,
        };
        if (next.quantity <= 0n || !isPercent(step.percent)) {
          return "Enter a quantity and a percentage for every step.";
        }
        if (next.quantity <= last.quantity || next.percent <= last.percent) {
          return "Every step needs a larger quantity and a higher percentage than the one before.";
        }
        last = next;
      }
      return {
        kind: "slab",
        steps: draft.steps.map((s) => ({
          from_quantity: s.from_quantity.trim(),
          percent: s.percent.trim(),
        })),
      };
    }
  }
}

export const STATUS: Record<
  Offer["status"],
  { label: string; variant: "success" | "default" | "secondary" | "warning" }
> = {
  running: { label: "Running", variant: "success" },
  planned: { label: "Planned", variant: "default" },
  ended: { label: "Ended", variant: "secondary" },
  stopped: { label: "Stopped", variant: "warning" },
};
