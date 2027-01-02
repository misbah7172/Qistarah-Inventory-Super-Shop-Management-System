import { toScaled } from "@/lib/units";

export interface Discount {
  value: string;
  kind: "percent" | "amount";
}

export const NO_DISCOUNT: Discount = { value: "", kind: "percent" };

export function badDiscount({ value, kind }: Discount): boolean {
  if (!value.trim()) return false;
  const number = toScaled(value, 2);
  return number === null || (kind === "percent" && number > 10_000n);
}

/** `discount_percent` or `discount_amount` for the server, with the given start of the name. */
export function discountFields({ value, kind }: Discount, prefix: string): Record<string, string> {
  const number = value.trim();
  return number && Number(number) > 0 ? { [`${prefix}${kind}`]: number } : {};
}
