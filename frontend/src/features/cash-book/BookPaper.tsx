import { formatCurrency } from "@/components/common/StockStatusBadge";
import {
  dayLabel,
  documentText,
  entryLabel,
  entryNote,
  kindLabel,
  timeLabel,
} from "@/features/cash-book/bookText";
import { useCurrency } from "@/lib/currency";
import type { CashBook } from "@/types/api";

const HEAD = "border-b-2 border-black py-1 pr-2 align-bottom font-semibold";
const CELL = "border-b border-neutral-300 py-1 pr-2 align-top";
const NUMBER = "whitespace-nowrap text-right tabular-nums";

/** The book on A4 paper, black on white. */
export function BookPaper({
  book,
  name,
  period,
  view,
}: {
  book: CashBook;
  name: string;
  period: string;
  view: "entries" | "days" | "kinds";
}) {
  const { symbol } = useCurrency();
  const money = (value: string) => formatCurrency(value, symbol);
  const amount = (value: string) => (Number(value) ? money(value) : "");
  const together = book.account_id === null;
  const before = view === "entries" ? 3 : 1;
  const heads = {
    entries: ["Date", "What", "Who and details", "In", "Out", "Balance"],
    days: ["Date", "In", "Out", "Balance"],
    kinds: ["What for", "In", "Out"],
  }[view];
  return (
    <div className="w-full bg-white text-xs leading-normal text-black">
      <div className="text-lg font-bold">
        {name} {book.code && <span className="text-sm font-normal">{book.code}</span>}
      </div>
      <div className="mb-3">
        {period}, {book.branch_scope.label}
      </div>
      <table className="w-full border-collapse">
        <thead>
          <tr>
            {heads.map((head, i) => (
              <th key={head} className={`${HEAD} ${i < before ? "text-left" : "text-right"}`}>
                {head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {view !== "kinds" && (
            <tr>
              <td className={CELL} colSpan={before + 2}>
                Opening
              </td>
              <td className={`${CELL} ${NUMBER}`}>{money(book.opening)}</td>
            </tr>
          )}
          {view === "entries" &&
            book.entries.map((e) => (
              <tr key={e.journal_entry_id} className="break-inside-avoid">
                <td className={`${CELL} whitespace-nowrap`}>
                  {dayLabel(e.entry_date)} {timeLabel(e.made_at)}
                </td>
                <td className={CELL}>
                  {entryLabel(e, together)}
                  <div>{documentText(e)}</div>
                </td>
                <td className={CELL}>
                  {[e.party, e.reference && `Ref. ${e.reference}`, e.party ? null : entryNote(e, together)]
                    .filter(Boolean)
                    .join(", ")}
                </td>
                <td className={`${CELL} ${NUMBER}`}>{amount(e.money_in)}</td>
                <td className={`${CELL} ${NUMBER}`}>{amount(e.money_out)}</td>
                <td className={`${CELL} ${NUMBER}`}>{money(e.balance)}</td>
              </tr>
            ))}
          {view === "days" &&
            book.days.map((d) => (
              <tr key={d.day} className="break-inside-avoid">
                <td className={CELL}>{dayLabel(d.day)}</td>
                <td className={`${CELL} ${NUMBER}`}>{amount(d.money_in)}</td>
                <td className={`${CELL} ${NUMBER}`}>{amount(d.money_out)}</td>
                <td className={`${CELL} ${NUMBER}`}>{money(d.balance)}</td>
              </tr>
            ))}
          {view === "kinds" &&
            book.kinds.map((k) => (
              <tr key={k.source_type} className="break-inside-avoid">
                <td className={CELL}>{kindLabel(k.source_type, together)}</td>
                <td className={`${CELL} ${NUMBER}`}>{amount(k.money_in)}</td>
                <td className={`${CELL} ${NUMBER}`}>{amount(k.money_out)}</td>
              </tr>
            ))}
          <tr className="break-inside-avoid font-bold">
            <td className="py-2" colSpan={before}>
              {view === "kinds" ? "Total" : "Total and closing"}
            </td>
            <td className={`py-2 pr-2 ${NUMBER}`}>{money(book.money_in)}</td>
            <td className={`py-2 pr-2 ${NUMBER}`}>{money(book.money_out)}</td>
            {view !== "kinds" && (
              <td className={`py-2 pr-2 ${NUMBER}`}>{money(book.closing)}</td>
            )}
          </tr>
        </tbody>
      </table>
    </div>
  );
}
