import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarCheck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { useAuth } from "@/features/auth/useAuth";
import {
  CloseDrawerDialog,
  DifferenceText,
  MethodTable,
  ReopenDialog,
} from "@/features/pos/CashParts";
import {
  CLOSE_DRAWER,
  DAY_CLOSE,
  dayText,
  errorText,
  paisa,
  refreshCash,
  useCashPost,
  useCurrentDrawer,
} from "@/features/pos/cashApi";
import { useHeldBills } from "@/features/pos/HeldBills";
import { connected, shopTime } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import { resolveWriteBranch } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import type { DayClosing, DayPreview, DrawerSession } from "@/types/api";

type ReopenTarget = React.ComponentProps<typeof ReopenDialog>["target"];

function CloseDayForm({ day }: { day: DayPreview }) {
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const post = useCashPost();
  const [counted, setCounted] = useState("");
  const [note, setNote] = useState("");
  const amount = paisa(counted);
  // Money has four decimals on the server; the difference is shown as it will be saved.
  const difference =
    amount === null ? null : (Number(counted) - Number(day.safe_expected ?? 0)).toFixed(4);
  const needsNote =
    [difference, ...day.sessions.map((s) => s.difference)].some(
      (d) => d !== null && Math.abs(Number(d)) >= 1
    ) && !note.trim();
  const mut = useMutation<DayClosing, Error>({
    mutationFn: () =>
      post<DayClosing>(
        `/branch-days/${day.business_date}/close`,
        { safe_counted: counted, note: note.trim() || null },
        day.branch_id
      ),
    onSuccess: () => refreshCash(queryClient),
  });
  return (
    <form
      className="max-w-md space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (amount !== null && !needsNote && !mut.isPending) mut.mutate();
      }}
    >
      {mut.isError && <Alert variant="destructive">{errorText(mut.error)}</Alert>}
      <div className="space-y-1.5">
        <Label htmlFor="safe-counted">Counted cash in the safe</Label>
        <Input
          id="safe-counted"
          inputMode="decimal"
          className="h-11"
          value={counted}
          onChange={(e) => setCounted(e.target.value)}
        />
        {difference !== null && (
          <p className="text-sm">
            <DifferenceText value={difference} />
          </p>
        )}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="day-note">Note{needsNote ? " *" : " (optional)"}</Label>
        <Input
          id="day-note"
          maxLength={500}
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        {needsNote && amount !== null && (
          <p className="text-sm text-muted-foreground">
            Write why the cash is short or over ({symbol}1 or more).
          </p>
        )}
      </div>
      <Button
        type="submit"
        className="h-11"
        disabled={amount === null || needsNote || day.blockers.length > 0 || mut.isPending}
      >
        {mut.isPending ? "Closing..." : "Close the day"}
      </Button>
      <p className="text-sm text-muted-foreground">
        After this, cash of the safe cannot change on this date. A difference is written down here;
        it does not change the accounts.
      </p>
    </form>
  );
}

