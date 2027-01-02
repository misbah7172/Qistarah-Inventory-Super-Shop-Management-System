import type { CounterBillDetail } from "@/types/api";

/** Goods of an old bill that come back, chosen at the counter. */
export interface ReturnPick {
  bill: CounterBillDetail;
  reason: string;
  goods: { lineId: string; name: string; quantity: string; isGood: boolean }[];
  /** For the server. */
  lines: Record<string, unknown>[];
}
