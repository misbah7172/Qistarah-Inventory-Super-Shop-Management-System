import { Printer } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";

import { formatCurrency } from "@/components/common/StockStatusBadge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useCurrency } from "@/lib/currency";
import { printElementInIframe } from "@/lib/printHtml";
import { formatQuantity, typedPrice } from "@/lib/units";
import type { CheckoutOut, CounterReturnOut, ReceiptHead } from "@/types/api";

const AUTO_PRINT = "qistarah.printReceipts";

/** Kept on this computer: one counter has a printer, the next one may not. */
function useAutoPrint(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try {
      return localStorage.getItem(AUTO_PRINT) === "yes";
    } catch {
      return false;
    }
  });
  const change = (next: boolean) => {
    setOn(next);
    try {
      localStorage.setItem(AUTO_PRINT, next ? "yes" : "no");
    } catch {
      // Private window: it counts until the page is closed.
    }
  };
  return [on, change];
}

interface SlipProps {
  title: string;
  /** Large above the paper: what the cashier hands over now. */
  handOver?: string;
  closeLabel: string;
  /** Shown a second time: does not print by itself. */
  isCopy: boolean;
  onClose: () => void;
  children: ReactNode;
}

/** A finished bill or return, to print on 80 mm paper. */
function Slip({ title, handOver, closeLabel, isCopy, onClose, children }: SlipProps) {
  const paper = useRef<HTMLDivElement>(null);
  const [autoPrint, setAutoPrint] = useAutoPrint();
  const printed = useRef(false);
  const print = useCallback(
    () =>
      printElementInIframe(paper.current, {
        title: "Receipt",
        pageSizeCss: "80mm auto",
        pageMarginMm: 3,
      }),
    []
  );
  useEffect(() => {
    if (printed.current) return;
    printed.current = true;
    if (autoPrint && !isCopy) print();
  }, [autoPrint, isCopy, print]);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[92vh] max-w-md overflow-y-auto" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
        </DialogHeader>
        {handOver && <p className="text-center text-2xl font-semibold">{handOver}</p>}
        <div ref={paper}>
          <div
            className="mx-auto space-y-2 bg-white text-xs leading-snug text-black"
            style={{ width: "72mm", maxWidth: "100%" }}
          >
            {children}
          </div>
        </div>
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={autoPrint}
            onChange={(e) => setAutoPrint(e.target.checked)}
          />
          Print every receipt by itself on this computer
        </label>
        <DialogFooter>
          <Button variant="outline" onClick={print}>
            <Printer className="mr-2 h-4 w-4" /> Print receipt
          </Button>
          <Button autoFocus onClick={onClose}>
            {closeLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Row({ label, value, strong }: { label: string; value: string; strong?: boolean }) {
  return (
    <div className={`flex justify-between gap-2 ${strong ? "font-bold" : ""}`}>
      <span className="min-w-0 break-words">{label}</span>
      <span className="shrink-0 tabular-nums">{value}</span>
    </div>
  );
}

const momentText = (moment: string) =>
  new Date(moment).toLocaleString("en-GB", {
    timeZone: "Asia/Dhaka",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });

/** Shop, address and BIN. Black text only: thermal printers turn grey into dots. */
function PaperHead({ head, isCopy }: { head: ReceiptHead | null; isCopy: boolean }) {
  const { companyName } = useCurrency();
  return (
    <div className="text-center">
      <div className="text-base font-bold">{companyName}</div>
      {head && head.branch_name !== companyName && <div>{head.branch_name}</div>}
      {head?.address && <div className="whitespace-pre-line">{head.address}</div>}
      {head?.phone && <div>Phone {head.phone}</div>}
      {head?.vat_bin && <div>BIN {head.vat_bin}</div>}
      {isCopy && <div className="mt-1 text-sm font-bold">COPY</div>}
    </div>
  );
}

function SoldLines({ sale }: { sale: CheckoutOut }) {
  const { symbol } = useCurrency();
  const money = (v: string | number) => formatCurrency(String(v), symbol);
  return (
    <table className="w-full">
      <tbody>
        {sale.invoice.lines.map((l) => {
          const offer = Number(l.offer_discount_amount);
          const own = Number(l.discount_amount) - Number(l.bill_discount_amount) - offer;
          return (
            <tr key={l.id} className="align-top">
              <td className="py-0.5 pr-2">
                {l.item_name}
                <div>
                  {formatQuantity(l.quantity, l.unit_of_measure, l.entry)} x{" "}
                  {money(typedPrice(l.unit_price, l.entry) ?? "0")}
                  {own > 0.00005 && `, discount ${money(own)}`}
                </div>
                {offer > 0 && (
                  <div>
                    {l.offer_name}: -{money(offer)}
                  </div>
                )}
              </td>
              <td className="py-0.5 text-right tabular-nums">
                {money(Number(l.line_subtotal) - own - offer)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function SoldTotals({ sale, creditLabel }: { sale: CheckoutOut; creditLabel: string }) {
  const { symbol } = useCurrency();
  const money = (v: string) => formatCurrency(v, symbol);
  const { invoice } = sale;
  const isDue = Number(sale.due_amount) > 0;
  return (
    <div className="border-t border-dashed border-black pt-1">
      {Number(invoice.bill_discount_total) > 0 && (
        <Row label="Discount on the bill" value={`-${money(invoice.bill_discount_total)}`} />
      )}
      <div className="text-sm">
        <Row label="Total" value={money(sale.to_pay)} strong />
      </div>
      {Number(invoice.offer_discount_total) > 0 && (
        <Row label="You saved with offers" value={money(invoice.offer_discount_total)} />
      )}
      {Number(sale.credit_used) > 0 && <Row label={creditLabel} value={money(sale.credit_used)} />}
      {sale.payments.map((p) => (
        <Row
          key={p.id}
          label={
            (p.payment_mode_name ?? p.payment_method) +
            (p.reference_number ? ` ${p.reference_number}` : "")
          }
          value={money(p.total_amount)}
        />
      ))}
      {sale.cash_tendered !== null && (
        <>
          <Row label="Cash received" value={money(sale.cash_tendered)} />
          <Row label="Change" value={money(sale.change_due)} />
        </>
      )}
      {isDue && <Row label="Due" value={money(sale.due_amount)} strong />}
      {isDue && <Row label="Pay before" value={invoice.due_date} />}
    </div>
  );
}

export function CheckoutReceipt({
  sale,
  isCopy = false,
  onClose,
}: {
  sale: CheckoutOut;
  isCopy?: boolean;
  onClose: () => void;
}) {
  const { symbol } = useCurrency();
  const { invoice, head } = sale;
  return (
    <Slip
      title={isCopy ? "Last receipt" : "Sale complete"}
      handOver={
        !isCopy && Number(sale.change_due) > 0
          ? `Change ${formatCurrency(sale.change_due, symbol)}`
          : undefined
      }
      closeLabel={isCopy ? "Close" : "New sale"}
      isCopy={isCopy}
      onClose={onClose}
    >
      <PaperHead head={head} isCopy={isCopy} />
      <div className="border-y border-dashed border-black py-1">
        <Row label="Bill" value={invoice.invoice_number} strong />
        <Row
          label="Date"
          value={momentText(head?.sold_at ?? invoice.posted_at ?? invoice.created_at)}
        />
        {head && <Row label="Counter" value={head.counter_code} />}
        {head && <Row label="Served by" value={head.cashier_name} />}
        <Row label="Customer" value={invoice.customer_name} />
      </div>
      <SoldLines sale={sale} />
      <SoldTotals sale={sale} creditLabel="Paid with credit" />
      <div className="pt-1 text-center">Thank you!</div>
    </Slip>
  );
}

/** Goods that came back, the new goods of an exchange, and the money, on one paper. */
export function ReturnReceipt({
  done,
  isCopy = false,
  onClose,
}: {
  done: CounterReturnOut;
  isCopy?: boolean;
  onClose: () => void;
}) {
  const { symbol } = useCurrency();
  const money = (v: string) => formatCurrency(v, symbol);
  const { sales_return: back, sale, head } = done;
  const settled = Number(back.credit_applied_to_invoice);
  const handOver =
    Number(done.given_back) > 0
      ? `Give back ${money(done.given_back)}`
      : sale && Number(sale.change_due) > 0
        ? `Change ${money(sale.change_due)}`
        : undefined;
  return (
    <Slip
      title={isCopy ? "Last receipt" : sale ? "Exchange complete" : "Return complete"}
      handOver={isCopy ? undefined : handOver}
      closeLabel={isCopy ? "Close" : "New sale"}
      isCopy={isCopy}
      onClose={onClose}
    >
      <PaperHead head={head} isCopy={isCopy} />
      <div className="text-center text-sm font-bold">{sale ? "EXCHANGE" : "RETURN"}</div>
      <div className="border-y border-dashed border-black py-1">
        <Row label="Return" value={back.return_number} strong />
        <Row label="Of bill" value={back.invoice_number} />
        {sale && <Row label="New bill" value={sale.invoice.invoice_number} strong />}
        <Row label="Date" value={momentText(head.sold_at)} />
        <Row label="Counter" value={head.counter_code} />
        <Row label="Served by" value={head.cashier_name} />
        <Row label="Customer" value={back.customer_name} />
      </div>
      <div>
        <div className="font-bold">Came back</div>
        {back.lines.map((l) => (
          <Row
            key={l.id}
            label={`${l.item_name}, ${formatQuantity(l.quantity, l.unit_of_measure, l.entry, true)}`}
            value={money(l.line_total)}
          />
        ))}
      </div>
      <div className="border-t border-dashed border-black pt-1">
        <Row label="Value of these goods" value={money(back.total_amount)} strong />
        {settled > 0 && (
          <Row
            label={`Taken off what was owed for ${back.invoice_number}`}
            value={money(back.credit_applied_to_invoice)}
          />
        )}
      </div>
      {sale && (
        <>
          <div className="font-bold">New goods</div>
          <SoldLines sale={sale} />
          <SoldTotals sale={sale} creditLabel="Paid with the goods" />
        </>
      )}
      {(done.refunds.length > 0 || Number(done.kept_credit) > 0) && (
        <div className="border-t border-dashed border-black pt-1">
          {done.refunds.map((r) => (
            <Row
              key={r.id}
              label={`Given back, ${r.payment_mode_name}${r.reference_number ? ` ${r.reference_number}` : ""}`}
              value={money(r.amount)}
              strong
            />
          ))}
          {Number(done.kept_credit) > 0 && (
            <Row label="Credit for a later bill" value={money(done.kept_credit)} strong />
          )}
        </div>
      )}
      {done.refunds.length > 0 && (
        <div className="pt-8">
          <div className="border-t border-black pt-1 text-center">Signature of the customer</div>
        </div>
      )}
    </Slip>
  );
}