function Drawers({ day, onCount, onReopen }: {
  day: DayPreview;
  onCount: (drawer: DrawerSession) => void;
  onReopen: (target: ReopenTarget) => void;
}) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const isClosed = day.closing?.status === "closed";
  if (day.sessions.length === 0) {
    return <p className="text-sm text-muted-foreground">No cash drawer was opened on this day.</p>;
  }
  return (
    <Table sortable>
      <TableHeader>
        <TableRow>
          <TableHead>Counter</TableHead>
          <TableHead className="text-right">Should be</TableHead>
          <TableHead className="text-right">Counted</TableHead>
          <TableHead>Result</TableHead>
          <TableHead />
        </TableRow>
      </TableHeader>
      <TableBody>
        {day.sessions.map((s) => (
          <TableRow key={s.id}>
            <TableCell>
              <span className="font-medium">{s.counter_code}</span> {s.opened_by_name}
              <div className="whitespace-nowrap text-xs text-muted-foreground">{s.number}</div>
              {s.note && <div className="text-xs text-muted-foreground">{s.note}</div>}
            </TableCell>
            <TableCell className="text-right tabular-nums">
              {formatCurrency(s.expected_cash, symbol)}
            </TableCell>
            <TableCell className="text-right tabular-nums">
              {s.counted_cash === null ? "–" : formatCurrency(s.counted_cash, symbol)}
            </TableCell>
            <TableCell data-sort={s.difference ?? ""}>
              {s.difference === null ? (
                <Badge variant="success">Open</Badge>
              ) : (
                <DifferenceText value={s.difference} />
              )}
            </TableCell>
            <TableCell className="text-right">
              {s.status === "open"
                ? hasPermission(CLOSE_DRAWER) && (
                    <Button size="sm" variant="outline" onClick={() => onCount(s)}>
                      Count
                    </Button>
                  )
                : !isClosed && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        onReopen({
                          title: `Reopen drawer ${s.counter_code}`,
                          description: `The cash goes back into the drawer of ${s.opened_by_name}. Correct the mistake, then count and close it again.`,
                          path: `/drawer-sessions/${s.id}/reopen`,
                          branchId: s.branch_id,
                        })
                      }
                    >
                      Reopen
                    </Button>
                  )}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export function DayClosePage() {
  const { hasPermission, defaultBranchId } = useAuth();
  const { symbol } = useCurrency();
  const allowed = hasPermission(DAY_CLOSE);
  const writeBranch = resolveWriteBranch(defaultBranchId);
  const bills = useHeldBills({ enabled: allowed });
  const shopDay = useCurrentDrawer().data?.shop_day;
  const [chosen, setChosen] = useState("");
  const [counting, setCounting] = useState<DrawerSession | null>(null);
  const [reopening, setReopening] = useState<ReopenTarget>(null);
  const day =
    chosen ||
    shopDay ||
    new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Dhaka" });

  const previewQuery = useQuery({
    queryKey: ["cash", "day", day],
    queryFn: () => connected(apiRequest<DayPreview>(`/branch-days/${day}`)),
    enabled: allowed && writeBranch !== null,
  });
  const historyQuery = useQuery({
    queryKey: ["cash", "days"],
    queryFn: () => connected(apiRequest<DayClosing[]>("/branch-days")),
    enabled: allowed,
  });
  if (!allowed) {
    return <Alert variant="destructive">Your role cannot close the day.</Alert>;
  }
  const waitingBills = bills.list.data?.length ?? 0;
  const preview = previewQuery.data;
  const closing = preview?.closing;
  const isClosed = closing?.status === "closed";

  return (
    <div className="space-y-4">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
          <CalendarCheck className="h-5 w-5" />
          Day Close
        </h1>
        <p className="text-sm text-muted-foreground">
          Check the cash drawers of the day, count the safe and close the day.
        </p>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="close-day">Shop day</Label>
        <Input
          id="close-day"
          type="date"
          className="h-11 w-48"
          value={day}
          onChange={(e) => setChosen(e.target.value)}
        />
      </div>

      {!writeBranch && <Alert>Choose one branch at the top of the page to close its day.</Alert>}
      {previewQuery.isError && <Alert variant="destructive">{previewQuery.error.message}</Alert>}
      {preview && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>Cash drawers</CardTitle>
            </CardHeader>
            <CardContent>
              <Drawers day={preview} onCount={setCounting} onReopen={setReopening} />
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Payments from customers</CardTitle>
              <CardDescription>
                Every payment of this branch on this date, by payment method.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <MethodTable methods={preview.methods} />
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>Safe</CardTitle>
              {preview.safe && !isClosed && (
                <CardDescription>
                  Should be in {preview.safe.name}:{" "}
                  <strong className="tabular-nums">
                    {formatCurrency(preview.safe_expected, symbol)}
                  </strong>
                </CardDescription>
              )}
            </CardHeader>
            <CardContent className="space-y-4">
              {isClosed && closing ? (
                <Alert variant="success">
                  {dayText(closing.business_date)} was closed by {closing.closed_by_name},{" "}
                  {shopTime(closing.closed_at)}. Counted{" "}
                  {formatCurrency(closing.safe_counted, symbol)}:{" "}
                  <DifferenceText value={closing.difference} />.
                  {closing.note && ` ${closing.note}`}
                </Alert>
              ) : (
                <>
                  {Number(preview.safe_expected ?? 0) < 0 && (
                    <Alert variant="warning">
                      The safe is below zero in the accounts. Some cash was never entered, or was
                      entered in the wrong account. Ask your accountant to check it.
                    </Alert>
                  )}
                  {waitingBills > 0 && (
                    <Alert variant="warning">
                      {waitingBills} bill(s) are still on hold.{" "}
                      <Link to="/quick-sale" className="underline">
                        Finish or remove them
                      </Link>{" "}
                      in Quick Sale.
                    </Alert>
                  )}
                  {preview.blockers.length > 0 && (
                    <Alert variant="warning">
                      <ul className="list-disc space-y-1 pl-4">
                        {preview.blockers.map((b) => (
                          <li key={b}>{b}</li>
                        ))}
                      </ul>
                      {!preview.safe && hasPermission("counters:manage") && (
                        <Link to="/counters" className="underline">
                          Open Counters &amp; Payments
                        </Link>
                      )}
                    </Alert>
                  )}
                  {preview.safe && (
                    <CloseDayForm key={`${preview.branch_id} ${day}`} day={preview} />
                  )}
                </>
              )}
            </CardContent>
          </Card>
        </>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Closed days</CardTitle>
        </CardHeader>
        <CardContent>
          {historyQuery.isError && (
            <Alert variant="destructive">{historyQuery.error.message}</Alert>
          )}
          {historyQuery.data?.length === 0 && (
            <p className="text-sm text-muted-foreground">No day was closed yet.</p>
          )}
          {(historyQuery.data?.length ?? 0) > 0 && (
            <Table sortable>
              <TableHeader>
                <TableRow>
                  <TableHead>Day</TableHead>
                  <TableHead>Branch</TableHead>
                  <TableHead className="text-right">Safe counted</TableHead>
                  <TableHead>Result</TableHead>
                  <TableHead>Closed by</TableHead>
                  <TableHead />
                </TableRow>
              </TableHeader>
              <TableBody>
                {historyQuery.data?.map((d) => (
                  <TableRow key={d.id}>
                    <TableCell className="whitespace-nowrap">{dayText(d.business_date)}</TableCell>
                    <TableCell>{d.branch_code}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {formatCurrency(d.safe_counted, symbol)}
                    </TableCell>
                    <TableCell data-sort={d.difference}>
                      <DifferenceText value={d.difference} />
                      {d.note && <div className="text-xs text-muted-foreground">{d.note}</div>}
                    </TableCell>
                    <TableCell>{d.closed_by_name}</TableCell>
                    <TableCell className="text-right">
                      {d.status === "reopened" ? (
                        <span title={d.reopen_reason ?? undefined}>
                          <Badge variant="warning">Reopened</Badge>
                        </span>
                      ) : (
                        d.is_latest &&
                        hasPermission("branches:all") && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              setReopening({
                                title: `Reopen ${dayText(d.business_date)}`,
                                description:
                                  "Cash of the safe can change on this date again. Close the day again after the correction.",
                                path: `/branch-days/${d.business_date}/reopen`,
                                branchId: d.branch_id,
                              })
                            }
                          >
                            Reopen
                          </Button>
                        )
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <CloseDrawerDialog
        drawer={counting}
        onClose={() => setCounting(null)}
        onDone={() => setCounting(null)}
      />
      <ReopenDialog target={reopening} onClose={() => setReopening(null)} />
    </div>
  );
}
