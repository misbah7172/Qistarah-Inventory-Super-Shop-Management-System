import { Minus, Plus, Trash2 } from "lucide-react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { ItemQuickAddSelect } from "@/components/common/QuickAddEntity";
import { UnitPicker } from "@/components/common/UnitPicker";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useCurrency } from "@/lib/currency";
import {
  defaultUnit,
  entryUnit,
  lineFields,
  priceInUnit,
  typedPrice,
  type LineUnit,
} from "@/lib/units";
import { partPackMinimum, trimDecimal, type ListPrices } from "@/lib/prices";
import type {
  InventoryItem,
  ItemWithStock,
  QuotationLineOut,
  ResolvedPrice,
} from "@/types/api";

export interface SalesDraftLine {
  key: string;
  item_id: string;
  description: string;
  /** Quantity and price in `unit`. */
  quantity: string;
  /** Null: the price list decides (see `withListPrices`). */
  unit_price: string | null;
  unit: LineUnit;
  discount_percent: string;
  serials_csv: string;
}

type SaleItem = Pick<InventoryItem, "id" | "sku" | "name" | "units">;

/** Default unit of an item on a sales line, at the list price. */
function saleUnitAndPrice(
  item: SaleItem | undefined
): Pick<SalesDraftLine, "unit" | "unit_price"> {
  return { unit: defaultUnit(item?.units, "sell"), unit_price: null };
}

/** Lines with the list price filled in where nobody typed one; still null without one. */
export function withListPrices(lines: SalesDraftLine[], prices: ListPrices): SalesDraftLine[] {
  return lines.map((ln) =>
    ln.unit_price === null
      ? { ...ln, unit_price: trimDecimal(prices.find(ln.item_id, ln.unit)?.price) || null }
      : ln
  );
}

export function hasMissingPrice(lines: SalesDraftLine[]): boolean {
  return lines.some((ln) => !ln.unit_price?.trim());
}

export function newSalesLine(key: string, item: SaleItem | undefined): SalesDraftLine {
  return {
    key,
    item_id: item?.id ?? "",
    description: item ? `${item.sku} - ${item.name}` : "",
    quantity: "1",
    ...saleUnitAndPrice(item),
    discount_percent: "0",
    serials_csv: "",
  };
}

/** A saved line for editing, in the unit it was typed in. */
export function savedSalesLine(ln: QuotationLineOut): SalesDraftLine {
  return {
    key: ln.id,
    item_id: ln.item_id,
    description: ln.description,
    quantity: ln.entry?.quantity ?? ln.quantity,
    unit_price: typedPrice(ln.unit_price, ln.entry) ?? ln.unit_price,
    unit: entryUnit(ln.entry),
    discount_percent: ln.discount_percent,
    serials_csv: "",
  };
}

/** Request body of a line, without serial numbers. */
export function salesLineBody(ln: SalesDraftLine): Record<string, unknown> {
  return {
    item_id: ln.item_id,
    description: ln.description.trim() || null,
    ...lineFields(
      { unit: ln.unit, quantity: ln.quantity, price: ln.unit_price?.trim() || undefined },
      { quantity: "quantity", price: "unit_price" }
    ),
    discount_percent: ln.discount_percent || "0",
  };
}

interface SalesLineEditorProps {
  lines: SalesDraftLine[];
  prices: ListPrices;
  items: ItemWithStock[];
  showSerials?: boolean;
  onChange: (next: SalesDraftLine[]) => void;
}

export function computeDraftLineTotals(ln: SalesDraftLine) {
  const qty = Math.max(0, Number(ln.quantity) || 0);
  const price = Math.max(0, Number(ln.unit_price) || 0);
  const discPct = Math.min(100, Math.max(0, Number(ln.discount_percent) || 0));
  const sub = qty * price;
  const disc = (sub * discPct) / 100;
  return { sub, disc, net: Math.max(0, sub - disc) };
}

interface ListPriceHintProps {
  listed: ResolvedPrice | undefined;
  price: string | null;
  /** Quantity in the unit of the line. */
  quantity: string;
  typed: boolean;
  symbol: string;
  onUse: () => void;
}

