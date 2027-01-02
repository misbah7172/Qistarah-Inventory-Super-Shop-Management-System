import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Minus, Plus, Undo2 } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";

import { BatchChooser, StockBatchChooser } from "@/components/common/BatchPicker";
import { formatCurrency } from "@/components/common/StockStatusBadge";
import { UnitPicker, useItemUnits } from "@/components/common/UnitPicker";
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
import { useAuth } from "@/features/auth/useAuth";
import { ApprovalDialog, ApprovalNotice } from "@/features/pos/Approval";
import { dayText, errorText, useCashPost } from "@/features/pos/cashApi";
import { CHECKOUT } from "@/features/pos/payments";
import type { ReturnPick } from "@/features/pos/returns";
import { connected } from "@/features/stock-counts/countApi";
import { ApiError, apiRequest } from "@/lib/api";
import { chosenBody, chosenProblem, type ChosenBatches } from "@/lib/batches";
import { useCurrency } from "@/lib/currency";
import {
  entryUnit,
  formatQuantity,
  lineFields,
  maxInUnit,
  quantityInUnit,
  quantityText,
  stepQuantity,
  toScaled,
  type LineUnit,
} from "@/lib/units";
import type {
  CancelledBill,
  CounterBill,
  CounterBillDetail,
  PosApproval,
  SalesInvoiceLineOut,
} from "@/types/api";

interface Picked {
  quantity: string;
  unit: LineUnit;
  condition: "good_condition" | "damaged" | "defective";
  serials: string[];
  batches: ChosenBatches;
}

const REASONS = ["Wrong size or colour", "Customer changed their mind", "Damaged or not working"];

/** The unit of the sale, or the base unit when what is left does not fit into it. */
function startUnit(line: SalesInvoiceLineOut): LineUnit {
  const unit = entryUnit(line.entry);
  return quantityInUnit(line.quantity_returnable, unit) === null ? null : unit;
}

const nothing = (line: SalesInvoiceLineOut): Picked => ({
  quantity: "",
  unit: startUnit(line),
  condition: "good_condition",
  serials: [],
  batches: null,
});

interface ReturnGoodsDialogProps {
  /** Chosen before: to change the choice. */
  bill: CounterBillDetail | null;
  onClose: () => void;
  onPicked: (pick: ReturnPick) => void;
}

