import { formatCurrency } from "@/components/common/StockStatusBadge";
import { paperDate, paperMoment, type PaperText } from "@/features/prints/paperText";
import { BillMoney, Marks, ReturnMoney } from "@/features/prints/ReceiptPaper";
import { formatQuantity } from "@/lib/units";
import type { Paper } from "@/types/api";

interface A4PaperProps {
  paper: Paper;
  text: PaperText;
  symbol: string;
}

const HEAD = "border-b-2 border-black py-1.5 pr-3 align-bottom font-bold";
const CELL = "border-b border-neutral-400 py-1.5 pr-3 align-top";

/** Invoice, return slip or exchange on A4. The head of a table repeats on every page. */
export function A4Paper({ paper, text, symbol }: A4PaperProps) {
  const { bill, goods_back: back } = paper;
  const money = (v: string) => formatCurrency(v, symbol);
  const shop = text.name(paper.company_name, paper.company_name_bn);
  const branch = text.name(paper.branch_name, paper.branch_name_bn);
  const title = back ? text.word(bill ? "exchange" : "return") : text.word("invoice");
  const facts: [string, string][] = [
    ...(back
      ? [
          [text.word("returnNo"), back.number],
          [text.word("ofBill"), back.of_bill],
          ...(bill ? [[text.word("newBill"), bill.number]] : []),
        ]
      : [[text.word("bill"), paper.number]]),
    [text.word("date"), paperDate(paper.day)],
    ...(paper.counter_code ? [[text.word("counter"), paper.counter_code]] : []),
    [text.word("servedBy"), paper.served_by],
  ] as [string, string][];
  return (
    <div className="w-full bg-white text-xs leading-normal text-black">
      <div className="flex items-start justify-between gap-6 border-b-2 border-black pb-3">
        <div className="flex min-w-0 items-start gap-4">
          {paper.logo_id && (
            <img
              src={`/api/logos/${paper.logo_id}`}
              alt=""
              className="object-contain"
              style={{ maxHeight: "22mm", maxWidth: "45mm" }}
            />
          )}
          <div className="min-w-0">
            <div className="text-lg font-bold leading-tight">{shop}</div>
            {branch !== shop && <div className="font-semibold">{branch}</div>}
            {paper.address && <div className="whitespace-pre-line">{paper.address}</div>}
            {paper.phone && (
              <div>
                {text.word("phone")} {paper.phone}
              </div>
            )}
            {paper.vat_bin && (
              <div>
                {text.word("bin")} {paper.vat_bin}
              </div>
            )}
          </div>
        </div>
        <div className="shrink-0 text-right">
          <div className="text-xl font-bold">{title}</div>
          <Marks paper={paper} text={text} />
        </div>
      </div>

      <div className="mt-3 flex items-start justify-between gap-6">
        <div className="min-w-0">
          <div>{text.word("customer")}</div>
          <div className="text-sm font-bold">{paper.customer_name ?? text.word("walkIn")}</div>
          {paper.customer_address && <div>{paper.customer_address}</div>}
          {paper.customer_phone && <div>{paper.customer_phone}</div>}
        </div>
        <table className="shrink-0">
          <tbody>
            {facts.map(([label, value]) => (
              <tr key={label}>
                <td className="pr-4">{label}</td>
                <td className="text-right font-semibold tabular-nums">{value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {back && (
        <>
          {bill && <div className="mt-4 text-sm font-bold">{text.word("cameBack")}</div>}
          <table className="mt-3 w-full border-collapse">
            <thead>
              <tr>
                <th className={`${HEAD} text-left`}>{text.word("product")}</th>
                <th className={`${HEAD} text-right`}>{text.word("quantity")}</th>
                <th className={`${HEAD} text-right`}>{text.word("amount")}</th>
              </tr>
            </thead>
            <tbody>
              {back.lines.map((l, i) => (
                <tr key={i} className="break-inside-avoid">
                  <td className={CELL}>{text.name(l.name, l.name_bn)}</td>
                  <td className={`${CELL} whitespace-nowrap text-right tabular-nums`}>
                    {formatQuantity(l.quantity, l.unit_of_measure, l.entry, true)}
                  </td>
                  <td className={`${CELL} whitespace-nowrap text-right tabular-nums`}>
                    {money(l.amount)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="ml-auto mt-2 w-80 max-w-full break-inside-avoid">
            <ReturnMoney paper={paper} text={text} symbol={symbol} />
          </div>
        </>
      )}

      {bill && (
        <>
          {back && <div className="mt-4 text-sm font-bold">{text.word("newGoods")}</div>}
          <table className="mt-3 w-full border-collapse">
            <thead>
              <tr>
                <th className={`${HEAD} w-8 text-left`}>#</th>
                <th className={`${HEAD} text-left`}>{text.word("product")}</th>
                <th className={`${HEAD} text-right`}>{text.word("quantity")}</th>
                <th className={`${HEAD} text-right`}>{text.word("price")}</th>
                <th className={`${HEAD} text-right`}>{text.word("discount")}</th>
                <th className={`${HEAD} text-right`}>{text.word("amount")}</th>
              </tr>
            </thead>
            <tbody>
              {bill.lines.map((l, i) => {
                const discount = Number(l.discount) + Number(l.offer_discount);
                return (
                  <tr key={i} className="break-inside-avoid">
                    <td className={CELL}>{i + 1}</td>
                    <td className={CELL}>
                      {text.name(l.name, l.name_bn)}
                      {l.offer_name && Number(l.offer_discount) > 0 && (
                        <div>{text.name(l.offer_name, l.offer_name_bn)}</div>
                      )}
                      {l.serial_numbers.length > 0 && (
                        <div className="break-all">
                          {text.word("serial")}: {l.serial_numbers.join(", ")}
                        </div>
                      )}
                    </td>
                    <td className={`${CELL} whitespace-nowrap text-right tabular-nums`}>
                      {formatQuantity(l.quantity, l.unit_of_measure, l.entry, true)}
                    </td>
                    <td className={`${CELL} whitespace-nowrap text-right tabular-nums`}>
                      {money(l.unit_price)}
                    </td>
                    <td className={`${CELL} whitespace-nowrap text-right tabular-nums`}>
                      {discount > 0.00005 ? formatCurrency(discount, symbol) : ""}
                    </td>
                    <td className={`${CELL} whitespace-nowrap text-right tabular-nums`}>
                      {money(l.amount)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <div className="ml-auto mt-2 w-80 max-w-full break-inside-avoid">
            <BillMoney
              bill={bill}
              day={paper.day}
              isExchange={back !== null}
              text={text}
              symbol={symbol}
            />
          </div>
        </>
      )}

      <div className="mt-16 grid break-inside-avoid grid-cols-2 gap-16 text-center">
        <div className="border-t border-black pt-1">{text.word("signCustomer")}</div>
        <div className="border-t border-black pt-1">{text.word("signShop")}</div>
      </div>
      {paper.is_copy && paper.printed_at && (
        <div className="mt-4">
          {text.word("printed")} {paperMoment(paper.printed_at)}
        </div>
      )}
    </div>
  );
}
