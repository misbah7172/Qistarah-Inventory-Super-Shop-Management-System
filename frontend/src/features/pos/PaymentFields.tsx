import { Plus, Trash2 } from "lucide-react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { KEEP_CREDIT, type Payments } from "@/features/pos/payments";
import { useCurrency } from "@/lib/currency";
import { fromScaled } from "@/lib/units";

export function AmountRow({
  label,
  value,
  strong,
}: {
  label: string;
  value: string;
  strong?: boolean;
}) {
  return (
    <div className={`flex justify-between gap-2 text-sm ${strong ? "font-semibold" : ""}`}>
      <span>{label}</span>
      <span className="tabular-nums">{value}</span>
    </div>
  );
}

/** Method, amount and transaction ID of each payment. */
export function PaymentFields({ pay }: { pay: Payments }) {
  const { modes, entered, rest, blanks, later, isRefund } = pay;
  const single = entered.length === 1;
  return (
    <div className="space-y-2">
      {entered.map((p, index) => (
        <div key={p.key} className={single ? "space-y-2" : "space-y-2 rounded-md border p-2"}>
          {single ? (
            <div className="space-y-1">
              <Label>{isRefund ? "Give back by" : "Payment"}</Label>
              <div
                role="group"
                aria-label={isRefund ? "Give back by" : "Payment method"}
                className="grid grid-cols-2 gap-2"
              >
                {modes.map((m) => (
                  <Button
                    key={m.id}
                    type="button"
                    variant={m.id === p.mode?.id ? "default" : "outline"}
                    aria-pressed={m.id === p.mode?.id}
                    className="h-11"
                    onClick={() => pay.setPart(p.key, { modeId: m.id })}
                  >
                    {m.name}
                  </Button>
                ))}
              </div>
            </div>
          ) : (
            <div className="flex gap-2">
              <Select
                aria-label={`Method of payment ${index + 1}`}
                value={p.mode?.id ?? ""}
                onChange={(e) => pay.setPart(p.key, { modeId: e.target.value })}
              >
                {modes.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </Select>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Remove payment ${index + 1}`}
                onClick={() => pay.removePart(p.key)}
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </div>
          )}
          {(!single || later) && (
            <div className="space-y-1">
              <Label htmlFor={`amount-${p.key}`}>{later ? "Paid now" : "Amount"}</Label>
              <Input
                id={`amount-${p.key}`}
                inputMode="decimal"
                placeholder={
                  later ? "0" : blanks === 1 && p.blank && rest > 0n ? fromScaled(rest, 2) : ""
                }
                value={p.amount}
                onChange={(e) => pay.setPart(p.key, { amount: e.target.value })}
              />
            </div>
          )}
          {p.mode &&
            p.mode.kind !== "cash" &&
            p.mode.kind !== KEEP_CREDIT &&
            !(later && p.blank) && (
              <div className="space-y-1">
                <Label htmlFor={`trx-${p.key}`}>
                  Transaction ID{p.mode.requires_reference ? " *" : ""}
                </Label>
                <Input
                  id={`trx-${p.key}`}
                  maxLength={64}
                  value={p.reference}
                  onChange={(e) => pay.setPart(p.key, { reference: e.target.value })}
                />
              </div>
            )}
        </div>
      ))}
      {entered.length < 10 && modes.length > 1 && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="w-full"
          onClick={pay.addPart}
        >
          <Plus className="mr-1 h-4 w-4" />{" "}
          {!single ? "Add a payment" : isRefund ? "Split the amount" : "Split payment"}
        </Button>
      )}
    </div>
  );
}

/** What the customer hands over, and the change. */
export function CashReceived({ pay }: { pay: Payments }) {
  const { symbol } = useCurrency();
  if (pay.cashAmount <= 0n) return null;
  return (
    <div className="space-y-1">
      <Label htmlFor="cash-received">Cash received</Label>
      <Input
        id="cash-received"
        inputMode="decimal"
        placeholder={fromScaled(pay.cashAmount, 2)}
        value={pay.received}
        onChange={(e) => pay.setReceived(e.target.value)}
      />
      {pay.change !== null && pay.change >= 0n && (
        <AmountRow
          label="Change"
          value={formatCurrency(fromScaled(pay.change, 2), symbol)}
          strong
        />
      )}
    </div>
  );
}
