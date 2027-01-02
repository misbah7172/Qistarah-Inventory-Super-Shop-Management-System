import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { errorText, paisa, refreshCash, useCashPost } from "@/features/pos/cashApi";
import { useCurrency } from "@/lib/currency";
import { fromScaled } from "@/lib/units";
import type { DrawerSession, MethodTotal } from "@/types/api";

const NOTES = [1000, 500, 200, 100, 50, 20, 10, 5, 2, 1];

/** "Short ৳10.00", "Over ৳5.00" or "Exact". */
export function DifferenceText({ value }: { value: string }) {
  const { symbol } = useCurrency();
  const amount = Number(value);
  if (amount === 0) return <span className="font-medium text-emerald-700">Exact</span>;
  const text = formatCurrency(value.replace("-", ""), symbol);
  return (
    <span className={amount < 0 ? "font-medium text-destructive" : "font-medium text-amber-700"}>
      {amount < 0 ? "Short" : "Over"} {text}
    </span>
  );
}

export function MethodTable({ methods }: { methods: MethodTotal[] }) {
  const { symbol } = useCurrency();
  if (methods.length === 0) {
    return <p className="text-sm text-muted-foreground">No payments from customers.</p>;
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Payment method</TableHead>
          <TableHead className="text-right">Payments</TableHead>
          <TableHead className="text-right">Amount</TableHead>
          <TableHead className="text-right">Given back</TableHead>
          <TableHead className="text-right">Charge</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {methods.map((m) => (
          <TableRow key={m.payment_mode_id ?? "none"}>
            <TableCell>{m.name}</TableCell>
            <TableCell className="text-right tabular-nums">{m.count}</TableCell>
            <TableCell className="text-right tabular-nums">
              {formatCurrency(m.amount, symbol)}
            </TableCell>
            <TableCell className="text-right tabular-nums">
              {Number(m.refunded) === 0 ? "–" : formatCurrency(m.refunded, symbol)}
            </TableCell>
            <TableCell className="text-right tabular-nums">
              {Number(m.charge) === 0 ? "–" : formatCurrency(m.charge, symbol)}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function CloseForm({ drawer, onDone }: {
  drawer: DrawerSession;
  onDone: (closed: DrawerSession) => void;
}) {
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const post = useCashPost();
  const [byNotes, setByNotes] = useState(true);
  const [counts, setCounts] = useState<Record<string, string>>({});
  const [typed, setTyped] = useState("");
  const [note, setNote] = useState("");

  const entered = NOTES.map((n) => ({ note: n, text: (counts[n] ?? "").trim() }));
  const wrong = entered.some((e) => e.text !== "" && !/^\d{1,6}$/.test(e.text));
  const total = byNotes
    ? wrong || entered.every((e) => e.text === "")
      ? null
      : entered.reduce((sum, e) => sum + BigInt(e.note * 100) * BigInt(e.text || "0"), 0n)
    : paisa(typed);

  const closeMut = useMutation<DrawerSession, Error>({
    mutationFn: () =>
      post<DrawerSession>(
        `/drawer-sessions/${drawer.id}/close`,
        {
          counted_cash: fromScaled(total ?? 0n, 2),
          denominations: byNotes
            ? Object.fromEntries(
                entered.filter((e) => Number(e.text) > 0).map((e) => [e.note, e.text])
              )
            : null,
          note: note.trim() || null,
        },
        drawer.branch_id
      ),
    onSuccess: async (closed) => {
      await refreshCash(queryClient);
      onDone(closed);
    },
  });

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (total !== null && !closeMut.isPending) closeMut.mutate();
      }}
    >
      {closeMut.isError && <Alert variant="destructive">{errorText(closeMut.error)}</Alert>}
      <fieldset disabled={closeMut.isPending} className="min-w-0 space-y-4">
        {byNotes ? (
          <div className="grid grid-cols-2 gap-x-6 gap-y-2">
            {NOTES.map((n) => (
              <div key={n} className="flex items-center gap-2">
                <Label htmlFor={`note-${n}`} className="w-16 text-right tabular-nums">
                  {symbol}
                  {n} ×
                </Label>
                <Input
                  id={`note-${n}`}
                  inputMode="numeric"
                  className="h-10 w-20 text-center"
                  value={counts[n] ?? ""}
                  onChange={(e) => setCounts((c) => ({ ...c, [n]: e.target.value }))}
                />
              </div>
            ))}
          </div>
        ) : (
          <div className="space-y-1.5">
            <Label htmlFor="counted-cash">Counted cash</Label>
            <Input
              id="counted-cash"
              inputMode="decimal"
              className="h-11"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
            />
          </div>
        )}
        <button
          type="button"
          className="text-sm text-primary underline"
          onClick={() => setByNotes((v) => !v)}
        >
          {byNotes ? "Type the total instead" : "Count notes and coins instead"}
        </button>
        <div className="flex justify-between rounded-md bg-muted p-3 text-lg font-semibold">
          <span>Counted</span>
          <span className="tabular-nums">
            {total === null ? "–" : formatCurrency(fromScaled(total, 2), symbol)}
          </span>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="close-note">Note (optional)</Label>
          <Input
            id="close-note"
            maxLength={500}
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </div>
      </fieldset>
      <DialogFooter>
        <Button type="submit" className="h-11" disabled={total === null || closeMut.isPending}>
          {closeMut.isPending ? "Closing..." : "Close drawer"}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** Count the cash first; the difference is shown after the drawer is closed. */
export function CloseDrawerDialog({ drawer, onClose, onDone }: {
  drawer: DrawerSession | null;
  onClose: () => void;
  onDone: (closed: DrawerSession) => void;
}) {
  return (
    <Dialog open={drawer !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[92vh] max-w-md overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Close cash drawer {drawer?.counter_code}</DialogTitle>
          <DialogDescription>
            Count all the cash in the drawer and put it in the safe. You see afterwards if it is
            short or over.
          </DialogDescription>
        </DialogHeader>
        {drawer && <CloseForm key={drawer.id} drawer={drawer} onDone={onDone} />}
      </DialogContent>
    </Dialog>
  );
}

/** What a closed drawer had, for the person who closed it. */
export function ClosedDrawer({ drawer }: { drawer: DrawerSession }) {
  const { symbol } = useCurrency();
  const rows: [string, React.ReactNode][] = [
    ["Counted", formatCurrency(drawer.counted_cash, symbol)],
    ["Should be", formatCurrency(drawer.expected_cash, symbol)],
    ["Result", <DifferenceText key="d" value={drawer.difference ?? "0"} />],
  ];
  return (
    <div className="space-y-4">
      <dl className="max-w-xs space-y-1 text-sm">
        {rows.map(([label, value]) => (
          <div key={label} className="flex justify-between">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      <MethodTable methods={drawer.methods ?? []} />
    </div>
  );
}

/** Asks for a reason before a drawer or a day is opened again. */
export function ReopenDialog({ target, onClose }: {
  target: { title: string; description: string; path: string; branchId: string } | null;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const post = useCashPost();
  const [reason, setReason] = useState("");
  const mut = useMutation<unknown, Error, NonNullable<typeof target>>({
    mutationFn: (t) => post(t.path, { reason: reason.trim() }, t.branchId),
    onSuccess: async () => {
      await refreshCash(queryClient);
      setReason("");
      onClose();
    },
  });
  const close = () => {
    if (mut.isPending) return;
    mut.reset();
    onClose();
  };
  return (
    <Dialog open={target !== null} onOpenChange={(o) => !o && close()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{target?.title}</DialogTitle>
          <DialogDescription>{target?.description}</DialogDescription>
        </DialogHeader>
        {mut.isError && <Alert variant="destructive">{errorText(mut.error)}</Alert>}
        <div className="space-y-1.5">
          <Label htmlFor="reopen-reason">Reason *</Label>
          <Input
            id="reopen-reason"
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <DialogFooter>
          <Button variant="outline" disabled={mut.isPending} onClick={close}>
            Cancel
          </Button>
          <Button
            disabled={reason.trim().length < 3 || mut.isPending}
            onClick={() => target && mut.mutate(target)}
          >
            {mut.isPending ? "Saving..." : "Reopen"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
