import type { BookEntry, BookGroup } from "@/types/api";

export const GROUP_LABEL: Record<BookGroup, string> = {
  cash: "All cash (drawers and safe)",
  wallet: "All mobile wallets",
  bank: "All bank and other accounts",
};

const KIND_LABEL: Record<string, string> = {
  customer_payment: "Customer payment",
  customer_refund: "Money given back",
  vendor_payment: "Supplier payment",
  vendor_advance: "Supplier advance",
  expense: "Expense",
  bank_transaction: "Deposit, withdrawal or transfer",
  drawer_session: "Drawer opened or closed",
  manual_journal: "Journal entry",
  opening_balance: "Opening balance",
  purchase_return: "Purchase return",
  fixed_asset: "Fixed asset",
  reversal: "Undone",
};

/** In the book of all cash a drawer only changes the total when its count was wrong. */
export function kindLabel(kind: string, together = false): string {
  if (together && kind === "drawer_session") return "Difference at closing";
  const text = KIND_LABEL[kind] ?? kind.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function entryLabel(entry: BookEntry, together: boolean): string {
  return entry.undoes
    ? `Undone: ${kindLabel(entry.undoes, together).toLowerCase()}`
    : kindLabel(entry.source_type, together);
}

export function entryNote(entry: BookEntry, together: boolean): string | null {
  if (!together || entry.source_type !== "drawer_session") return entry.note;
  return Number(entry.money_out) ? "Cash was missing" : "There was too much cash";
}

/** Bill numbers say more than the number of the payment. */
export function documentText(entry: BookEntry): string {
  return entry.bills.length > 0 ? entry.bills.join(", ") : (entry.document ?? entry.entry_number);
}

/** 2027-01-02 as 02/01/2027. */
export function dayLabel(day: string): string {
  return day.split("-").reverse().join("/");
}

export function periodLabel(from: string, to: string): string {
  return from === to ? dayLabel(from) : `${dayLabel(from)} to ${dayLabel(to)}`;
}

export function timeLabel(value: string): string {
  return new Date(value).toLocaleTimeString("en-GB", {
    timeZone: "Asia/Dhaka",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** A day moved by `days`; both as YYYY-MM-DD. */
export function moveDay(day: string, days: number): string {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}
