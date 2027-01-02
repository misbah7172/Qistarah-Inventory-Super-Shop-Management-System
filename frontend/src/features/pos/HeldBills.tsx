import { useMutation, useQuery, useQueryClient, type UseMutationResult } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";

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
import { useAuth } from "@/features/auth/useAuth";
import { dayText, errorText, useCashPost } from "@/features/pos/cashApi";
import { connected } from "@/features/stock-counts/countApi";
import { ApiError, apiRequest } from "@/lib/api";
import { shopDate } from "@/lib/batches";
import type { HeldBill, RecalledBill } from "@/types/api";

const HOLDS = ["pos", "holds"];

/** Waiting bills of the branch, and the requests to hold one and to take one back. */
export function useHeldBills({
  enabled = true,
  onHeld,
  onRecalled,
}: {
  enabled?: boolean;
  onHeld?: (bill: HeldBill) => void;
  onRecalled?: (bill: RecalledBill) => void;
}) {
  const { hasPermission } = useAuth();
  const queryClient = useQueryClient();
  // One each: a repeat after a lost connection must find the key of its own request.
  const postHold = useCashPost();
  const postRecall = useCashPost();
  const allowed = enabled && hasPermission("pos:hold");
  const refresh = () => queryClient.invalidateQueries({ queryKey: HOLDS });

  const list = useQuery({
    queryKey: HOLDS,
    queryFn: () => connected(apiRequest<HeldBill[]>("/pos/holds")),
    enabled: allowed,
    // Other counters hold bills too.
    refetchInterval: 30_000,
  });
  const hold = useMutation<HeldBill, Error, Record<string, unknown>>({
    mutationFn: (body) => postHold<HeldBill>("/pos/holds", body),
    onSuccess: (bill) => onHeld?.(bill),
    onSettled: refresh,
  });
  const recall = useMutation<RecalledBill, Error, HeldBill>({
    mutationFn: (bill) => postRecall<RecalledBill>(`/pos/holds/${bill.id}/recall`, {}),
    onSuccess: (bill) => onRecalled?.(bill),
    onSettled: refresh,
  });
  const remove = useMutation<void, Error, HeldBill>({
    mutationFn: (bill) =>
      connected(apiRequest<void>(`/pos/holds/${bill.id}`, { method: "DELETE" })),
    onSettled: refresh,
  });
  return { allowed, list, hold, recall, remove };
}

export function HoldDialog({
  body,
  hold,
  onClose,
}: {
  body: Record<string, unknown>;
  hold: UseMutationResult<HeldBill, Error, Record<string, unknown>>;
  onClose: () => void;
}) {
  const [label, setLabel] = useState("");
  return (
    <Dialog open onOpenChange={(open) => !open && !hold.isPending && onClose()}>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>Hold this bill</DialogTitle>
          <DialogDescription>
            It waits under a number until you take it back. The goods are not reserved.
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            hold.mutate({ ...body, label: label.trim() || null });
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="hold-label">Note (optional)</Label>
            <Input
              id="hold-label"
              autoFocus
              autoComplete="off"
              maxLength={80}
              placeholder="For example: red shirt, comes back"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
            />
          </div>
          {hold.isError && <Alert variant="destructive">{errorText(hold.error)}</Alert>}
          <DialogFooter>
            <Button type="button" variant="outline" disabled={hold.isPending} onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" disabled={hold.isPending}>
              {hold.isPending ? "Saving…" : "Hold bill"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const timeText = (moment: string) =>
  new Date(moment).toLocaleTimeString("en-GB", {
    timeZone: "Asia/Dhaka",
    hour: "2-digit",
    minute: "2-digit",
  });

export function HeldBillsDialog({
  bills,
  cartInUse,
  onClose,
}: {
  bills: ReturnType<typeof useHeldBills>;
  /** There is a bill on the screen; taking another one would lose it. */
  cartInUse: boolean;
  onClose: () => void;
}) {
  const { list, recall, remove } = bills;
  const [search, setSearch] = useState("");
  const [removing, setRemoving] = useState<string | null>(null);
  const busy = recall.isPending || remove.isPending;
  const term = search.trim().toLowerCase();
  const waiting = list.data ?? [];
  const shown = waiting.filter(
    (b) =>
      !term ||
      String(b.number) === term ||
      [b.label, b.customer_name, ...b.goods].some((v) => v?.toLowerCase().includes(term))
  );
  const today = shopDate();
  const again = recall.isError && !(recall.error instanceof ApiError) ? recall.variables : null;
  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>Bills on hold</DialogTitle>
          <DialogDescription>Prices and stock are checked again when you take one back.</DialogDescription>
        </DialogHeader>
        {cartInUse && (
          <Alert variant="warning">Finish, hold or clear the bill on the screen first.</Alert>
        )}
        {waiting.length > 0 && (
          <Input
            autoFocus
            aria-label="Find a bill by number, customer or note"
            placeholder="Number, customer or note"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && shown.length === 1 && !cartInUse && !busy) {
                e.preventDefault();
                recall.mutate(shown[0]);
              }
            }}
          />
        )}
        {[list, recall, remove].map(
          (q, i) =>
            q.isError && (
              <Alert key={i} variant="destructive">
                {errorText(q.error)}
              </Alert>
            )
        )}
        {again && (
          <Button disabled={busy} onClick={() => recall.mutate(again)}>
            Take bill {again.number} back again
          </Button>
        )}
        <ul className="divide-y rounded-md border empty:hidden">
          {shown.map((b) => (
            <li key={b.id} className="flex items-center gap-3 p-3">
              <span className="w-10 shrink-0 text-xl font-semibold tabular-nums">{b.number}</span>
              <div className="min-w-0 flex-1 text-sm">
                <div className="truncate font-medium">
                  {b.customer_name ?? "Walk-in customer"}
                  {b.label && <span className="font-normal">, {b.label}</span>}
                </div>
                <div className="truncate text-muted-foreground">
                  {b.goods.join(", ")}
                  {b.line_count > b.goods.length && ` and ${b.line_count - b.goods.length} more`}
                </div>
                <div className="text-xs text-muted-foreground">
                  {b.business_date !== today && `${dayText(b.business_date)}, `}
                  {timeText(b.held_at)}, {b.held_by_name}
                </div>
              </div>
              {removing === b.id ? (
                <div className="flex shrink-0 flex-col gap-1 sm:flex-row">
                  <Button
                    size="sm"
                    variant="destructive"
                    disabled={busy}
                    onClick={() => remove.mutate(b, { onSettled: () => setRemoving(null) })}
                  >
                    Remove
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => setRemoving(null)}>
                    Keep
                  </Button>
                </div>
              ) : (
                <div className="flex shrink-0 items-center gap-1">
                  <Button
                    aria-label={`Take back bill ${b.number}`}
                    disabled={cartInUse || busy}
                    onClick={() => recall.mutate(b)}
                  >
                    Take back
                  </Button>
                  <Button
                    size="icon"
                    variant="ghost"
                    aria-label={`Remove bill ${b.number}`}
                    disabled={busy}
                    onClick={() => setRemoving(b.id)}
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
        {list.isSuccess && shown.length === 0 && (
          <p className="py-4 text-center text-sm text-muted-foreground">
            {waiting.length === 0 ? "No bill is on hold." : "No bill matches."}
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}
