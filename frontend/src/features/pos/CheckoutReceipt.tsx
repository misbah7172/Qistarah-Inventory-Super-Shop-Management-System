import { Printer } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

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
import type { CheckoutOut } from "@/types/api";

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

interface CheckoutReceiptProps {
  sale: CheckoutOut;
  /** Shown a second time: the paper says COPY and does not print by itself. */
  isCopy?: boolean;
  onClose: () => void;
}

/** The finished sale, to print on 80 mm paper. */
export function CheckoutReceipt({ sale, isCopy = false, onClose }: CheckoutReceiptProps) {
  const { symbol } = useCurrency();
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
      <DialogContent className="max-w-md" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{isCopy ? "Last receipt" : "Sale complete"}</DialogTitle>
        </DialogHeader>
        {!isCopy && Number(sale.change_due) > 0 && (
          <p className="text-center text-2xl font-semibold">
            Change {formatCurrency(sale.change_due, symbol)}
          </p>
        )}
        <div ref={paper}>
          <Paper sale={sale} isCopy={isCopy} />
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
            {isCopy ? "Close" : "New sale"}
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

/** Black text only: thermal printers turn grey into dots. 72 mm is what 80 mm paper can print. */
function Paper({ sale, isCopy }: { sale: CheckoutOut; isCopy: boolean }) {
  const { symbol, companyName } = useCurrency();
  const money = (v: string | number) => formatCurrency(String(v), symbol);
  const { invoice, head } = sale;
  const billDiscount = Number(invoice.bill_discount_total);
  const isDue = Number(sale.due_amount) > 0;
  const soldAt = new Date(head?.sold_at ?? invoice.posted_at ?? invoice.created_at).toLocaleString(
    "en-GB",
    { timeZone: "Asia/Dhaka", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }
  );
  return (
    <div className="mx-auto space-y-2 bg-white text-xs leading-snug text-black" style={{ width: "72mm", maxWidth: "100%" }}>
      <div className="text-center">
        <div className="text-base font-bold">{companyName}</div>
        {head && head.branch_name !== companyName && <div>{head.branch_name}</div>}
        {head?.address && <div className="whitespace-pre-line">{head.address}</div>}
        {head?.phone && <div>Phone {head.phone}</div>}
        {head?.vat_bin && <div>BIN {head.vat_bin}</div>}
        {isCopy && <div className="mt-1 text-sm font-bold">COPY</div>}
      </div>
      <div className="border-y border-dashed border-black py-1">
        <Row label="Bill" value={invoice.invoice_number} strong />
        <Row label="Date" value={soldAt} />
        {head && <Row label="Counter" value={head.counter_code} />}
        {head && <Row label="Served by" value={head.cashier_name} />}
        <Row label="Customer" value={invoice.customer_name} />
      </div>
      <table className="w-full">
        <tbody>
          {invoice.lines.map((l) => {
            const own = Number(l.discount_amount) - Number(l.bill_discount_amount);
            return (
              <tr key={l.id} className="align-top">
                <td className="py-0.5 pr-2">
                  {l.item_name}
                  <div>
                    {formatQuantity(l.quantity, l.unit_of_measure, l.entry)} x{" "}
                    {money(typedPrice(l.unit_price, l.entry) ?? "0")}
                    {own > 0 && `, discount ${money(own)}`}
                  </div>
                </td>
                <td className="py-0.5 text-right tabular-nums">
                  {money(Number(l.line_subtotal) - own)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="border-t border-dashed border-black pt-1">
        {billDiscount > 0 && <Row label="Discount on the bill" value={`-${money(billDiscount)}`} />}
        <div className="text-sm">
          <Row label="Total" value={money(sale.to_pay)} strong />
        </div>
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
      <div className="pt-1 text-center">Thank you!</div>
    </div>
  );
}
