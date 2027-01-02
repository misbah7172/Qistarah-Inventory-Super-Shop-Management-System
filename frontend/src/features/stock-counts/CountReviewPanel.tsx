import { keepPreviousData, useMutation, useQuery } from "@tanstack/react-query";
import { Download, Printer } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { formatCurrency, formatNumber } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import {
  batchLabel,
  branchHeaders,
  connected,
  countGet,
  countPost,
  errorText,
  newKey,
  shopTime,
} from "@/features/stock-counts/countApi";
import { Pager } from "@/features/stock-counts/Pager";
import { ReasonDialog } from "@/features/stock-counts/ReasonDialog";
import { downloadApiFile } from "@/lib/api";
import { useCanSeeCosts } from "@/lib/costs";
import { useCurrency } from "@/lib/currency";
import { printElementInIframe } from "@/lib/printHtml";
import { useServerSort } from "@/lib/tableSort";
import type { CountReview, CountReviewLine, StockCountDetail } from "@/types/api";

const PAGE_SIZE = 50;
const PRINT_PAGE_SIZE = 200;

const signed = (value: string | null) =>
  value === null ? "—" : `${Number(value) > 0 ? "+" : ""}${formatNumber(value)}`;

/** Differences of a submitted or approved count, for the person who approves it. */
export function CountReviewPanel({
  count,
  onChanged,
}: {
  count: StockCountDetail;
  onChanged: () => void;
}) {
  const canSeeCosts = useCanSeeCosts();
  const { symbol } = useCurrency();
  const [filter, setFilter] = useState("differences");
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const sort = useServerSort(() => setPage(1));
  const [chosen, setChosen] = useState<ReadonlySet<string>>(new Set());
  const [dialog, setDialog] = useState<"send-back" | "leave-out" | "approve" | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [printRows, setPrintRows] = useState<CountReviewLine[] | null>(null);
  const [preparing, setPreparing] = useState(false);
  const printRef = useRef<HTMLDivElement>(null);
  const isOpen = count.status === "submitted";
  const isCancelled = count.status === "cancelled";

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(typed.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [typed]);

  const load = (wanted: string, at: number, size: number, text = "", order = "") => {
    const params = new URLSearchParams({
      filter: wanted,
      page: String(at),
      page_size: String(size),
    });
    if (text) params.set("search", text);
    if (order) params.set("sort", order);
    return countGet<CountReview>(count, `/review?${params.toString()}`);
  };
  const query = useQuery({
    queryKey: ["stock-counts", count.id, "review", count.revision, filter, search, sort.param, page],
    queryFn: () => load(filter, page, PAGE_SIZE, search, sort.param),
    placeholderData: keepPreviousData,
  });
  const review = query.data;
  const rows = review?.items ?? [];
  const totals = review?.totals;

  const change = useMutation({
    mutationFn: ({ action, reason }: { action: "send-back" | "leave-out"; reason: string }) =>
      countPost<StockCountDetail>(count, `/${action}`, { item_ids: [...chosen], reason }),
    onSuccess: () => {
      setChosen(new Set());
      setDialog(null);
      onChanged();
    },
  });

  // The report is drawn only when it is printed: it can have thousands of rows.
  useEffect(() => {
    if (!printRows) return;
    printElementInIframe(printRef.current, {
      title: `${count.number} differences`,
      pageSizeCss: "A4 landscape",
      pageMarginMm: 8,
    });
    setPrintRows(null);
  }, [printRows, count.number]);

  const print = async () => {
    setPreparing(true);
    setFileError(null);
    try {
      const all: CountReviewLine[] = [];
      for (let at = 1; ; at += 1) {
        const part = await load("differences", at, PRINT_PAGE_SIZE);
        all.push(...part.items);
        if (part.items.length === 0 || all.length >= part.total) break;
      }
      setPrintRows(all);
    } catch (err) {
      setFileError(errorText(err));
    } finally {
      setPreparing(false);
    }
  };

  const toggle = (id: string) =>
    setChosen((old) => {
      const next = new Set(old);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  // Items nobody counted have nothing to send back or leave out.
  const choosable = rows.filter((r) => r.counted !== null && !r.left_out);
  const allChosen = choosable.length > 0 && choosable.every((r) => chosen.has(r.item_id));

  if (query.isError) return <Alert variant="destructive">{query.error.message}</Alert>;
  if (!review || !totals) return <p className="text-sm text-muted-foreground">Loading...</p>;

  const cards: { label: string; value: string; filter: string }[] = [
    { label: "Differences", value: formatNumber(totals.differences), filter: "differences" },
    {
      label: "Missing",
      value: `${formatNumber(totals.losses)}${canSeeCosts ? ` · ${formatCurrency(totals.loss_value, symbol)}` : ""}`,
      filter: "loss",
    },
    {
      label: "Too many",
      value: `${formatNumber(totals.gains)}${canSeeCosts ? ` · ${formatCurrency(totals.gain_value, symbol)}` : ""}`,
      filter: "gain",
    },
    {
      label: "Not counted (stock stays)",
      value: `${formatNumber(totals.not_counted)}${canSeeCosts ? ` · ${formatCurrency(totals.uncounted_value, symbol)}` : ""}`,
      filter: "not_counted",
    },
  ];

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        {cards.map((c) => (
          <button
            key={c.filter}
            type="button"
            className={`rounded-md border bg-card p-3 text-left ${filter === c.filter ? "ring-2 ring-ring" : ""}`}
            onClick={() => {
              setFilter(c.filter);
              setPage(1);
            }}
          >
            <div className="text-xs text-muted-foreground">{c.label}</div>
            <div className="font-mono text-sm font-semibold">{c.value}</div>
          </button>
        ))}
      </div>
      {canSeeCosts && (
        <p className="text-sm">
          Effect on stock value: <strong>{formatCurrency(totals.net_value, symbol)}</strong>
          {isOpen ? " at today's cost. The cost at the time of approval is booked." : ""}
          {isCancelled
            ? " at today's cost. Nothing was booked, and all values here change when the cost changes."
            : ""}
        </p>
      )}
      {totals.problems > 0 && isOpen && (
        <Alert variant="destructive">
          {formatNumber(totals.problems)} items have a problem that stops the approval. Solve it,
          send them back, or leave them out.{" "}
          <button type="button" className="underline" onClick={() => setFilter("problems")}>
            Show them
          </button>
        </Alert>
      )}
      {review.needs_batch_correct && isOpen && (
        <Alert variant="warning">
          Some products lost goods of one batch and have more of a batch with a later expiry date, or
          without one. Only the owner can approve that. You can have them counted again or leave
          them out.
        </Alert>
      )}
      {review.archived.length > 0 && (
        <Alert variant="warning">
          Archived products that still have stock here and are not in this count:{" "}
          {review.archived.map((a) => a.sku).join(", ")}
        </Alert>
      )}

      <div className="flex flex-wrap gap-2">
        <Select
          aria-label="Show"
          className="h-10 w-56"
          value={filter}
          onChange={(e) => {
            setFilter(e.target.value);
            setPage(1);
          }}
        >
          <option value="differences">Differences</option>
          <option value="loss">Missing</option>
          <option value="gain">Too many</option>
          <option value="problems">Problems</option>
          <option value="moved_after">Sold or moved after counting</option>
          <option value="not_counted">Not counted</option>
          <option value="left_out">Left out</option>
          <option value="voided">Entries taken back or replaced</option>
          <option value="all">All items</option>
        </Select>
        <Input
          className="h-10 min-w-48 flex-1"
          maxLength={160}
          placeholder="Search code or name..."
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
        <Button
          variant="outline"
          className="h-10"
          onClick={() => {
            setFileError(null);
            connected(
              downloadApiFile(`/stock-counts/${count.id}/review.csv`, `${count.number}.csv`, {
                headers: branchHeaders(count),
              })
            ).catch((err: unknown) => setFileError(errorText(err)));
          }}
        >
          <Download className="h-4 w-4" />
          CSV
        </Button>
        <Button variant="outline" className="h-10" disabled={preparing} onClick={() => void print()}>
          <Printer className="h-4 w-4" />
          {preparing ? "Preparing..." : "Print differences"}
        </Button>
      </div>
      {fileError && <Alert variant="destructive">{fileError}</Alert>}

      {isOpen && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            className="h-11"
            disabled={chosen.size === 0}
            onClick={() => setDialog("send-back")}
          >
            Count again ({chosen.size})
          </Button>
          <Button
            variant="outline"
            className="h-11"
            disabled={chosen.size === 0}
            onClick={() => setDialog("leave-out")}
          >
            Leave out ({chosen.size})
          </Button>
          <Button className="ml-auto h-11" onClick={() => setDialog("approve")}>
            Approve and correct the stock
          </Button>
        </div>
      )}

      <Card>
        <CardContent className="p-0">
          <Table sortable={sort}>
            <TableHeader>
              <TableRow>
                {isOpen && (
                  <TableHead className="w-10">
                    <input
                      type="checkbox"
                      className="h-5 w-5"
                      aria-label="Choose all on this page"
                      checked={allChosen}
                      onChange={() =>
                        setChosen((old) => {
                          const next = new Set(old);
                          choosable.forEach((r) =>
                            allChosen ? next.delete(r.item_id) : next.add(r.item_id)
                          );
                          return next;
                        })
                      }
                    />
                  </TableHead>
                )}
                <TableHead sortKey="product">Product</TableHead>
                <TableHead sortKey="expected" className="text-right">Expected</TableHead>
                <TableHead sortKey="counted" className="text-right">Counted</TableHead>
                <TableHead sortKey="difference" className="text-right">Difference</TableHead>
                <TableHead className="text-right">Moved after</TableHead>
                {canSeeCosts && (
                  <TableHead sortKey="cost_value" className="text-right">
                    {count.status === "posted" ? "Value" : "Value at today's cost"}
                  </TableHead>
                )}
                <TableHead>Counted by</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.length === 0 && (
                <TableRow>
                  <TableCell colSpan={8} className="py-8 text-center text-muted-foreground">
                    Nothing to show here.
                  </TableCell>
                </TableRow>
              )}
              {rows.map((r) => (
                <TableRow key={r.item_id}>
                  {isOpen && (
                    <TableCell>
                      {r.counted !== null && !r.left_out && (
                        <input
                          type="checkbox"
                          className="h-5 w-5"
                          aria-label={`Choose ${r.sku}`}
                          checked={chosen.has(r.item_id)}
                          onChange={() => toggle(r.item_id)}
                        />
                      )}
                    </TableCell>
                  )}
                  <TableCell>
                    <ProductCell row={r} />
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {r.expected === null ? "—" : formatNumber(r.expected)}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs">
                    {r.counted === null
                      ? "not counted"
                      : `${formatNumber(r.counted)} ${r.unit_of_measure}`}
                  </TableCell>
                  <TableCell
                    className={`text-right font-mono text-sm font-semibold ${
                      Number(r.difference) < 0
                        ? "text-destructive"
                        : Number(r.difference) > 0
                          ? "text-emerald-700"
                          : ""
                    }`}
                  >
                    {signed(r.difference)}
                  </TableCell>
                  <TableCell className="text-right text-xs">
                    {r.moved_after_count > 0 && <Movements row={r} />}
                  </TableCell>
                  {canSeeCosts && (
                    <TableCell className="text-right font-mono text-xs">
                      {formatCurrency(r.cost_value, symbol)}
                    </TableCell>
                  )}
                  <TableCell className="text-xs">
                    {r.counted_by.join(", ")}
                    <div className="text-muted-foreground">
                      {r.counted_at ? shopTime(r.counted_at) : ""}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
      <Pager page={page} pageSize={PAGE_SIZE} total={review.total} onPage={setPage} />

      <div className="hidden">
        <div ref={printRef}>
          {printRows && <Report count={count} rows={printRows} withCosts={canSeeCosts} />}
        </div>
      </div>

      {(dialog === "send-back" || dialog === "leave-out") && (
        <ReasonDialog
          title={
            dialog === "send-back"
              ? `Count ${chosen.size} items again`
              : `Leave ${chosen.size} items out`
          }
          description={
            dialog === "send-back"
              ? "Their counted quantities are cleared and the stock take is open for counting again."
              : "The stock of these items stays as it is now."
          }
          action={dialog === "send-back" ? "Count again" : "Leave out"}
          busy={change.isPending}
          error={change.isError ? change.error.message : null}
          onConfirm={(reason) => change.mutate({ action: dialog, reason })}
          onClose={() => {
            change.reset();
            setDialog(null);
          }}
        />
      )}
      {dialog === "approve" && (
        <ApproveDialog
          count={count}
          review={review}
          onDone={() => {
            setDialog(null);
            onChanged();
          }}
          onClose={() => setDialog(null)}
        />
      )}
    </div>
  );
}

function ProductCell({ row }: { row: CountReviewLine }) {
  return (
    <div className="max-w-md">
      <span className="font-medium">{row.name}</span>{" "}
      <span className="font-mono text-xs text-muted-foreground">{row.sku}</span>{" "}
      {row.is_found && <Badge variant="warning">Found here</Badge>}{" "}
      {row.left_out && <Badge variant="secondary">Left out: {row.left_out_reason}</Badge>}
      {row.batches
        .filter((b) => Number(b.difference) !== 0)
        .map((b, i) => (
          <div key={i} className="text-xs text-muted-foreground">
            {batchLabel(b)}: expected {formatNumber(b.expected)}, counted {formatNumber(b.counted)}
          </div>
        ))}
      {row.moves.map((m, i) => (
        <div key={i} className="text-xs text-muted-foreground">
          Moves {formatNumber(m.quantity)} from batch {m.from_batch_no} to {m.to_batch_no}
          {m.later ? " (later expiry date)" : ""}
        </div>
      ))}
      {Number(row.in_transit) > 0 && (
        <div className="text-xs text-amber-700">
          {formatNumber(row.in_transit)} are on the way here
        </div>
      )}
      {row.voided.length > 0 && (
        <details className="text-xs text-muted-foreground">
          <summary className="cursor-pointer">
            {row.voided_count} {row.voided_count === 1 ? "entry" : "entries"} taken back or replaced
          </summary>
          {row.voided.map((v, i) => (
            <div key={i}>
              <span className="font-mono line-through">
                {formatNumber(v.quantity)} {row.unit_of_measure}
              </span>
              {v.batch_no && ` ${v.batch_no}`} by {v.counted_by}, {shopTime(v.counted_at)};{" "}
              {v.voided_by}: {v.reason}
            </div>
          ))}
        </details>
      )}
      {row.problems.map((p) => (
        <div key={p} className="text-xs text-destructive">
          {p}
        </div>
      ))}
      {row.warnings.map((w) => (
        <div key={w} className="text-xs text-amber-700">
          {w}
        </div>
      ))}
    </div>
  );
}

function Movements({ row }: { row: CountReviewLine }) {
  const hidden = row.moved_after_count - row.movements.length;
  return (
    <details>
      <summary className="cursor-pointer font-mono">{signed(row.moved_after)}</summary>
      {row.movements.map((m, i) => (
        <div key={i} className="whitespace-nowrap text-muted-foreground">
          {shopTime(m.created_at)} {m.reference_id ?? m.movement_type.replace(/_/g, " ")}{" "}
          <span className="font-mono">{signed(m.quantity_delta)}</span>
        </div>
      ))}
      {hidden > 0 && <div className="text-muted-foreground">and {hidden} more</div>}
    </details>
  );
}

function ApproveDialog({
  count,
  review,
  onDone,
  onClose,
}: {
  count: StockCountDetail;
  review: CountReview;
  onDone: () => void;
  onClose: () => void;
}) {
  const [notes, setNotes] = useState("");
  // One key while the dialog is open: a second try after a lost answer cannot post twice.
  const request = useRef({ notes: "", key: newKey() });
  const approve = useMutation({
    mutationFn: () => {
      if (request.current.notes !== notes) request.current = { notes, key: newKey() };
      return countPost<StockCountDetail>(
        count,
        "/approve",
        { revision: review.count.revision, decision_notes: notes.trim() || null },
        request.current.key
      );
    },
    onSuccess: onDone,
  });
  const { totals } = review;
  return (
    <Dialog open onOpenChange={(open) => !open && !approve.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Approve {count.number}</DialogTitle>
          <DialogDescription>
            The stock of {formatNumber(totals.differences)} items is corrected and the loss or gain
            is booked today. {formatNumber(totals.not_counted)} items were not counted; their stock
            stays as it is.
          </DialogDescription>
        </DialogHeader>
        {count.worked_on && (
          <Alert variant="warning">
            You counted or submitted this stock take yourself. If somebody else may approve stock
            takes in this branch, that person must do it.
          </Alert>
        )}
        {approve.isError && <Alert variant="destructive">{approve.error.message}</Alert>}
        <div className="space-y-1">
          <Label htmlFor="approve-notes">Note (optional)</Label>
          <Textarea
            id="approve-notes"
            maxLength={1000}
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </div>
        <DialogFooter>
          <Button
            variant="outline"
            className="h-11"
            disabled={approve.isPending}
            onClick={onClose}
          >
            Back
          </Button>
          <Button className="h-11" disabled={approve.isPending} onClick={() => approve.mutate()}>
            {approve.isPending ? "Correcting the stock..." : "Approve"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Printed list of the differences. */
function Report({
  count,
  rows,
  withCosts,
}: {
  count: StockCountDetail;
  rows: CountReviewLine[];
  withCosts: boolean;
}) {
  const cell = "border border-neutral-500 px-1.5 py-1 align-top";
  const heads = ["Code", "Product", "Unit", "Expected", "Counted", "Difference", "Moved after"];
  if (withCosts) {
    heads.push(
      ...(count.status === "posted"
        ? ["Unit cost", "Value"]
        : ["Unit cost today", "Value at today's cost"]),
    );
  }
  heads.push("Counted by");
  return (
    <div className="w-full bg-white text-xs text-black">
      <div className="mb-2 text-base font-bold">Stock take {count.number}: differences</div>
      <div className="mb-3">
        {count.branch_code} / {count.location_code} — {count.location_name}. Submitted by{" "}
        {count.submitted_by_username ?? "—"}, {shopTime(count.submitted_at)}.{" "}
        {count.approved_at
          ? `Approved by ${count.approved_by_username ?? "—"}, ${shopTime(count.approved_at)}.`
          : count.cancelled_at
            ? `Cancelled by ${count.cancelled_by_username ?? "—"}, ${shopTime(count.cancelled_at)}.`
            : "Not approved yet."}
      </div>
      <table className="w-full border-collapse">
        <thead>
          <tr>
            {heads.map((h) => (
              <th key={h} className={`${cell} text-left`}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.item_id} className="break-inside-avoid">
              <td className={`${cell} font-mono`}>{r.sku}</td>
              <td className={cell}>
                {r.name}
                {r.batches
                  .filter((b) => Number(b.difference) !== 0)
                  .map((b, i) => (
                    <div key={i}>
                      {batchLabel(b)}: {signed(b.difference)}
                    </div>
                  ))}
              </td>
              <td className={cell}>{r.unit_of_measure}</td>
              <td className={`${cell} text-right`}>{formatNumber(r.expected ?? 0)}</td>
              <td className={`${cell} text-right`}>{formatNumber(r.counted ?? 0)}</td>
              <td className={`${cell} text-right font-semibold`}>{signed(r.difference)}</td>
              <td className={`${cell} text-right`}>{signed(r.moved_after)}</td>
              {withCosts && (
                <>
                  <td className={`${cell} text-right`}>{formatNumber(r.unit_cost ?? 0)}</td>
                  <td className={`${cell} text-right`}>{formatNumber(r.cost_value ?? 0)}</td>
                </>
              )}
              <td className={cell}>{r.counted_by.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="mt-8 flex justify-between">
        <div>Checked by: ______________________________</div>
        <div>Signature: ______________________________</div>
      </div>
    </div>
  );
}
