import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Wallet } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { useAuth } from "@/features/auth/useAuth";
import { ClosedDrawer, CloseDrawerDialog, DifferenceText } from "@/features/pos/CashParts";
import {
  CLOSE_DRAWER,
  dayText,
  errorText,
  OPEN_DRAWER,
  paisa,
  refreshCash,
  useCashPost,
  useCurrentDrawer,
} from "@/features/pos/cashApi";
import { connected, shopTime } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import { resolveWriteBranch, useOnBranchSwitch } from "@/lib/branch";
import { useCurrency } from "@/lib/currency";
import { trimDecimal } from "@/lib/prices";
import type { CounterList, DrawerSession } from "@/types/api";

type Direction = "to_safe" | "from_safe";

function OpenForm({ shopDay }: { shopDay: string }) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const post = useCashPost();
  const [chosen, setChosen] = useState("");
  // Null: the usual change money of the counter.
  const [typed, setTyped] = useState<string | null>(null);
  useOnBranchSwitch(() => {
    setChosen("");
    setTyped(null);
  });

  const countersQuery = useQuery({
    queryKey: ["cash", "counters", false],
    queryFn: () => connected(apiRequest<CounterList>("/counters")),
  });
  const counters = countersQuery.data?.counters ?? [];
  const free = counters.filter((c) => !c.open_session_id);
  const counter = free.find((c) => c.id === chosen) ?? (free.length === 1 ? free[0] : undefined);
  const amount = typed ?? (counter ? trimDecimal(counter.default_float) : "");
  const valid = counter !== undefined && paisa(amount || "0") !== null;

  const openMut = useMutation<DrawerSession, Error>({
    mutationFn: () =>
      post<DrawerSession>("/drawer-sessions", {
        counter_id: counter?.id,
        opening_float: amount || "0",
      }),
    onSuccess: () => refreshCash(queryClient),
  });

  if (countersQuery.isError) {
    return <Alert variant="destructive">{countersQuery.error.message}</Alert>;
  }
  if (countersQuery.data && counters.length === 0) {
    return (
      <Alert>
        This branch has no counters yet.{" "}
        {hasPermission("counters:manage") ? (
          <Link to="/counters" className="text-primary underline">
            Add a counter
          </Link>
        ) : (
          "Ask your manager to add one."
        )}
      </Alert>
    );
  }
  return (
    <Card className="max-w-xl">
      <CardHeader>
        <CardTitle>Open your cash drawer</CardTitle>
        <CardDescription>
          Take the change money from the safe, count it and enter it here. Shop day:{" "}
          {dayText(shopDay)}.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid && !openMut.isPending) openMut.mutate();
          }}
        >
          {openMut.isError && <Alert variant="destructive">{errorText(openMut.error)}</Alert>}
          <div className="space-y-1.5">
            <Label htmlFor="drawer-counter">Counter</Label>
            <Select
              id="drawer-counter"
              className="h-11"
              value={counter?.id ?? ""}
              onChange={(e) => {
                setChosen(e.target.value);
                setTyped(null);
              }}
            >
              <option value="">Choose a counter</option>
              {counters.map((c) => (
                <option key={c.id} value={c.id} disabled={c.open_session_id !== null}>
                  {c.code} - {c.name}
                  {c.opened_by_name ? ` (open: ${c.opened_by_name})` : ""}
                </option>
              ))}
            </Select>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="drawer-float">Change money in the drawer</Label>
            <Input
              id="drawer-float"
              inputMode="decimal"
              className="h-11"
              value={amount}
              onChange={(e) => setTyped(e.target.value)}
            />
          </div>
          <Button type="submit" className="h-11" disabled={!valid || openMut.isPending}>
            {openMut.isPending ? "Opening..." : "Open drawer"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}