/** Find the old bill and choose what comes back, or cancel the whole bill. */
export function ReturnGoodsDialog({ bill: first, onClose, onPicked }: ReturnGoodsDialogProps) {
  const [bill, setBill] = useState<CounterBillDetail | null>(first);
  const [cancelling, setCancelling] = useState(false);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[92vh] max-w-2xl overflow-y-auto">
        {bill === null ? (
          <FindBill onFound={setBill} />
        ) : cancelling ? (
          <CancelBill bill={bill} onBack={() => setCancelling(false)} onClose={onClose} />
        ) : (
          <ChooseGoods
            bill={bill}
            onBack={() => setBill(null)}
            onCancelBill={() => setCancelling(true)}
            onPicked={onPicked}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function FindBill({ onFound }: { onFound: (bill: CounterBillDetail) => void }) {
  const { symbol } = useCurrency();
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const term = typed.trim();
  useEffect(() => {
    const timer = setTimeout(() => setSearch(term), 250);
    return () => clearTimeout(timer);
  }, [term]);
  const list = useQuery({
    queryKey: ["pos", "bills", search],
    queryFn: () =>
      connected(apiRequest<CounterBill[]>(`/pos/bills?search=${encodeURIComponent(search)}`)),
    gcTime: 0,
  });
  const openMut = useMutation<CounterBillDetail, Error, string>({
    mutationFn: (id) => connected(apiRequest<CounterBillDetail>(`/pos/bills/${id}`)),
    onSuccess: onFound,
  });
  const found = search === term ? list.data : undefined;
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (found?.length === 1 && !openMut.isPending) openMut.mutate(found[0].id);
  };
  return (
    <>
      <DialogHeader>
        <DialogTitle>Return, exchange or cancel</DialogTitle>
        <DialogDescription>
          Goods come back with their bill. Type the last digits of the bill number, or the name or
          phone of the customer.
        </DialogDescription>
      </DialogHeader>
      <form onSubmit={onSubmit}>
        <Input
          autoFocus
          autoComplete="off"
          aria-label="Bill number, customer or phone"
          placeholder="Bill number, customer or phone"
          maxLength={80}
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
      </form>
      {[list, openMut].map(
        (q, i) =>
          q.isError && (
            <Alert key={i} variant="destructive">
              {q.error.message}
            </Alert>
          )
      )}
      {!term && (found?.length ?? 0) > 0 && (
        <p className="text-sm text-muted-foreground">Latest bills</p>
      )}
      <ul className="divide-y rounded-md border empty:hidden">
        {(found ?? []).map((b) => (
          <li key={b.id}>
            <button
              type="button"
              disabled={openMut.isPending}
              className="flex w-full items-center justify-between gap-3 p-3 text-left text-sm hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
              onClick={() => openMut.mutate(b.id)}
            >
              <span className="min-w-0">
                <span className="block font-medium">{b.invoice_number}</span>
                <span className="block truncate text-muted-foreground">
                  {dayText(b.invoice_date)}, {b.customer_name}, {b.line_count}{" "}
                  {b.line_count === 1 ? "product" : "products"}
                </span>
              </span>
              <span className="shrink-0 font-medium tabular-nums">
                {formatCurrency(b.total, symbol)}
              </span>
            </button>
          </li>
        ))}
      </ul>
      {found?.length === 0 && (
        <p className="py-4 text-center text-sm text-muted-foreground">
          {term ? "No bill of this branch matches." : "No bills yet."}
        </p>
      )}
    </>
  );
}

function BillHead({ bill }: { bill: CounterBillDetail }) {
  const { symbol } = useCurrency();
  const { invoice } = bill;
  const open = Number(invoice.balance_due);
  return (
    <div className="space-y-0.5 text-sm text-muted-foreground">
      <p>
        {dayText(invoice.invoice_date)}
        {bill.days_since > 0 &&
          ` (${bill.days_since} ${bill.days_since === 1 ? "day" : "days"} ago)`}
        , {invoice.customer_name}
      </p>
      <p>
        Total {formatCurrency(invoice.total, symbol)}
        {bill.payments.length > 0 &&
          `, paid: ${bill.payments
            .map((p) => `${p.name} ${formatCurrency(p.amount, symbol)}`)
            .join(", ")}`}
        {open > 0 && `, still owed: ${formatCurrency(invoice.balance_due, symbol)}`}
      </p>
    </div>
  );
}

function ChooseGoods({
  bill,
  onBack,
  onCancelBill,
  onPicked,
}: {
  bill: CounterBillDetail;
  onBack: () => void;
  onCancelBill: () => void;
  onPicked: (pick: ReturnPick) => void;
}) {
  const { invoice } = bill;
  const open = invoice.lines.filter((l) => Number(l.quantity_returnable) > 0);
  const [picked, setPicked] = useState<Record<string, Picked>>({});
  const [reason, setReason] = useState("");
  const units = useItemUnits(
    open.map((l) => l.item_id),
    true
  );
  const of = (line: SalesInvoiceLineOut) => picked[line.id] ?? nothing(line);
  const change = (line: SalesInvoiceLineOut, patch: Partial<Picked>) =>
    setPicked((all) => ({ ...all, [line.id]: { ...(all[line.id] ?? nothing(line)), ...patch } }));
  const count = (line: SalesInvoiceLineOut) =>
    line.is_serialized ? String(of(line).serials.length) : of(line).quantity.trim();

  const chosen = open.filter((l) => count(l) !== "" && Number(count(l)) !== 0);
  const wrong = chosen.filter((l) => {
    const amount = toScaled(count(l), 4);
    const most = toScaled(quantityText(maxInUnit(l.quantity_returnable, of(l).unit)), 4);
    return amount === null || most === null || amount > most;
  });
  const badBatches = chosen.some((l) => chosenProblem(of(l).batches, count(l)) !== null);
  const all = () =>
    setPicked((now) =>
      Object.fromEntries(
        open.map((l) => {
          const line = now[l.id] ?? nothing(l);
          const unit = startUnit(l);
          return [
            l.id,
            {
              ...line,
              unit,
              quantity: quantityText(maxInUnit(l.quantity_returnable, unit)),
              batches: null,
            },
          ];
        })
      )
    );
  const ready =
    chosen.length > 0 && wrong.length === 0 && !badBatches && reason.trim().length >= 3;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    onPicked({
      bill,
      reason: reason.trim(),
      goods: chosen.map((l) => ({
        lineId: l.id,
        name: l.item_name,
        quantity: `${count(l)} ${of(l).unit?.unit_code ?? l.unit_of_measure}`,
        isGood: of(l).condition === "good_condition",
      })),
      lines: chosen.map((l) => ({
        sales_invoice_line_id: l.id,
        ...lineFields(
          { unit: of(l).unit, quantity: count(l) },
          { quantity: "quantity", price: "unit_price" }
        ),
        condition: of(l).condition,
        serial_numbers: of(l).serials,
        batches: chosenBody(of(l).batches),
      })),
    });
  };

  return (
    <form className="space-y-4" onSubmit={submit}>
      <DialogHeader>
        <DialogTitle>What comes back from {invoice.invoice_number}?</DialogTitle>
        <DialogDescription asChild>
          <div>
            <BillHead bill={bill} />
          </div>
        </DialogDescription>
      </DialogHeader>
      {bill.is_late && (
        <Alert variant="warning">
          Goods come back within {bill.return_days} {bill.return_days === 1 ? "day" : "days"}. For
          this bill only the owner can approve a return.
        </Alert>
      )}
      {open.length === 0 ? (
        <Alert>Everything of this bill came back already.</Alert>
      ) : (
        <ul className="divide-y rounded-md border">
          {open.map((l) => {
            const p = of(l);
            const most = maxInUnit(l.quantity_returnable, p.unit);
            const active = chosen.includes(l);
            return (
              <li key={l.id} className={`space-y-2 p-3 ${active ? "bg-accent/50" : ""}`}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-40 flex-1 text-sm">
                    <div className="font-medium">{l.item_name}</div>
                    <div className="text-xs text-muted-foreground">
                      Sold: {formatQuantity(l.quantity, l.unit_of_measure, l.entry, true)}
                      {Number(l.quantity_returned) > 0 &&
                        `, came back: ${formatQuantity(l.quantity_returned, l.unit_of_measure, null, true)}`}
                    </div>
                  </div>
                  {!l.is_serialized && (
                    <div className="w-40 shrink-0">
                      <div className="flex items-center gap-1">
                        <Button
                          type="button"
                          size="icon"
                          variant="outline"
                          className="h-9 w-9 shrink-0"
                          aria-label={`One less ${l.item_sku}`}
                          disabled={!p.quantity}
                          onClick={() => change(l, { quantity: stepQuantity(p.quantity, -1n) ?? "" })}
                        >
                          <Minus className="h-3 w-3" />
                        </Button>
                        <Input
                          className="h-9 min-w-0 px-1 text-center"
                          inputMode="decimal"
                          placeholder="0"
                          aria-label={`How many ${l.item_sku} come back`}
                          aria-invalid={wrong.includes(l)}
                          value={p.quantity}
                          onChange={(e) => change(l, { quantity: e.target.value })}
                        />
                        <Button
                          type="button"
                          size="icon"
                          variant="outline"
                          className="h-9 w-9 shrink-0"
                          aria-label={`One more ${l.item_sku}`}
                          disabled={Number(p.quantity || 0) >= most}
                          onClick={() =>
                            change(l, {
                              quantity: quantityText(
                                Math.min(most, Number(stepQuantity(p.quantity, 1n) ?? 1))
                              ),
                            })
                          }
                        >
                          <Plus className="h-3 w-3" />
                        </Button>
                      </div>
                      <UnitPicker
                        units={units.get(l.item_id)}
                        baseUnit={l.unit_of_measure}
                        value={p.unit}
                        quantity={p.quantity}
                        onChange={(unit) => change(l, { unit, batches: null })}
                      />
                    </div>
                  )}
                </div>
                {l.is_serialized && (
                  <div
                    role="group"
                    aria-label={`Serial numbers of ${l.item_sku} that come back`}
                    className="flex flex-wrap gap-2"
                  >
                    {l.serial_numbers.map((serial) => {
                      const on = p.serials.includes(serial);
                      return (
                        <Button
                          key={serial}
                          type="button"
                          size="sm"
                          variant={on ? "default" : "outline"}
                          aria-pressed={on}
                          className="font-mono text-xs"
                          onClick={() =>
                            change(l, {
                              serials: on
                                ? p.serials.filter((s) => s !== serial)
                                : [...p.serials, serial],
                            })
                          }
                        >
                          {serial}
                        </Button>
                      );
                    })}
                  </div>
                )}
                {active && (
                  <div className="flex flex-wrap items-center gap-3">
                    <Select
                      aria-label={`Condition of ${l.item_sku}`}
                      className="h-9 w-56"
                      value={p.condition}
                      onChange={(e) =>
                        change(l, { condition: e.target.value as Picked["condition"] })
                      }
                    >
                      <option value="good_condition">Good, can be sold again</option>
                      <option value="damaged">Damaged, not for sale</option>
                      <option value="defective">Does not work, not for sale</option>
                    </Select>
                    {l.tracks_batches &&
                      (l.batches_returnable.length > 0 ? (
                        <BatchChooser
                          options={l.batches_returnable}
                          automatic="Batch: as sold"
                          chosen={p.batches}
                          onChange={(batches) => change(l, { batches })}
                          quantity={p.quantity}
                          unit={p.unit}
                          baseUnit={l.unit_of_measure}
                        />
                      ) : (
                        <StockBatchChooser
                          itemId={l.item_id}
                          locationId={invoice.location_id}
                          expired="show"
                          automatic="Batch: older stock without a batch number"
                          chosen={p.batches}
                          onChange={(batches) => change(l, { batches })}
                          quantity={p.quantity}
                          unit={p.unit}
                          baseUnit={l.unit_of_measure}
                        />
                      ))}
                  </div>
                )}
                {wrong.includes(l) && (
                  <p className="text-sm text-destructive">
                    At most {most} {p.unit?.unit_code ?? l.unit_of_measure} can come back.
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {open.length > 0 && (
        <div className="space-y-2">
          <Label htmlFor="return-reason">Why do they come back?</Label>
          <div className="flex flex-wrap gap-2">
            {REASONS.map((text) => (
              <Button
                key={text}
                type="button"
                size="sm"
                variant={reason === text ? "default" : "outline"}
                aria-pressed={reason === text}
                onClick={() => setReason(text)}
              >
                {text}
              </Button>
            ))}
          </div>
          <Input
            id="return-reason"
            maxLength={500}
            placeholder="Choose a reason or type one"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
      )}
      <DialogFooter className="gap-2 sm:justify-between">
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="ghost" onClick={onBack}>
            <ArrowLeft className="mr-1 h-4 w-4" /> Other bill
          </Button>
          {bill.cancel_problem === null && (
            <Button
              type="button"
              variant="ghost"
              className="text-destructive"
              onClick={onCancelBill}
            >
              Cancel the whole bill
            </Button>
          )}
        </div>
        {open.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {open.every((l) => !l.is_serialized) && (
              <Button type="button" variant="outline" onClick={all}>
                All goods
              </Button>
            )}
            <Button type="submit" disabled={!ready}>
              <Undo2 className="mr-1 h-4 w-4" /> Continue
            </Button>
          </div>
        )}
      </DialogFooter>
    </form>
  );
}

function CancelBill({
  bill,
  onBack,
  onClose,
}: {
  bill: CounterBillDetail;
  onBack: () => void;
  onClose: () => void;
}) {
  const { hasPermission } = useAuth();
  const { symbol } = useCurrency();
  const queryClient = useQueryClient();
  const post = useCashPost();
  const { invoice } = bill;
  const money = (v: string) => formatCurrency(v, symbol);
  const [reason, setReason] = useState("");
  const [approval, setApproval] = useState<PosApproval | null>(null);
  const [asking, setAsking] = useState(false);
  const needs = hasPermission("sales:cancel")
    ? []
    : [`Bill ${invoice.invoice_number} over ${money(invoice.total)} is cancelled`];
  const cancelMut = useMutation<CancelledBill, Error, string | null>({
    mutationKey: CHECKOUT,
    mutationFn: (approvalId) =>
      post<CancelledBill>(`/pos/bills/${invoice.id}/cancel`, {
        reason: reason.trim(),
        approval_id: approvalId,
      }),
    onSuccess: () => {
      for (const key of ["items", "sales", "accounting", "banking", "cash"]) {
        queryClient.invalidateQueries({ queryKey: [key] });
      }
      queryClient.invalidateQueries({ queryKey: ["pos", "credit"] });
    },
    onError: (error) => {
      if (error instanceof ApiError && error.code === "approval_required") setApproval(null);
    },
  });
  const done = cancelMut.data;

  if (done) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>Bill {done.invoice_number} is cancelled</DialogTitle>
          <DialogDescription>
            The goods are in the stock again. Take the paper receipt back from the customer.
          </DialogDescription>
        </DialogHeader>
        {done.given_back.length > 0 && (
          <div className="space-y-1">
            <p className="font-medium">Give back now:</p>
            <ul className="space-y-1">
              {done.given_back.map((p, i) => (
                <li key={i} className="flex justify-between gap-2 text-xl font-semibold">
                  <span>
                    {p.name}
                    {p.reference && (
                      <span className="text-sm font-normal text-muted-foreground">
                        {" "}
                        {p.reference}
                      </span>
                    )}
                  </span>
                  <span className="tabular-nums">{money(p.amount)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {Number(done.credit_back) > 0 && (
          <p className="text-sm">{money(done.credit_back)} is credit of the customer again.</p>
        )}
        {done.given_back.length === 0 && Number(done.credit_back) === 0 && (
          <p className="text-sm">Nothing was paid, so nothing goes back.</p>
        )}
        <DialogFooter>
          <Button autoFocus onClick={onClose}>
            Done
          </Button>
        </DialogFooter>
      </>
    );
  }
  const ready = reason.trim().length >= 3 && !cancelMut.isPending;
  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready) return;
        if (needs.length > 0 && !approval) setAsking(true);
        else cancelMut.mutate(approval?.id ?? null);
      }}
    >
      <DialogHeader>
        <DialogTitle>Cancel bill {invoice.invoice_number}?</DialogTitle>
        <DialogDescription asChild>
          <div>
            <BillHead bill={bill} />
          </div>
        </DialogDescription>
      </DialogHeader>
      <Alert variant="warning">
        All goods go back into the stock, and all money goes back the way it was paid. The bill
        stays in the books as cancelled.
      </Alert>
      <div className="space-y-1">
        <Label htmlFor="cancel-reason">Reason</Label>
        <Input
          id="cancel-reason"
          autoFocus
          autoComplete="off"
          maxLength={500}
          placeholder="For example: wrong customer, typed twice"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
      <ApprovalNotice needs={needs} given={approval} what="this" />
      {cancelMut.isError && <Alert variant="destructive">{errorText(cancelMut.error)}</Alert>}
      <DialogFooter className="gap-2">
        <Button type="button" variant="outline" disabled={cancelMut.isPending} onClick={onBack}>
          Keep the bill
        </Button>
        <Button type="submit" variant="destructive" disabled={!ready}>
          {cancelMut.isPending
            ? "Cancelling…"
            : needs.length > 0 && !approval
              ? "Ask for approval"
              : "Cancel the bill"}
        </Button>
      </DialogFooter>
      {asking && (
        <ApprovalDialog
          what="this"
          needs={needs}
          path={`/pos/bills/${invoice.id}/cancel-approval`}
          body={{}}
          onClose={() => setAsking(false)}
          onApproved={(result) => {
            setApproval(result);
            setAsking(false);
          }}
        />
      )}
    </form>
  );
}
