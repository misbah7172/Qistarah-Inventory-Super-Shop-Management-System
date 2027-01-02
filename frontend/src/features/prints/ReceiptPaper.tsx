import { formatCurrency } from "@/components/common/StockStatusBadge";
import { paperDate, paperMoment, type PaperText } from "@/features/prints/paperText";
import { formatQuantity } from "@/lib/units";
import type { Paper, PaperBill } from "@/types/api";

interface PartProps {
  text: PaperText;
  symbol: string;
}

function Row({ label, value, strong }: { label: string; value: string; strong?: boolean }) {
  return (
    <div className={`flex justify-between gap-2 ${strong ? "font-bold" : ""}`}>
      <span className="min-w-0 break-words">{label}</span>
      <span className="shrink-0 text-right tabular-nums">{value}</span>
    </div>
  );
}

function SoldLines({ bill, text, symbol }: PartProps & { bill: PaperBill }) {
  const money = (v: string) => formatCurrency(v, symbol);
  return (
    <table className="w-full">
      <tbody>
        {bill.lines.map((line, i) => (
          <tr key={i} className="align-top">
            <td className="py-0.5 pr-2">
              {text.name(line.name, line.name_bn)}
              <div>
                {formatQuantity(line.quantity, line.unit_of_measure, line.entry)} x{" "}
                {money(line.unit_price)}
                {Number(line.discount) > 0.00005 &&
                  `, ${text.word("discount")} ${money(line.discount)}`}
              </div>
              {line.offer_name && Number(line.offer_discount) > 0 && (
                <div>
                  {text.name(line.offer_name, line.offer_name_bn)}:{" "}
                  <span className="whitespace-nowrap">-{money(line.offer_discount)}</span>
                </div>
              )}
              {line.serial_numbers.length > 0 && (
                <div className="break-all">
                  {text.word("serial")}: {line.serial_numbers.join(", ")}
                </div>
              )}
            </td>
            <td className="py-0.5 text-right tabular-nums">{money(line.amount)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Everything under the lines of a bill; also used on the A4 paper. */
export function BillMoney({
  bill,
  day,
  isExchange,
  text,
  symbol,
}: PartProps & { bill: PaperBill; day: string; isExchange: boolean }) {
  const money = (v: string) => formatCurrency(v, symbol);
  const isDue = Number(bill.due) > 0;
  return (
    <div>
      {Number(bill.bill_discount) > 0 && (
        <Row label={text.word("billDiscount")} value={`-${money(bill.bill_discount)}`} />
      )}
      <div className="text-sm">
        <Row label={text.word("total")} value={money(bill.total)} strong />
      </div>
      {Number(bill.offer_discount) > 0 && (
        <Row label={text.word("saved")} value={money(bill.offer_discount)} />
      )}
      {Number(bill.credit_used) > 0 && (
        <Row
          label={text.word(isExchange ? "goodsCredit" : "credit")}
          value={money(bill.credit_used)}
        />
      )}
      {bill.payments.map((p, i) => (
        <Row key={i} label={text.money(p, day)} value={money(p.amount)} />
      ))}
      {bill.cash_tendered !== null && bill.change !== null && (
        <>
          <Row label={text.word("cash")} value={money(bill.cash_tendered)} />
          <Row label={text.word("change")} value={money(bill.change)} />
        </>
      )}
      {bill.goods_back.map((g) => (
        <Row
          key={g.return_number}
          label={`${text.word("cameBackOn")} ${paperDate(g.day)}, ${g.return_number}`}
          value={money(g.amount)}
        />
      ))}
      {Number(bill.taken_off) > 0 && (
        <Row label={text.word("takenOff")} value={`-${money(bill.taken_off)}`} />
      )}
      {isDue && <Row label={text.word("due")} value={money(bill.due)} strong />}
      {isDue && <Row label={text.word("payBefore")} value={paperDate(bill.due_date)} />}
    </div>
  );
}

/** What the customer got back for the goods; also used on the A4 paper. */
export function ReturnMoney({ paper, text, symbol }: PartProps & { paper: Paper }) {
  const back = paper.goods_back;
  if (!back) return null;
  const money = (v: string) => formatCurrency(v, symbol);
  return (
    <div>
      <Row label={text.word("goodsValue")} value={money(back.total)} strong />
      {Number(back.taken_off) > 0 && (
        <Row label={`${text.word("takenOff")}, ${back.of_bill}`} value={money(back.taken_off)} />
      )}
      {back.refunds.map((r, i) => (
        <Row
          key={i}
          label={`${text.word("givenBack")}, ${text.money(r, paper.day)}`}
          value={money(r.amount)}
          strong
        />
      ))}
      {Number(back.kept_credit) > 0 && (
        <Row label={text.word("keptCredit")} value={money(back.kept_credit)} strong />
      )}
    </div>
  );
}

/** COPY and CANCELLED. Framed: they must be seen on a bad print too. */
export function Marks({ paper, text }: { paper: Paper; text: PaperText }) {
  const marks = [
    paper.is_cancelled && text.word("cancelled"),
    paper.is_copy && text.word("copy"),
  ].filter(Boolean);
  return marks.map((mark) => (
    <div
      key={String(mark)}
      className="mx-auto mt-1 w-fit border-2 border-black px-3 text-sm font-bold"
    >
      {mark}
    </div>
  ));
}

/** 80 mm paper. Black only: thermal printers turn grey into dots. */
export function ReceiptPaper({ paper, text, symbol }: PartProps & { paper: Paper }) {
  const { bill, goods_back: back } = paper;
  const shop = text.name(paper.company_name, paper.company_name_bn);
  const branch = text.name(paper.branch_name, paper.branch_name_bn);
  const part = { text, symbol };
  const rule = "border-t border-dashed border-black pt-1";
  return (
    <div
      className="mx-auto space-y-2 bg-white text-xs leading-snug text-black"
      style={{ width: "72mm", maxWidth: "100%" }}
    >
      <div className="text-center">
        {paper.logo_id && (
          <img
            src={`/api/logos/${paper.logo_id}`}
            alt=""
            className="mx-auto mb-1 object-contain"
            style={{ maxHeight: "18mm", maxWidth: "50mm" }}
          />
        )}
        <div className="text-base font-bold">{shop}</div>
        {branch !== shop && <div>{branch}</div>}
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
        {back && (
          <div className="mt-1 text-sm font-bold">{text.word(bill ? "exchange" : "return")}</div>
        )}
        <Marks paper={paper} text={text} />
      </div>
      <div className="border-y border-dashed border-black py-1">
        {back ? (
          <>
            <Row label={text.word("returnNo")} value={back.number} strong />
            <Row label={text.word("ofBill")} value={back.of_bill} />
            {bill && <Row label={text.word("newBill")} value={bill.number} strong />}
          </>
        ) : (
          <Row label={text.word("bill")} value={paper.number} strong />
        )}
        <Row
          label={text.word("date")}
          value={paper.counter_code ? paperMoment(paper.made_at) : paperDate(paper.day)}
        />
        {paper.counter_code && <Row label={text.word("counter")} value={paper.counter_code} />}
        <Row label={text.word("servedBy")} value={paper.served_by} />
        <Row
          label={text.word("customer")}
          value={paper.customer_name ?? text.word("walkIn")}
        />
      </div>
      {back && (
        <>
          <div>
            <div className="font-bold">{text.word("cameBack")}</div>
            {back.lines.map((l, i) => (
              <Row
                key={i}
                label={`${text.name(l.name, l.name_bn)}, ${formatQuantity(l.quantity, l.unit_of_measure, l.entry, true)}`}
                value={formatCurrency(l.amount, symbol)}
              />
            ))}
          </div>
          <div className={rule}>
            <ReturnMoney paper={paper} {...part} />
          </div>
        </>
      )}
      {bill && (
        <>
          {back && <div className="font-bold">{text.word("newGoods")}</div>}
          <SoldLines bill={bill} {...part} />
          <div className={rule}>
            <BillMoney bill={bill} day={paper.day} isExchange={back !== null} {...part} />
          </div>
        </>
      )}
      {back && back.refunds.length > 0 && (
        <div className="pt-8">
          <div className="border-t border-black pt-1 text-center">{text.word("signCustomer")}</div>
        </div>
      )}
      {!back && !paper.is_cancelled && <div className="text-center">{text.word("thanks")}</div>}
      {paper.is_copy && paper.printed_at && (
        <div className="text-center">
          {text.word("printed")} {paperMoment(paper.printed_at)}
        </div>
      )}
    </div>
  );
}
