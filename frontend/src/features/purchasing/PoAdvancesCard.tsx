import { useMutation } from "@tanstack/react-query";
import { HandCoins, RotateCcw, Undo2, Wallet } from "lucide-react";
import { Fragment, useState } from "react";
import { Link } from "react-router-dom";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/features/auth/useAuth";
import {
  AdvancePaymentFields,
  advanceAmountError,
  advancePayload,
  emptyAdvanceDraft,
} from "@/features/purchasing/AdvancePaymentFields";
import { ApiError, apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import type { PurchaseOrderDetail, VendorAdvance, VendorAdvanceApplication } from "@/types/api";

const ADVANCE_STATUSES = ["ordered", "partially_received", "received"];

type Action =
  | { kind: "record" }
  | { kind: "refund"; adv: VendorAdvance }
  | { kind: "reverse"; adv: VendorAdvance }
  | { kind: "unapply"; app: VendorAdvanceApplication };

function statusVariant(s: VendorAdvance["status"]): "success" | "secondary" | "outline" {
  if (s === "open") return "success";
  if (s === "settled") return "secondary";
  return "outline";
}

export function PoAdvancesCard({
  po,
  onChanged,
}: {
  po: PurchaseOrderDetail;
  onChanged: () => void;
}) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const canAdvance = hasPermission("purchase_orders:advance");
  const [action, setAction] = useState<Action | null>(null);
  const [draft, setDraft] = useState(emptyAdvanceDraft);
  const [idemKey, setIdemKey] = useState(() => crypto.randomUUID());
  const [reason, setReason] = useState("");
  const [refundRef, setRefundRef] = useState("");
  const [actionDate, setActionDate] = useState(() => new Date().toISOString().slice(0, 10));

  const due = Number(po.amount_due);
  const canRecord =
    canAdvance && Boolean(po.vendor_id) && ADVANCE_STATUSES.includes(po.status) && due > 0;

  const mut = useMutation<VendorAdvance, ApiError, Action>({
    mutationFn: (a) => {
      if (a.kind === "record") {
        return apiRequest<VendorAdvance>(`/purchase-orders/${po.id}/advances`, {
          method: "POST",
          headers: { "Idempotency-Key": idemKey },
          body: JSON.stringify(advancePayload(draft)),
        });
      }
      if (a.kind === "refund") {
        return apiRequest<VendorAdvance>(`/vendor-advances/${a.adv.id}/refund`, {
          method: "POST",
          body: JSON.stringify({
            refund_date: actionDate || null,
            reference_number: refundRef.trim() || null,
          }),
        });
      }
      if (a.kind === "reverse") {
        return apiRequest<VendorAdvance>(`/vendor-advances/${a.adv.id}/reverse`, {
          method: "POST",
          body: JSON.stringify({ reason: reason.trim(), reversal_date: actionDate || null }),
        });
      }
      return apiRequest<VendorAdvance>(`/vendor-advances/applications/${a.app.id}/reverse`, {
        method: "POST",
        body: JSON.stringify({ reversal_date: actionDate || null }),
      });
    },
    onSuccess: () => {
      setAction(null);
      setIdemKey(crypto.randomUUID());
      onChanged();
    },
  });

  const open = (a: Action) => {
    mut.reset();
    setDraft(emptyAdvanceDraft());
    setReason("");
    setRefundRef("");
    setActionDate(new Date().toISOString().slice(0, 10));
    setAction(a);
  };

  if (po.status === "draft" && po.advances.length === 0) return null;

  const recordError = action?.kind === "record" ? advanceAmountError(draft.amount, due) : null;
  const confirmDisabled =
    mut.isPending ||
    (action?.kind === "record" && recordError !== null) ||
    (action?.kind === "reverse" && reason.trim().length < 3);

  // Order total, settlement position and Due are null without costs:read (shown as "—").
  const paidOnBills =
    po.bills_settled === null || po.advance_applied === null
      ? null
      : String(Number(po.bills_settled) - Number(po.advance_applied));
  const stats: Array<[string, string | null]> = [
    ["Order total", po.total_cost],
    ["Advance paid", po.advance_paid],
    ["Applied to bills", po.advance_applied],
    ["Unused advance", po.advance_available],
    ["Paid on bills", paidOnBills],
    ["Due", po.amount_due],
  ];

  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <Wallet className="h-4 w-4" />
          Payments &amp; Advances
        </CardTitle>
        {canRecord && (
          <Button size="sm" onClick={() => open({ kind: "record" })}>
            <HandCoins className="h-3.5 w-3.5" />
            Record Advance
          </Button>
        )}
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          {stats.map(([label, value]) => (
            <div key={label} className="rounded-md border px-3 py-2">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="truncate font-mono text-sm font-semibold">
                {formatCurrency(value, symbol)}
              </dd>
            </div>
          ))}
        </dl>

        {po.advances.length > 0 && (
          <Table sortable>
            <TableHeader>
              <TableRow>
                <TableHead>Advance</TableHead>
                <TableHead>Date</TableHead>
                <TableHead>Paid from</TableHead>
                <TableHead className="text-right">Amount</TableHead>
                <TableHead className="text-right">Applied</TableHead>
                <TableHead className="text-right">Refunded</TableHead>
                <TableHead className="text-right">Unused</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="text-right" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {po.advances.map((adv) => {
                const unused = Number(adv.amount_available);
                const untouched =
                  Number(adv.amount_applied) === 0 && Number(adv.amount_refunded) === 0;
                return (
                  <Fragment key={adv.id}>
                    <TableRow>
                      <TableCell>
                        <div className="font-mono text-xs font-semibold">{adv.advance_number}</div>
                        {adv.reference_number && (
                          <div className="text-xs text-muted-foreground">
                            {adv.reference_number}
                          </div>
                        )}
                      </TableCell>
                      <TableCell className="font-mono text-xs">{adv.advance_date}</TableCell>
                      <TableCell className="text-xs">{adv.payment_account_name}</TableCell>
                      <TableCell className="text-right font-mono">
                        {formatCurrency(adv.amount, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatCurrency(adv.amount_applied, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono text-xs">
                        {formatCurrency(adv.amount_refunded, symbol)}
                      </TableCell>
                      <TableCell className="text-right font-mono font-semibold">
                        {formatCurrency(adv.amount_available, symbol)}
                      </TableCell>
                      <TableCell>
                        <Badge variant={statusVariant(adv.status)} className="capitalize">
                          {adv.status}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-right">
                        {canAdvance && adv.status !== "reversed" && (
                          <div className="flex justify-end gap-1">
                            {unused > 0 && !adv.refund_journal_entry_id && (
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => open({ kind: "refund", adv })}
                              >
                                Refund
                              </Button>
                            )}
                            {untouched && (
                              <Button
                                size="sm"
                                variant="ghost"
                                className="text-destructive"
                                onClick={() => open({ kind: "reverse", adv })}
                              >
                                <RotateCcw className="h-3.5 w-3.5" />
                                Reverse
                              </Button>
                            )}
                          </div>
                        )}
                      </TableCell>
                    </TableRow>
                    {adv.applications.map((ap) => (
                      <TableRow key={ap.id} data-detail="" className="bg-muted/30 text-xs">
                        <TableCell colSpan={3} className="pl-8 text-muted-foreground">
                          Applied to bill{" "}
                          <Link to={`/bills?billId=${ap.bill_id}`} className="font-mono hover:underline">
                            {ap.bill_number}
                          </Link>{" "}
                          on {ap.application_date}
                        </TableCell>
                        <TableCell className="text-right font-mono">
                          <span className={ap.is_reversed ? "line-through" : ""}>
                            {formatCurrency(ap.amount, symbol)}
                          </span>
                        </TableCell>
                        <TableCell colSpan={4}>
                          {ap.is_reversed && <Badge variant="outline">Un-applied</Badge>}
                        </TableCell>
                        <TableCell className="text-right">
                          {canAdvance && !ap.is_reversed && (
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => open({ kind: "unapply", app: ap })}
                            >
                              <Undo2 className="h-3.5 w-3.5" />
                              Un-apply
                            </Button>
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </Fragment>
                );
              })}
            </TableBody>
          </Table>
        )}
      </CardContent>

      <Dialog open={action !== null} onOpenChange={(o) => !o && setAction(null)}>
        <DialogContent className={action?.kind === "record" ? "max-w-3xl" : "max-w-lg"}>
          <DialogHeader>
            <DialogTitle>
              {action?.kind === "record" && `Record advance — ${po.po_number}`}
              {action?.kind === "refund" && `Refund unused advance — ${action.adv.advance_number}`}
              {action?.kind === "reverse" && `Reverse advance — ${action.adv.advance_number}`}
              {action?.kind === "unapply" && `Un-apply advance from ${action.app.bill_number}`}
            </DialogTitle>
            <DialogDescription>
              {action?.kind === "record" &&
                `Up to ${formatCurrency(due, symbol)} can still be advanced on this order.`}
              {action?.kind === "refund" &&
                `Records ${formatCurrency(action.adv.amount_available, symbol)} returned by the vendor into ${action.adv.payment_account_name}.`}
              {action?.kind === "reverse" &&
                "For an advance entered by mistake: posts the opposite entry and returns the money to the bank account."}
              {action?.kind === "unapply" &&
                `${formatCurrency(action.app.amount, symbol)} goes back to the advance and the bill becomes unpaid by that amount.`}
            </DialogDescription>
          </DialogHeader>
          {mut.isError && <Alert variant="destructive">{mut.error.message}</Alert>}

          {action?.kind === "record" ? (
            <div className="space-y-2">
              <AdvancePaymentFields value={draft} onChange={setDraft} max={due} />
              {draft.amount && recordError && (
                <p className="text-sm text-destructive">{recordError}</p>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              <div className="space-y-1">
                <Label>Date</Label>
                <Input
                  type="date"
                  value={actionDate}
                  onChange={(e) => setActionDate(e.target.value)}
                />
              </div>
              {action?.kind === "refund" && (
                <div className="space-y-1">
                  <Label>Reference</Label>
                  <Input value={refundRef} onChange={(e) => setRefundRef(e.target.value)} />
                </div>
              )}
              {action?.kind === "reverse" && (
                <div className="space-y-1">
                  <Label>Reason *</Label>
                  <Textarea value={reason} onChange={(e) => setReason(e.target.value)} />
                </div>
              )}
            </div>
          )}

          <DialogFooter>
            <Button variant="outline" onClick={() => setAction(null)}>
              Cancel
            </Button>
            <Button
              variant={action?.kind === "reverse" ? "destructive" : "default"}
              disabled={confirmDisabled}
              onClick={() => action && mut.mutate(action)}
            >
              {mut.isPending
                ? "Saving..."
                : action?.kind === "record"
                  ? "Pay Advance"
                  : action?.kind === "refund"
                    ? "Record Refund"
                    : action?.kind === "reverse"
                      ? "Reverse Advance"
                      : "Un-apply"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
