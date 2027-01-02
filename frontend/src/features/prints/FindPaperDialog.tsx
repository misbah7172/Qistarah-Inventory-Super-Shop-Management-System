import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/features/auth/useAuth";
import { paperMoment } from "@/features/prints/paperText";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type { Printable } from "@/types/api";

/** Find a bill or a return to print it again. */
export function FindPaperDialog({
  onPick,
  onClose,
}: {
  onPick: (found: Printable) => void;
  onClose: () => void;
}) {
  const { symbol } = useCurrency();
  const anyDay = useAuth().hasPermission("sales:print");
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const list = useQuery<Printable[], Error>({
    queryKey: ["prints", search],
    staleTime: 0,
    queryFn: () => apiRequest<Printable[]>(`/prints?search=${encodeURIComponent(search)}`),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (typed.trim() === search) void list.refetch();
    else setSearch(typed.trim());
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[92vh] max-w-xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Print a bill again</DialogTitle>
          <DialogDescription>
            {anyDay
              ? "Bills and returns of this branch, the latest first."
              : "Bills and returns of today. For an older one, ask a manager."}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex gap-2">
          <Input
            autoFocus
            aria-label="Find a bill by number, customer or phone"
            placeholder="End of the number, customer or phone"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
          <Button type="submit" variant="outline">
            Search
          </Button>
        </form>
        {list.isError && <Alert variant="destructive">{list.error instanceof ApiError ? list.error.message : "No connection. Press Search to try again."}</Alert>}
        {list.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
        <ul className="divide-y rounded-md border empty:hidden">
          {(list.data ?? []).map((p) => (
            <li key={p.id} className="flex items-center gap-3 p-3">
              <div className="min-w-0 flex-1 text-sm">
                <div className="flex flex-wrap items-center gap-2 font-medium">
                  {p.number}
                  {p.kind === "return" && <Badge variant="outline">Return</Badge>}
                  {p.is_cancelled && <Badge variant="destructive">Cancelled</Badge>}
                </div>
                <div className="truncate text-muted-foreground">{p.customer_name}</div>
                <div className="text-xs text-muted-foreground">
                  {paperMoment(p.made_at)}
                  {p.print_count > 0 ? ", printed before" : ", not printed yet"}
                </div>
              </div>
              <span className="shrink-0 text-sm font-semibold tabular-nums">
                {formatCurrency(p.total, symbol)}
              </span>
              <Button
                size="sm"
                className="shrink-0"
                aria-label={`Open ${p.number}`}
                onClick={() => onPick(p)}
              >
                Open
              </Button>
            </li>
          ))}
        </ul>
        {list.isSuccess && list.data.length === 0 && (
          <p className="py-4 text-center text-sm text-muted-foreground">
            {search ? "Nothing matches." : anyDay ? "There is no bill yet." : "No bill today yet."}
          </p>
        )}
      </DialogContent>
    </Dialog>
  );
}
