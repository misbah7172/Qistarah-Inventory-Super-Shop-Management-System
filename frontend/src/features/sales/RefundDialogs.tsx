import { useMutation } from "@tanstack/react-query";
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
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { errorText, useCashPost, usePaymentModes } from "@/features/pos/cashApi";
import { connected } from "@/features/stock-counts/countApi";
import { apiRequest } from "@/lib/api";
import { useCurrency } from "@/lib/currency";
import { fromScaled, toScaled } from "@/lib/units";
import type { CustomerRefund, SalesReturnOut } from "@/types/api";

/** Gives the customer money for credit that a return left over. */
export function RefundDialog({
  target,
  onClose,
  onDone,
}: {
  target: SalesReturnOut;
  onClose: () => void;
  onDone: () => void;
}) {
  const { symbol } = useCurrency();
  const post = useCashPost();
  const modes = usePaymentModes().data ?? [];
  const left = toScaled(target.credit_left, 4) ?? 0n;
  const [modeId, setModeId] = useState("");
  const [amount, setAmount] = useState(fromScaled(left, 4));
  const [reference, setReference] = useState("");
  const mode = modes.find((m) => m.id === modeId);
  const value = toScaled(amount, 4);
  const valid =
    mode !== undefined &&
    value !== null &&
    value > 0n &&
    value <= left &&
    (!mode.requires_reference || reference.trim() !== "");
  const refundMut = useMutation<SalesReturnOut, Error>({
    mutationFn: () =>
      post<SalesReturnOut>(
        `/sales/returns/${target.id}/refund`,
        {
          payment_mode_id: modeId,
          amount: amount.trim(),
          reference: reference.trim() || null,
        },
        target.branch_id ?? undefined
      ),
    onSuccess: onDone,
  });
  return (
    <Dialog open onOpenChange={(open) => !open && !refundMut.isPending && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Give money back for {target.return_number}</DialogTitle>
          <DialogDescription>
            {target.customer_name} has {formatCurrency(target.credit_left, symbol)} of credit left
            from this return. Cash comes out of your open cash drawer, or out of the safe when you
            have none.
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (valid && !refundMut.isPending) refundMut.mutate();
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="refund-mode">Give back by</Label>
            <Select id="refund-mode" value={modeId} onChange={(e) => setModeId(e.target.value)}>
              <option value="">Choose...</option>
              {modes.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="refund-amount">Amount</Label>
            <Input
              id="refund-amount"
              inputMode="decimal"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
            {value !== null && value > left && (
              <p className="text-sm text-destructive">That is more than the credit.</p>
            )}
          </div>
          {mode && mode.kind !== "cash" && (
            <div className="space-y-1">
              <Label htmlFor="refund-reference">
                Transaction ID{mode.requires_reference ? " *" : ""}
              </Label>
              <Input
                id="refund-reference"
                maxLength={64}
                value={reference}
                onChange={(e) => setReference(e.target.value)}
              />
            </div>
          )}
          {refundMut.isError && (
            <Alert variant="destructive">{errorText(refundMut.error)}</Alert>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={refundMut.isPending}
              onClick={onClose}
            >
              Cancel
            </Button>
            <Button type="submit" disabled={!valid || refundMut.isPending}>
              {refundMut.isPending ? "Saving…" : "Give money back"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** A refund that was a mistake: the money comes back in, the credit is free again. */
export function ReverseRefundDialog({
  refund,
  onClose,
  onDone,
}: {
  refund: CustomerRefund;
  onClose: () => void;
  onDone: () => void;
}) {
  const { symbol } = useCurrency();
  const [reason, setReason] = useState("");
  const reverseMut = useMutation<SalesReturnOut, Error>({
    mutationFn: () =>
      connected(
        apiRequest<SalesReturnOut>(`/sales/refunds/${refund.id}/reverse`, {
          method: "POST",
          body: JSON.stringify({ reason: reason.trim() }),
        })
      ),
    onSuccess: onDone,
  });
  return (
    <Dialog open onOpenChange={(open) => !open && !reverseMut.isPending && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Undo refund {refund.refund_number}?</DialogTitle>
          <DialogDescription>
            {formatCurrency(refund.amount, symbol)} ({refund.payment_mode_name}) counts as money of
            the shop again, and the customer has the credit again. Only for a refund that did not
            happen.
          </DialogDescription>
        </DialogHeader>
        {reverseMut.isError && <Alert variant="destructive">{reverseMut.error.message}</Alert>}
        <Textarea
          aria-label="Reason"
          placeholder="Reason"
          maxLength={500}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <DialogFooter>
          <Button variant="outline" disabled={reverseMut.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="destructive"
            disabled={reason.trim().length < 3 || reverseMut.isPending}
            onClick={() => reverseMut.mutate()}
          >
            Undo refund
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
