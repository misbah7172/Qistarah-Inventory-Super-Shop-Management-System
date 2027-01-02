import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Download, Printer } from "lucide-react";
import { useRef, useState } from "react";
import { flushSync } from "react-dom";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { BookPaper } from "@/features/cash-book/BookPaper";
import {
  dayLabel,
  documentText,
  entryLabel,
  entryNote,
  GROUP_LABEL,
  kindLabel,
  periodLabel,
  timeLabel,
} from "@/features/cash-book/bookText";
import { apiRequest, downloadApiFile } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { printElementInIframe } from "@/lib/printHtml";
import type { BookGroup, CashBook } from "@/types/api";

const NUMBER = "whitespace-nowrap text-right tabular-nums";
const PAGE_SIZE = 200;
/** More rows than this on paper: print the days instead. */
const MAX_PRINTED = 1000;

type View = "entries" | "days" | "kinds";

export function BookView({
  book,
  range,
  onBack,
}: {
  /** A group, or the id of an account. */
  book: string;
  range: string;
  onBack: () => void;
}) {
  const { symbol } = useCurrency();
  const [view, setView] = useState<View>("entries");
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [onPaper, setOnPaper] = useState<CashBook | null>(null);
  const paperRef = useRef<HTMLDivElement>(null);

  const which = `${book in GROUP_LABEL ? "group" : "account_id"}=${encodeURIComponent(book)}&${range}`;
  const query = useQuery({
    queryKey: ["banking", "cash-book", "entries", which, page],
    queryFn: () =>
      apiRequest<CashBook>(`/cash-book/entries?${which}&page=${page}&page_size=${PAGE_SIZE}`),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const data = query.data;
  const money = (value: string) => formatCurrency(value, symbol);
  const amount = (value: string) => (Number(value) ? money(value) : "");

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setProblem("");
    try {
      await work();
    } catch (error) {
      setProblem((error as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const print = (shown: CashBook) =>
    run(async () => {
      if (view === "entries" && shown.total > MAX_PRINTED) {
        setProblem(
          `${shown.total} entries are too many to print. Choose fewer days, or print "Per day".`
        );
        return;
      }
      const all =
        view === "entries" && shown.total > shown.entries.length
          ? await apiRequest<CashBook>(`/cash-book/entries?${which}&page_size=${MAX_PRINTED}`)
          : shown;
      flushSync(() => setOnPaper(all));
      printElementInIframe(paperRef.current, {
        title: "Cash and bank book",
        pageSizeCss: "A4",
        pageMarginMm: 12,
      });
    });

  const name = data ? (data.name ?? GROUP_LABEL[data.group as BookGroup]) : "";
  const together = data?.account_id === null;
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Button variant="outline" onClick={onBack}>
            <ArrowLeft className="h-4 w-4" />
            All accounts
          </Button>
          <h2 className="text-lg font-semibold">{name}</h2>
        </div>
        {data && (
          <div className="flex gap-2">
            <Button variant="outline" disabled={busy} onClick={() => print(data)}>
              <Printer className="h-4 w-4" />
              Print
            </Button>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() =>
                run(() =>
                  downloadApiFile(
                    `/cash-book/csv?${which}`,
                    `book_${data.code ?? data.group}_${data.date_from}_${data.date_to}.csv`
                  )
                )
              }
            >
              <Download className="h-4 w-4" />
              CSV
            </Button>
          </div>
        )}
      </div>

      {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
      {problem && <Alert variant="destructive">{problem}</Alert>}

      {data && (
        <>
          {!data.whole_company && data.group !== "cash" && (
            <Alert>
              Only entries of {data.branch_scope.label}. If other branches use this account too,
              the balance at the bank is different.
            </Alert>
          )}
          <dl className="grid grid-cols-2 overflow-hidden rounded-lg border bg-card sm:grid-cols-4">
            {(
              [
                ["Opening", data.opening],
                ["In", data.money_in],
                ["Out", data.money_out],
                ["Closing", data.closing],
              ] as const
            ).map(([label, value]) => (
              <div key={label} className="p-4">
                <dt className="text-sm text-muted-foreground">{label}</dt>
                <dd className="text-lg font-semibold tabular-nums">{money(value)}</dd>
              </div>
            ))}
          </dl>

          <Tabs value={view} onValueChange={(v) => setView(v as View)}>
            <TabsList>
              <TabsTrigger value="entries">Every entry</TabsTrigger>
              <TabsTrigger value="days">Per day</TabsTrigger>
              <TabsTrigger value="kinds">What for</TabsTrigger>
            </TabsList>

            <TabsContent value="entries" className="space-y-3">
              <Card className={query.isPlaceholderData ? "opacity-60" : undefined}>
                <CardContent className="p-0">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Date</TableHead>
                        <TableHead>What</TableHead>
                        <TableHead>Who and details</TableHead>
                        <TableHead className="text-right">In</TableHead>
                        <TableHead className="text-right">Out</TableHead>
                        <TableHead className="text-right">Balance</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {data.entries.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={6} className="py-8 text-center text-muted-foreground">
                            No money moved in this time.
                          </TableCell>
                        </TableRow>
                      )}
                      {data.entries.map((e) => (
                        <TableRow key={e.journal_entry_id}>
                          <TableCell className="whitespace-nowrap align-top">
                            {dayLabel(e.entry_date)}
                            <div className="text-xs text-muted-foreground">
                              {timeLabel(e.made_at)}
                              {data.branch_scope.mode !== "branch" && `, ${e.branch_code}`}
                            </div>
                          </TableCell>
                          <TableCell className="align-top">
                            <div className={e.undoes ? "text-destructive" : undefined}>
                              {entryLabel(e, together)}
                            </div>
                            <div
                              className="font-mono text-xs text-muted-foreground"
                              title={`Journal ${e.entry_number}`}
                            >
                              {documentText(e)}
                            </div>
                          </TableCell>
                          <TableCell className="min-w-48 align-top">
                            {e.party && <div>{e.party}</div>}
                            {e.reference && <div className="text-xs">Ref. {e.reference}</div>}
                            <div className="text-xs text-muted-foreground">
                              {entryNote(e, together)}
                              {e.made_by && ` (by ${e.made_by})`}
                            </div>
                          </TableCell>
                          <TableCell className={`${NUMBER} align-top`}>{amount(e.money_in)}</TableCell>
                          <TableCell className={`${NUMBER} align-top`}>{amount(e.money_out)}</TableCell>
                          <TableCell className={`${NUMBER} align-top font-semibold`}>
                            {money(e.balance)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </CardContent>
              </Card>
              {pages > 1 && (
                <div className="flex items-center justify-between gap-3">
                  <Button variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                    Earlier
                  </Button>
                  <span className="text-sm text-muted-foreground">
                    Page {page} of {pages}, {data.total} entries
                  </span>
                  <Button
                    variant="outline"
                    disabled={page >= pages}
                    onClick={() => setPage(page + 1)}
                  >
                    Later
                  </Button>
                </div>
              )}
              {data.left_out > 0 && data.account_id === null && (
                <p className="text-sm text-muted-foreground">
                  {data.left_out === 1
                    ? "1 move between these accounts is left out."
                    : `${data.left_out} moves between these accounts are left out.`}{" "}
                  Open one account to see its moves.
                </p>
              )}
            </TabsContent>

            <TabsContent value="days">
              <Card>
                <CardContent className="p-0">
                  <Table sortable>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Date</TableHead>
                        <TableHead className="text-right">In</TableHead>
                        <TableHead className="text-right">Out</TableHead>
                        <TableHead className="text-right">Balance at the end</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {data.days.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={4} className="py-8 text-center text-muted-foreground">
                            No money moved in this time.
                          </TableCell>
                        </TableRow>
                      )}
                      {data.days.map((d) => (
                        <TableRow key={d.day}>
                          <TableCell data-sort={d.day}>{dayLabel(d.day)}</TableCell>
                          <TableCell data-sort={d.money_in} className={NUMBER}>
                            {amount(d.money_in)}
                          </TableCell>
                          <TableCell data-sort={d.money_out} className={NUMBER}>
                            {amount(d.money_out)}
                          </TableCell>
                          <TableCell data-sort={d.balance} className={`${NUMBER} font-semibold`}>
                            {money(d.balance)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </CardContent>
              </Card>
            </TabsContent>

            <TabsContent value="kinds">
              <Card>
                <CardContent className="p-0">
                  <Table sortable>
                    <TableHeader>
                      <TableRow>
                        <TableHead>What for</TableHead>
                        <TableHead className="text-right">In</TableHead>
                        <TableHead className="text-right">Out</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {data.kinds.length === 0 && (
                        <TableRow>
                          <TableCell colSpan={3} className="py-8 text-center text-muted-foreground">
                            No money moved in this time.
                          </TableCell>
                        </TableRow>
                      )}
                      {data.kinds.map((k) => (
                        <TableRow key={k.source_type}>
                          <TableCell>{kindLabel(k.source_type, together)}</TableCell>
                          <TableCell data-sort={k.money_in} className={NUMBER}>
                            {amount(k.money_in)}
                          </TableCell>
                          <TableCell data-sort={k.money_out} className={NUMBER}>
                            {amount(k.money_out)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </CardContent>
              </Card>
            </TabsContent>
          </Tabs>

          <div className="hidden" aria-hidden>
            <div ref={paperRef}>
              {onPaper && (
                <BookPaper
                  book={onPaper}
                  name={name}
                  period={periodLabel(onPaper.date_from, onPaper.date_to)}
                  view={view}
                />
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
