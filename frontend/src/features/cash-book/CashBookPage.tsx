import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { NotebookText } from "lucide-react";
import { Fragment } from "react";
import { useSearchParams } from "react-router-dom";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { BookView } from "@/features/cash-book/BookView";
import { GROUP_LABEL, moveDay } from "@/features/cash-book/bookText";
import { apiRequest } from "@/lib/api";
import { shopDate } from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import type { BookFigures, BookGroup, CashBookOverview } from "@/types/api";

const NUMBER = "whitespace-nowrap text-right tabular-nums";

export function CashBookPage() {
  const { symbol } = useCurrency();
  const [params, setParams] = useSearchParams();
  const book = params.get("book");
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";
  const range = new URLSearchParams({
    ...(from ? { date_from: from } : {}),
    ...(to ? { date_to: to } : {}),
  }).toString();

  const overview = useQuery({
    queryKey: ["banking", "cash-book", range],
    queryFn: () => apiRequest<CashBookOverview>(`/cash-book?${range}`),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const data = overview.data;

  const change = (next: Record<string, string | null>, replace = false) =>
    setParams(
      (old) => {
        const all = new URLSearchParams(old);
        for (const [key, value] of Object.entries(next)) {
          if (value) all.set(key, value);
          else all.delete(key);
        }
        return all;
      },
      { replace }
    );
  const setRange = (first: string | null, last: string | null) =>
    change({ from: first, to: last }, true);

  const today = data?.today ?? shopDate();
  const presets: [string, string | null, string | null][] = [
    ["Today", null, null],
    ["Yesterday", moveDay(today, -1), moveDay(today, -1)],
    ["Last 7 days", moveDay(today, -6), today],
    ["This month", `${today.slice(0, 8)}01`, today],
  ];

  const figures = (row: BookFigures) => (
    <>
      <TableCell className={NUMBER}>{formatCurrency(row.opening, symbol)}</TableCell>
      <TableCell className={NUMBER}>
        {Number(row.money_in) ? formatCurrency(row.money_in, symbol) : "—"}
      </TableCell>
      <TableCell className={NUMBER}>
        {Number(row.money_out) ? formatCurrency(row.money_out, symbol) : "—"}
      </TableCell>
      <TableCell className={`${NUMBER} font-semibold`}>
        {formatCurrency(row.closing, symbol)}
      </TableCell>
    </>
  );

  return (
    <div className="space-y-5">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <NotebookText className="h-5 w-5" />
          Cash &amp; Bank Book
        </h1>
        <p className="text-sm text-muted-foreground">
          Money in and out of every drawer, safe, wallet and bank account.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-wrap gap-2">
          {presets.map(([label, first, last]) => {
            const chosen = (first ?? "") === from && (last ?? "") === to;
            return (
              <Button
                key={label}
                variant={chosen ? "default" : "outline"}
                aria-pressed={chosen}
                onClick={() => setRange(first, last)}
              >
                {label}
              </Button>
            );
          })}
        </div>
        <div className="space-y-1">
          <Label htmlFor="book-from">From</Label>
          <Input
            id="book-from"
            type="date"
            value={from || today}
            onChange={(e) => {
              const first = e.target.value;
              if (!first) return;
              const last = to || today;
              setRange(first, last < first ? first : last);
            }}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="book-to">To</Label>
          <Input
            id="book-to"
            type="date"
            value={to || today}
            onChange={(e) => {
              const last = e.target.value;
              if (!last) return;
              const first = from || today;
              setRange(first > last ? last : first, last);
            }}
          />
        </div>
      </div>

      {overview.isError && !book && <Alert variant="destructive">{overview.error.message}</Alert>}

      {book ? (
        <BookView
          key={`${book} ${range}`}
          book={book}
          range={range}
          onBack={() => change({ book: null })}
        />
      ) : (
        data && (
          <>
            {!data.whole_company && (
              <Alert>
                Only entries of {data.branch_scope.label} are counted. When branches share a bank
                account or wallet, its balance here is not the balance at the bank. Choose All
                branches to see that.
              </Alert>
            )}
            <Card className={overview.isPlaceholderData ? "opacity-60" : undefined}>
              <CardContent className="p-0">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Account</TableHead>
                      <TableHead className="text-right">Opening</TableHead>
                      <TableHead className="text-right">In</TableHead>
                      <TableHead className="text-right">Out</TableHead>
                      <TableHead className="text-right">Closing</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.groups.map((g) => (
                      <Fragment key={g.group}>
                        <TableRow className="bg-muted/50 font-medium">
                          <TableCell>
                            <OpenBook
                              label={GROUP_LABEL[g.group as BookGroup]}
                              onClick={() => change({ book: g.group })}
                            />
                          </TableCell>
                          {figures(g)}
                        </TableRow>
                        {data.accounts
                          .filter((a) => a.group === g.group)
                          .map((a) => (
                            <TableRow key={a.account_id}>
                              <TableCell className="pl-8">
                                <OpenBook
                                  label={a.name}
                                  onClick={() => change({ book: a.account_id })}
                                />{" "}
                                <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
                                  {a.code}
                                </span>{" "}
                                {!a.is_active && <Badge variant="secondary">Inactive</Badge>}
                              </TableCell>
                              {figures(a)}
                            </TableRow>
                          ))}
                      </Fragment>
                    ))}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
            <p className="text-sm text-muted-foreground">
              The line of a group leaves out money that only moved between its own accounts, for
              example from a drawer to the safe.
            </p>
          </>
        )
      )}
    </div>
  );
}

function OpenBook({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="rounded-sm text-left text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {label}
    </button>
  );
}
