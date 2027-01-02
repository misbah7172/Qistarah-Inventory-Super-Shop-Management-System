import type { PaperMoney, PrintLanguage } from "@/types/api";

/** Words on receipts, invoices and return slips. */
const WORDS = {
  invoice: ["INVOICE", "চালান"],
  bill: ["Bill", "বিল"],
  return: ["RETURN", "পণ্য ফেরত"],
  exchange: ["EXCHANGE", "পণ্য বদল"],
  copy: ["COPY", "অনুলিপি"],
  cancelled: ["CANCELLED", "বাতিল"],
  returnNo: ["Return", "ফেরত নং"],
  ofBill: ["Of bill", "যে বিলের"],
  newBill: ["New bill", "নতুন বিল"],
  date: ["Date", "তারিখ"],
  printed: ["Printed", "মুদ্রণ"],
  counter: ["Counter", "কাউন্টার"],
  servedBy: ["Served by", "বিক্রেতা"],
  customer: ["Customer", "ক্রেতা"],
  walkIn: ["Walk-in customer", "সাধারণ ক্রেতা"],
  phone: ["Phone", "ফোন"],
  bin: ["BIN", "বিআইএন"],
  product: ["Product", "পণ্য"],
  quantity: ["Quantity", "পরিমাণ"],
  price: ["Price", "দর"],
  discount: ["Discount", "ছাড়"],
  amount: ["Amount", "টাকা"],
  serial: ["Serial", "সিরিয়াল"],
  billDiscount: ["Discount on the bill", "পুরো বিলে ছাড়"],
  total: ["Total", "মোট"],
  saved: ["You saved with offers", "অফারে সাশ্রয়"],
  credit: ["Paid with credit", "জমা টাকা থেকে"],
  goodsCredit: ["Paid with the goods", "ফেরত পণ্যের মূল্য থেকে"],
  cash: ["Cash received", "নগদ গ্রহণ"],
  change: ["Change", "ফেরত টাকা"],
  cameBackOn: ["Came back on", "পণ্য ফেরত"],
  takenOff: ["Taken off the due amount", "বাকি থেকে বাদ"],
  due: ["Due", "বাকি"],
  payBefore: ["Pay before", "পরিশোধের শেষ তারিখ"],
  cameBack: ["Came back", "ফেরত আসা পণ্য"],
  goodsValue: ["Value of these goods", "এই পণ্যের মূল্য"],
  newGoods: ["New goods", "নতুন পণ্য"],
  givenBack: ["Given back", "টাকা ফেরত"],
  keptCredit: ["Credit for a later bill", "পরের বিলের জন্য জমা"],
  signCustomer: ["Signature of the customer", "ক্রেতার স্বাক্ষর"],
  signShop: ["Signature for the shop", "দোকানের পক্ষে স্বাক্ষর"],
  thanks: ["Thank you!", "ধন্যবাদ!"],
} as const satisfies Record<string, readonly [string, string]>;

export type PaperWord = keyof typeof WORDS;

export interface PaperText {
  word: (key: PaperWord) => string;
  /** A name that may have no Bangla form. */
  name: (en: string, bn: string | null) => string;
  /** "bKash 8XK2", and the day when it was not the day of the paper. */
  money: (part: PaperMoney, paperDay: string) => string;
}

export function paperText(language: PrintLanguage): PaperText {
  const name = (en: string, bn: string | null) => {
    if (language === "en" || !bn || bn === en) return en;
    return language === "bn" ? bn : `${en} / ${bn}`;
  };
  return {
    word: (key) => name(WORDS[key][0], WORDS[key][1]),
    name,
    money: (part, paperDay) =>
      name(part.name, part.name_bn) +
      (part.reference ? ` ${part.reference}` : "") +
      (part.day === paperDay ? "" : `, ${paperDate(part.day)}`),
  };
}

/** "02/01/2027": the same in both languages. */
export const paperDate = (day: string) => day.split("-").reverse().join("/");

export const paperMoment = (moment: string) =>
  new Date(moment).toLocaleString("en-GB", {
    timeZone: "Asia/Dhaka",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
