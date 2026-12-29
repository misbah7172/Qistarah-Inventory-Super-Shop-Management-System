import { formatNumber } from "@/components/common/StockStatusBadge";
import type { ItemUnit, UnitEntry } from "@/types/api";

/**
 * Pack units (carton, dozen). API quantities and prices are per base unit; a line typed in a
 * pack also has `entry` with what was typed. Send either `entry` or the base fields, and never
 * rebuild line money from base quantity x base price: the price of one piece is rounded.
 */

/** Pack unit of a form line; null is the item's base unit. */
export type LineUnit = Pick<UnitEntry, "unit_code" | "unit_factor"> | null;

/** One value per unit and factor: a draft keeps "carton of 12" after the item changes to 10. */
export function unitKey(unit: LineUnit): string {
  return unit ? `${unit.unit_code}|${Number(unit.unit_factor)}` : "";
}

export function toLineUnit(unit: ItemUnit): LineUnit {
  return { unit_code: unit.unit_code, unit_factor: unit.factor_to_base };
}

export function entryUnit(entry: UnitEntry | null | undefined): LineUnit {
  return entry ? { unit_code: entry.unit_code, unit_factor: entry.unit_factor } : null;
}

/** Units to offer: the item's active packs and the line's own unit when that is older. */
export function unitOptions(units: ItemUnit[] | undefined, current: LineUnit): LineUnit[] {
  const options = (units ?? []).filter((u) => u.is_active).map(toLineUnit);
  if (current && !options.some((o) => unitKey(o) === unitKey(current))) options.push(current);
  return options;
}

export function defaultUnit(units: ItemUnit[] | undefined, use: "buy" | "sell"): LineUnit {
  const found = (units ?? []).find(
    (u) => u.is_active && (use === "buy" ? u.is_purchase_default : u.is_sale_default)
  );
  return found ? toLineUnit(found) : null;
}

/** "1.5" with 4 places -> 15000n; null when it is not a plain number or has more decimals. */
export function toScaled(value: string, places: number): bigint | null {
  const match = /^(\d*)(?:\.(\d*?)0*)?$/.exec(value.trim());
  if (!match || !(match[1] || match[2]) || (match[2] ?? "").length > places) return null;
  return BigInt(match[1] + (match[2] ?? "").padEnd(places, "0"));
}

/** 15000n with 4 places -> "1.5". */
export function fromScaled(value: bigint, places: number): string {
  const digits = value.toString().padStart(places + 1, "0");
  const rest = digits.slice(-places).replace(/0+$/, "");
  return digits.slice(0, -places) + (rest && `.${rest}`);
}

const round4 = (n: number) => Math.round((n + Number.EPSILON) * 10_000) / 10_000;

/** A calculated quantity for a field or request: 10.1 + 0.2 is 10.3, the server takes 4 decimals. */
export const quantityText = (n: number): string => String(round4(n));

export function baseQuantity(quantity: string | number, unit: LineUnit): number {
  return round4((Number(quantity) || 0) * (unit ? Number(unit.unit_factor) : 1));
}

/** Quantity one up or down; null when nothing would be left. */
export function stepQuantity(quantity: string, step: 1n | -1n): string | null {
  const next = (toScaled(quantity || "0", 4) ?? 0n) + step * 10_000n;
  return next > 0n ? fromScaled(next, 4) : null;
}

/** Base quantity in `unit`, or null when that needs more than 4 decimals. */
export function quantityInUnit(base: string | number, unit: LineUnit): string | null {
  if (!unit) return formatNumber(base);
  const quantity = round4(Number(base) / Number(unit.unit_factor));
  return baseQuantity(quantity, unit) === round4(Number(base)) ? formatNumber(quantity) : null;
}

/**
 * Price for `to` from a price for `from`. The price of a piece has 4 decimals (1,000.00 / 12 =
 * 83.3333), so a carton price is taken to the cent when that is within the rounding.
 */
export function priceInUnit(price: string | null, from: LineUnit, to: LineUnit): string {
  if (!price || unitKey(from) === unitKey(to)) return price ?? "";
  const ratio = (to ? Number(to.unit_factor) : 1) / (from ? Number(from.unit_factor) : 1);
  const exact = Number(price) * ratio;
  if (!Number.isFinite(exact)) return price;
  const cents = Math.round(exact * 100) / 100;
  return ratio > 1 && Math.abs(exact - cents) <= 0.00005 * ratio + 1e-9
    ? cents.toFixed(2)
    : String(round4(exact));
}

/**
 * Request fields of a line: `entry` for a pack unit, else the base fields. Without `price` the
 * line has no price field. `basePrice` is the base field's name when it differs.
 */
export function lineFields(
  line: { unit: LineUnit; quantity: string; price?: string | null },
  names: { quantity: string; price: "unit_price" | "unit_cost"; basePrice?: string }
): Record<string, unknown> {
  const { unit, quantity, price } = line;
  if (unit) {
    return {
      entry: { ...unit, quantity, ...(price === undefined ? {} : { [names.price]: price }) },
    };
  }
  return {
    [names.quantity]: quantity,
    ...(price === undefined ? {} : { [names.basePrice ?? names.price]: price }),
  };
}

/** "2 carton (24 pcs)", or "24" for a line in the base unit ("24 pcs" with `showBase`). */
export function formatQuantity(
  base: string | number,
  baseUnit: string | null | undefined,
  entry: UnitEntry | null | undefined,
  showBase = false
): string {
  const pieces = `${formatNumber(base)} ${baseUnit ?? ""}`.trim();
  if (entry) return `${formatNumber(entry.quantity)} ${entry.unit_code} (${pieces})`;
  return showBase ? pieces : formatNumber(base);
}

/** Price as typed: per carton for a carton line. */
export function typedPrice(
  basePrice: string | null,
  entry: UnitEntry | null | undefined
): string | null {
  if (!entry) return basePrice;
  return entry.unit_price ?? entry.unit_cost ?? null;
}

/** Most that fits in `base` units, for +/- buttons: whole packs when it does not divide. */
export function maxInUnit(base: string | number, unit: LineUnit): number {
  const exact = quantityInUnit(base, unit);
  return exact === null
    ? Math.floor(Number(base) / Number(unit?.unit_factor ?? 1))
    : Number(exact);
}
