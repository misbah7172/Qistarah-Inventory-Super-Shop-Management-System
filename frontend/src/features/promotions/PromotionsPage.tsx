import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BadgePercent, Plus } from "lucide-react";
import { useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAuth } from "@/features/auth/useAuth";
import { dayText } from "@/features/pos/cashApi";
import { BelowMinimum } from "@/features/promotions/BelowMinimum";
import { OfferDialog } from "@/features/promotions/OfferDialog";
import { MANAGE, ruleText, STATUS } from "@/features/promotions/offers";
import { connected } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type { Offer, OfferCheck } from "@/types/api";

function goodsText(offer: Offer): string {
  if (offer.applies_to === "all") return "Every product";
  const named = offer.applies_to === "products" ? offer.items : offer.categories;
  const first = named.slice(0, 3).map((x) => x.name).join(", ");
  return named.length > 3 ? `${first} and ${named.length - 3} more` : first;
}

export function PromotionsPage() {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const money = (v: string) => formatCurrency(v, symbol);
  const canManage = hasPermission(MANAGE);
  const [showAll, setShowAll] = useState(false);
  const [editing, setEditing] = useState<Offer | "new" | null>(null);
  const [switching, setSwitching] = useState<Offer | null>(null);
  const query = useQuery({
    queryKey: ["promotions", "list"],
    queryFn: () => connected(apiRequest<Offer[]>("/promotions")),
    enabled: hasPermission("promotions:read"),
  });
  const all = query.data ?? [];
  const shown = all.filter((o) => showAll || o.status === "running" || o.status === "planned");

  if (!hasPermission("promotions:read")) {
    return <Alert variant="destructive">You do not have the right to see offers.</Alert>;
  }
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-semibold">
            <BadgePercent className="h-6 w-6" /> Offers
          </h1>
          <p className="text-sm text-muted-foreground">
            The counter gives them by itself. A product gets the offer that saves the customer the
            most.
          </p>
        </div>
        {canManage && (
          <Button onClick={() => setEditing("new")}>
            <Plus className="mr-2 h-4 w-4" /> New offer
          </Button>
        )}
      </div>
      <div role="group" aria-label="Which offers" className="flex gap-2">
        {[
          { all: false, label: "Running and planned" },
          { all: true, label: "All" },
        ].map((x) => (
          <Button
            key={x.label}
            size="sm"
            variant={showAll === x.all ? "default" : "outline"}
            aria-pressed={showAll === x.all}
            onClick={() => setShowAll(x.all)}
          >
            {x.label}
          </Button>
        ))}
      </div>
      {query.isError && <Alert variant="destructive">{query.error.message}</Alert>}
      <Card>
        <Table sortable>
          <TableHeader>
            <TableRow>
              <TableHead className="min-w-44">Offer</TableHead>
              <TableHead className="min-w-44">For</TableHead>
              <TableHead className="min-w-36">Days</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Bills</TableHead>
              <TableHead className="text-right">Saved by customers</TableHead>
              {canManage && <TableHead />}
            </TableRow>
          </TableHeader>
          <TableBody>
            {shown.map((o) => (
              <TableRow key={o.id}>
                <TableCell>
                  <div className="font-medium">{o.name}</div>
                  <div className="text-sm text-muted-foreground">{ruleText(o.rule, money)}</div>
                  {o.allow_extra_discount && (
                    <div className="text-xs text-muted-foreground">Other discounts allowed</div>
                  )}
                </TableCell>
                <TableCell>
                  {goodsText(o)}
                  <div className="text-xs text-muted-foreground">
                    {o.branches ? o.branches.map((b) => b.name).join(", ") : "Every branch"}
                    {o.for_price_groups && ", also price groups"}
                  </div>
                </TableCell>
                <TableCell data-sort={o.starts_on}>
                  {dayText(o.starts_on)}
                  <div className="text-xs text-muted-foreground">
                    {o.ends_on ? `until ${dayText(o.ends_on)}` : "no last day"}
                  </div>
                </TableCell>
                <TableCell>
                  <Badge variant={STATUS[o.status].variant}>{STATUS[o.status].label}</Badge>
                </TableCell>
                <TableCell className="text-right tabular-nums">{o.bill_count}</TableCell>
                <TableCell className="text-right tabular-nums" data-sort={o.saved_total}>
                  {money(o.saved_total)}
                </TableCell>
                {canManage && (
                  <TableCell className="whitespace-nowrap text-right">
                    <Button size="sm" variant="outline" onClick={() => setEditing(o)}>
                      Change
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      className="ml-1"
                      onClick={() => setSwitching(o)}
                    >
                      {o.status === "stopped" ? "Start" : "Stop"}
                    </Button>
                  </TableCell>
                )}
              </TableRow>
            ))}
            {query.data && shown.length === 0 && (
              <TableRow data-fixed>
                <TableCell colSpan={canManage ? 7 : 6} className="text-center text-muted-foreground">
                  {all.length > 0
                    ? "No offer is running or planned."
                    : canManage
                      ? "There are no offers yet. Make the first one with New offer."
                      : "There are no offers yet."}
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </Card>
      {editing && (
        <OfferDialog offer={editing === "new" ? null : editing} onClose={() => setEditing(null)} />
      )}
      {switching && <SwitchDialog offer={switching} onClose={() => setSwitching(null)} />}
    </div>
  );
}

/** Stops an offer at once, or starts a stopped one again. */
function SwitchDialog({ offer, onClose }: { offer: Offer; onClose: () => void }) {
  const queryClient = useQueryClient();
  const start = offer.status === "stopped";
  const [confirmed, setConfirmed] = useState(false);
  const checkQuery = useQuery({
    queryKey: ["promotions", "check", "start", offer.id],
    queryFn: () =>
      connected(
        apiRequest<OfferCheck>("/promotions/check", {
          method: "POST",
          body: JSON.stringify({
            rule: offer.rule,
            applies_to: offer.applies_to,
            item_ids: offer.items.map((i) => i.id),
            category_ids: offer.categories.map((c) => c.id),
            branch_ids: offer.branches?.map((b) => b.id) ?? null,
            for_price_groups: offer.for_price_groups,
          }),
        })
      ),
    enabled: start,
    gcTime: 0,
  });
  const check = checkQuery.data;
  const mut = useMutation<Offer, Error>({
    mutationFn: () =>
      connected(
        apiRequest<Offer>(`/promotions/${offer.id}/active`, {
          method: "POST",
          body: JSON.stringify({ is_active: start, confirm_below_minimum: confirmed }),
        })
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["promotions"] });
      onClose();
    },
  });
  const ready = !start || (check !== undefined && (check.below_minimum_count === 0 || confirmed));
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[92vh] max-w-xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>
            {start ? "Start" : "Stop"} "{offer.name}"?
          </DialogTitle>
          <DialogDescription>
            {start
              ? "From the next bill on, the counter gives this offer on its days."
              : "From the next bill on, goods cost their normal price. Bills that used the offer stay as they are."}
          </DialogDescription>
        </DialogHeader>
        {checkQuery.isError && <Alert variant="destructive">{checkQuery.error.message}</Alert>}
        {check && <BelowMinimum check={check} confirmed={confirmed} onConfirm={setConfirmed} />}
        {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}
        <DialogFooter>
          <Button variant="outline" disabled={mut.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant={start ? "default" : "destructive"}
            disabled={!ready || mut.isPending}
            onClick={() => mut.mutate()}
          >
            {mut.isPending ? "Saving…" : start ? "Start offer" : "Stop offer"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