function MoveDialog({ drawer, direction, onClose }: {
  drawer: DrawerSession;
  direction: Direction | null;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const post = useCashPost();
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");
  const toSafe = direction === "to_safe";
  const mut = useMutation<unknown, Error>({
    mutationFn: () =>
      post(
        `/drawer-sessions/${drawer.id}/cash-moves`,
        { direction, amount, note: note.trim() || null },
        drawer.branch_id
      ),
    onSuccess: async () => {
      await refreshCash(queryClient);
      setAmount("");
      setNote("");
      onClose();
    },
  });
  const close = () => {
    if (mut.isPending) return;
    mut.reset();
    onClose();
  };
  return (
    <Dialog open={direction !== null} onOpenChange={(o) => !o && close()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{toSafe ? "Move cash to the safe" : "Get change from the safe"}</DialogTitle>
          <DialogDescription>
            {toSafe
              ? "Take the cash out of the drawer and put it in the safe."
              : "Take the change money out of the safe and put it in the drawer."}
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if ((paisa(amount) ?? 0n) > 0n && !mut.isPending) mut.mutate();
          }}
        >
          {mut.isError && <Alert variant="destructive">{errorText(mut.error)}</Alert>}
          <div className="space-y-1.5">
            <Label htmlFor="move-amount">Amount</Label>
            <Input
              id="move-amount"
              inputMode="decimal"
              className="h-11"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="move-note">Note (optional)</Label>
            <Input
              id="move-note"
              maxLength={500}
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={mut.isPending} onClick={close}>
              Cancel
            </Button>
            <Button type="submit" disabled={(paisa(amount) ?? 0n) <= 0n || mut.isPending}>
              {mut.isPending ? "Saving..." : "Save"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function OpenDrawer({ drawer, onClosed }: {
  drawer: DrawerSession;
  onClosed: (closed: DrawerSession) => void;
}) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const [direction, setDirection] = useState<Direction | null>(null);
  const [counting, setCounting] = useState(false);
  return (
    <Card className="max-w-xl">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          {drawer.counter_code} - {drawer.counter_name}
          <Badge variant="success">Open</Badge>
        </CardTitle>
        <CardDescription>
          Shop day {dayText(drawer.business_date)}, branch {drawer.branch_code}, opened{" "}
          {shopTime(drawer.opened_at)}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {drawer.is_day_over && (
          <Alert variant="warning">
            This shop day is over. Count the cash and close the drawer, then open it again for the
            new day.
          </Alert>
        )}
        <dl className="space-y-1 text-sm">
          <div className="flex justify-between">
            <dt className="text-muted-foreground">Change money at the start</dt>
            <dd className="tabular-nums">{formatCurrency(drawer.opening_float, symbol)}</dd>
          </div>
          {drawer.expected_cash !== null && (
            <div className="flex justify-between">
              <dt className="text-muted-foreground">Should be in the drawer now</dt>
              <dd className="tabular-nums">{formatCurrency(drawer.expected_cash, symbol)}</dd>
            </div>
          )}
        </dl>
        {hasPermission(CLOSE_DRAWER) && (
          <div className="flex flex-wrap gap-2">
            <Button className="h-11" onClick={() => setCounting(true)}>
              Close drawer
            </Button>
            <Button variant="outline" className="h-11" onClick={() => setDirection("to_safe")}>
              Move cash to safe
            </Button>
            <Button
              variant="outline"
              className="h-11"
              disabled={drawer.is_day_over}
              onClick={() => setDirection("from_safe")}
            >
              Get change from safe
            </Button>
          </div>
        )}
        <MoveDialog drawer={drawer} direction={direction} onClose={() => setDirection(null)} />
        <CloseDrawerDialog
          drawer={counting ? drawer : null}
          onClose={() => setCounting(false)}
          onDone={(closed) => {
            setCounting(false);
            onClosed(closed);
          }}
        />
      </CardContent>
    </Card>
  );
}

export function CashDrawerPage() {
  const { hasPermission, defaultBranchId, user } = useAuth();
  const { symbol } = useCurrency();
  const [closed, setClosed] = useState<DrawerSession | null>(null);
  const currentQuery = useCurrentDrawer();
  const writeBranch = resolveWriteBranch(defaultBranchId);
  const allowed = hasPermission(OPEN_DRAWER);
  const recentQuery = useQuery({
    queryKey: ["cash", "drawers", "recent"],
    queryFn: () =>
      connected(apiRequest<{ sessions: DrawerSession[] }>("/drawer-sessions?limit=100")),
    enabled: allowed,
  });
  if (!allowed) {
    return <Alert variant="destructive">Your role cannot open a cash drawer.</Alert>;
  }
  const current = currentQuery.data;
  const recent = (recentQuery.data?.sessions ?? [])
    .filter((s) => s.status === "closed" && s.opened_by === user?.id)
    .slice(0, 10);

  return (
    <div className="space-y-4">
      <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
        <Wallet className="h-5 w-5" />
        Cash Drawer
      </h1>
      {currentQuery.isError && (
        <Alert variant="destructive">{currentQuery.error.message}</Alert>
      )}
      {closed && (
        <Card className="max-w-xl">
          <CardHeader>
            <CardTitle>
              Drawer {closed.counter_code} is closed for {dayText(closed.business_date)}
            </CardTitle>
            <CardDescription>Put the counted cash in the safe.</CardDescription>
          </CardHeader>
          <CardContent>
            <ClosedDrawer drawer={closed} />
          </CardContent>
        </Card>
      )}
      {current?.session && (
        <OpenDrawer key={current.session.id} drawer={current.session} onClosed={setClosed} />
      )}
      {current && !current.session && !writeBranch && (
        <Alert>Choose one branch at the top of the page to open a cash drawer.</Alert>
      )}
      {current && !current.session && writeBranch && <OpenForm shopDay={current.shop_day} />}

      {recent.length > 0 && (
        <Card className="max-w-xl">
          <CardHeader>
            <CardTitle>My last drawers</CardTitle>
          </CardHeader>
          <CardContent className="divide-y p-0">
            {recent.map((s) => (
              <div
                key={s.id}
                className="flex flex-wrap items-center justify-between gap-2 px-6 py-2 text-sm"
              >
                <span>
                  {dayText(s.business_date)}, {s.counter_code}
                </span>
                <span className="tabular-nums">{formatCurrency(s.counted_cash, symbol)}</span>
                <DifferenceText value={s.difference ?? "0"} />
              </div>
            ))}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