/** Below a price input: where the price comes from, or a way back to the list price. */
export function ListPriceHint({
  listed,
  price,
  quantity,
  typed,
  symbol,
  onUse,
}: ListPriceHintProps) {
  if (!listed) return null;
  const partMinimum = partPackMinimum(listed, quantity);
  const differs = typed && listed.price !== null && Number(price) !== Number(listed.price);
  return (
    <div className="mt-0.5 space-y-0.5 text-right text-[11px] text-muted-foreground">
      {differs && (
        <button type="button" className="underline hover:text-foreground" onClick={onUse}>
          List price {formatCurrency(listed.price, symbol)}
        </button>
      )}
      {!typed && listed.price === null && <div>No selling price</div>}
      {!typed && listed.price !== null && listed.calculated && <div>Calculated</div>}
      {partMinimum !== null ? (
        <div>
          Min. {formatCurrency(partMinimum, symbol)} for {trimDecimal(quantity)} {listed.unit_code}
        </div>
      ) : (
        listed.min_price !== null && <div>Min. {formatCurrency(listed.min_price, symbol)}</div>
      )}
    </div>
  );
}

export function SalesLineEditor({
  lines: draftLines,
  prices,
  items,
  showSerials = false,
  onChange,
}: SalesLineEditorProps) {
  const { symbol } = useCurrency();
  const lines = withListPrices(draftLines, prices);

  const updateLine = (idx: number, patch: Partial<SalesDraftLine>) => {
    onChange(draftLines.map((ln, i) => (i === idx ? { ...ln, ...patch } : ln)));
  };

  const stepQty = (idx: number, delta: number) => {
    const cur = Number(lines[idx]?.quantity) || 0;
    const next = Math.max(1, cur + delta);
    updateLine(idx, { quantity: String(next) });
  };

  const addLine = () => {
    onChange([...draftLines, newSalesLine(`line-${Date.now()}-${lines.length}`, items[0])]);
  };

  const removeLine = (idx: number) => {
    if (lines.length <= 1) return;
    onChange(draftLines.filter((_, i) => i !== idx));
  };

  const totals = lines.reduce(
    (acc, ln) => {
      const t = computeDraftLineTotals(ln);
      return {
        sub: acc.sub + t.sub,
        disc: acc.disc + t.disc,
        net: acc.net + t.net,
      };
    },
    { sub: 0, disc: 0, net: 0 }
  );

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-end">
        <Button type="button" size="sm" variant="outline" onClick={addLine}>
          <Plus className="h-3.5 w-3.5" />
          Add Line
        </Button>
      </div>

      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Product / Service</TableHead>
            <TableHead className="w-36 text-center">Qty (- / +)</TableHead>
            <TableHead className="w-36 text-right">Rate ({symbol}, incl. VAT)</TableHead>
            <TableHead className="w-24 text-right">Disc % (-)</TableHead>
            <TableHead className="w-28 text-right">Amount</TableHead>
            <TableHead className="w-10" />
          </TableRow>
        </TableHeader>
        <TableBody>
          {lines.map((ln, idx) => {
            const selectedItem = items.find((i) => i.id === ln.item_id);
            const t = computeDraftLineTotals(ln);
            const typed = draftLines[idx].unit_price !== null;
            const listed = prices.find(ln.item_id, ln.unit);
            return (
              <TableRow key={ln.key}>
                <TableCell className="space-y-1.5">
                  <ItemQuickAddSelect
                    value={ln.item_id}
                    onChange={(v, created) => {
                      const picked = created ?? items.find((it) => it.id === v);
                      updateLine(idx, {
                        item_id: v,
                        description: picked ? `${picked.sku} - ${picked.name}` : ln.description,
                        ...saleUnitAndPrice(picked),
                      });
                    }}
                  >
                    <option value="">Select product or service...</option>
                    {items.map((it) => (
                      <option key={it.id} value={it.id}>
                        {it.sku} — {it.name}
                        {it.item_type === "service"
                          ? " [Service]"
                          : ` (Avail: ${Number(it.total_available)})`}
                      </option>
                    ))}
                  </ItemQuickAddSelect>
                  <Input
                    className="h-7 text-xs"
                    placeholder="Line description..."
                    value={ln.description}
                    onChange={(e) => updateLine(idx, { description: e.target.value })}
                  />
                  {showSerials && selectedItem?.is_serialized && (
                    <div className="flex items-center gap-2">
                      <Badge variant="outline" className="shrink-0 text-[10px]">
                        Serialized
                      </Badge>
                      <Input
                        className="h-7 font-mono text-xs"
                        placeholder="Enter comma-separated serial #s (auto-picks FIFO if blank)"
                        value={ln.serials_csv}
                        onChange={(e) => updateLine(idx, { serials_csv: e.target.value })}
                      />
                    </div>
                  )}
                </TableCell>
                <TableCell>
                  <div className="flex items-center justify-center gap-1">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-8 w-8 px-0"
                      onClick={() => stepQty(idx, -1)}
                      title="Decrease quantity"
                    >
                      <Minus className="h-3.5 w-3.5" />
                    </Button>
                    <Input
                      type="number"
                      min="0.0001"
                      step="any"
                      className="h-8 w-16 px-1 text-center font-mono text-xs"
                      value={ln.quantity}
                      onChange={(e) => updateLine(idx, { quantity: e.target.value })}
                    />
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-8 w-8 px-0"
                      onClick={() => stepQty(idx, 1)}
                      title="Increase quantity"
                    >
                      <Plus className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                  <UnitPicker
                    units={selectedItem?.units}
                    baseUnit={selectedItem?.unit_of_measure ?? "base unit"}
                    value={ln.unit}
                    quantity={ln.quantity}
                    onChange={(unit) =>
                      updateLine(idx, {
                        unit,
                        unit_price: typed ? priceInUnit(ln.unit_price, ln.unit, unit) : null,
                      })
                    }
                  />
                </TableCell>
                <TableCell>
                  <Input
                    type="number"
                    min="0"
                    step="any"
                    className="min-w-28 text-right font-mono text-xs"
                    value={ln.unit_price ?? ""}
                    placeholder={prices.pending ? "..." : "Enter price"}
                    onChange={(e) => updateLine(idx, { unit_price: e.target.value })}
                  />
                  <ListPriceHint
                    listed={listed}
                    price={ln.unit_price}
                    quantity={ln.quantity}
                    typed={typed}
                    symbol={symbol}
                    onUse={() => updateLine(idx, { unit_price: null })}
                  />
                </TableCell>
                <TableCell>
                  <Input
                    type="number"
                    min="0"
                    max="100"
                    step="any"
                    className="text-right font-mono text-xs"
                    value={ln.discount_percent}
                    onChange={(e) => updateLine(idx, { discount_percent: e.target.value })}
                  />
                </TableCell>
                <TableCell className="text-right font-mono text-xs font-semibold">
                  {formatCurrency(t.net, symbol)}
                </TableCell>
                <TableCell>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={lines.length <= 1}
                    onClick={() => removeLine(idx)}
                    title="Remove line"
                  >
                    <Trash2 className="h-3.5 w-3.5 text-destructive" />
                  </Button>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>

      <div className="flex justify-end">
        <div className="w-64 space-y-1 rounded-md border bg-muted/30 p-3 text-xs">
          <div className="flex justify-between">
            <span className="text-muted-foreground">Subtotal (+)</span>
            <span className="font-mono">{formatCurrency(totals.sub, symbol)}</span>
          </div>
          <div className="flex justify-between text-amber-700">
            <span>Discounts (-)</span>
            <span className="font-mono">-{formatCurrency(totals.disc, symbol)}</span>
          </div>
          <div className="flex justify-between border-t pt-1 text-sm font-semibold">
            <span>Net Total</span>
            <span className="font-mono">{formatCurrency(totals.net, symbol)}</span>
          </div>
        </div>
      </div>
    </div>
  );
}
