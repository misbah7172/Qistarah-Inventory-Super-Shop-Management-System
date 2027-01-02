import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useCurrency } from "@/lib/currency";
import type { OfferCheck } from "@/types/api";

/** Products that the offer can sell below their minimum price, and the confirmation. */
export function BelowMinimum({
  check,
  confirmed,
  onConfirm,
}: {
  check: OfferCheck;
  confirmed: boolean;
  onConfirm: (confirmed: boolean) => void;
}) {
  const { symbol } = useCurrency();
  const count = check.below_minimum_count;
  if (count === 0) return null;
  return (
    <Alert variant="warning" className="space-y-3">
      <p className="font-medium">
        {count === 1 ? "1 product goes" : `${count} products go`} below the minimum price.
      </p>
      <div className="max-h-56 overflow-auto rounded border bg-card text-foreground">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Product</TableHead>
              <TableHead className="text-right">Price now</TableHead>
              <TableHead className="text-right">With the offer</TableHead>
              <TableHead className="text-right">Minimum</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {check.below_minimum.map((row) => (
              <TableRow key={`${row.item_id} ${row.unit} ${row.branch_name}`}>
                <TableCell>
                  {row.name}
                  <div className="text-xs text-muted-foreground">
                    {row.sku}, per {row.unit}
                    {row.branch_name && `, ${row.branch_name}`}
                  </div>
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {formatCurrency(row.price, symbol)}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {formatCurrency(row.offer_price, symbol)}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {row.min_price === null ? "-" : formatCurrency(row.min_price, symbol)}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      <label className="flex cursor-pointer items-start gap-2">
        <input
          type="checkbox"
          className="mt-1"
          checked={confirmed}
          onChange={(e) => onConfirm(e.target.checked)}
        />
        Sell them at these prices. Cashiers then need no approval for this offer.
      </label>
    </Alert>
  );
}
