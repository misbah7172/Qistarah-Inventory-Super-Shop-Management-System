import { Link } from "react-router-dom";

import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useCurrency } from "@/lib/currency";
import type { ReconciliationResponse } from "@/types/api";

const BATCH_PROBLEMS: Record<string, string> = {
  balance: "The batches do not add up to the stock",
  entries: "The batch is not the sum of its entries",
  movement: "The batches of a movement do not add up to it",
};

const signed = (value: number) => `${value > 0 ? "+" : ""}${formatNumber(value)}`;

/** Answer of "Verify Ledger Reconciliation": what was checked, and every place that is wrong. */
export function ReconcileResult({ result, at }: { result: ReconciliationResponse; at: number }) {
  const { symbol } = useCurrency();
  const { discrepancies, batch_discrepancies: batches, value } = result;
  const wrong = discrepancies.length + batches.length;
  const places = result.checked_pairs === 1 ? "place" : "places";
  // Costs are rounded at every receipt, so a few paisa are normal.
  const valueDiffers = value !== null && Math.abs(Number(value.difference)) >= 1;

  return (
    <div className="space-y-3">
      <Alert variant={result.is_reconciled ? "success" : "destructive"}>
        {result.is_reconciled
          ? `All correct. The stock of ${formatNumber(result.checked_pairs)} item and location ${places} equals the sum of its movements.`
          : `Found ${formatNumber(wrong)} ${wrong === 1 ? "difference" : "differences"} in ${formatNumber(result.checked_pairs)} item and location ${places}. Nothing was changed.`}
        <span className="ml-1 text-xs">Checked at {new Date(at).toLocaleTimeString()}.</span>
      </Alert>

      {discrepancies.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm font-medium">Stock that differs from its movements</CardTitle>
          </CardHeader>
          <CardContent className="p-0">
            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead>Item</TableHead>
                  <TableHead>Location</TableHead>
                  <TableHead className="text-right">Stock shows</TableHead>
                  <TableHead className="text-right">Movements add up to</TableHead>
                  <TableHead className="text-right">Difference</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {discrepancies.map((d) => (
                  <TableRow key={`${d.item_id}:${d.location_id}`}>
                    <TableCell>
                      <Link to={`/inventory/${d.item_id}`} className="font-medium hover:underline">
                        {d.item_sku}
                      </Link>
                      <div className="text-xs text-muted-foreground">{d.item_name}</div>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{d.location_code}</TableCell>
                    <TableCell className="text-right font-mono">
                      {formatNumber(d.balance_on_hand)} {d.unit_of_measure}
                    </TableCell>
                    <TableCell className="text-right font-mono">
                      {formatNumber(d.ledger_sum)} {d.unit_of_measure}
                    </TableCell>
                    <TableCell className="text-right font-mono font-semibold text-destructive">
                      {signed(Number(d.difference))}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}

      {batches.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm font-medium">Batches with a wrong quantity</CardTitle>
          </CardHeader>
          <CardContent className="p-0">
            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead>Item</TableHead>
                  <TableHead>Location</TableHead>
                  <TableHead>Batch</TableHead>
                  <TableHead>Problem</TableHead>
                  <TableHead className="text-right">Should be</TableHead>
                  <TableHead className="text-right">Is</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {batches.map((b) => (
                  <TableRow
                    key={`${b.check}:${b.movement_id ?? ""}:${b.batch_no ?? ""}:${b.item_id}:${b.location_id}`}
                  >
                    <TableCell>
                      <Link to={`/inventory/${b.item_id}`} className="font-medium hover:underline">
                        {b.item_sku}
                      </Link>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{b.location_code}</TableCell>
                    <TableCell className="font-mono text-xs">{b.batch_no ?? "—"}</TableCell>
                    <TableCell className="text-sm">{BATCH_PROBLEMS[b.check] ?? b.check}</TableCell>
                    <TableCell className="text-right font-mono">{formatNumber(b.expected)}</TableCell>
                    <TableCell className="text-right font-mono text-destructive">
                      {formatNumber(b.actual)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      )}

      {value && (
        <Alert variant={valueDiffers ? "warning" : "success"}>
          Stock value {formatCurrency(value.stock_value, symbol)}, Inventory in accounting{" "}
          {formatCurrency(value.ledger_value, symbol)}
          {valueDiffers ? (
            <>
              : a difference of <strong>{formatCurrency(value.difference, symbol)}</strong>. Goods
              received without a purchase order are not booked in accounting, so they show up here.
              If that is not the reason, ask your accountant to check the Inventory account.
            </>
          ) : (
            ": they match."
          )}
        </Alert>
      )}
    </div>
  );
}
