import { useState } from "react";

/** Values of one column as shown on the screen; the first line of a cell counts. */

const EMPTY = new Set(["", "-", "—", "–", "..."]);
const NUMBER = /^([-+−]?)\s*(?:\p{Sc}|Tk|BDT)?\s*([-−]?)([\d,]*\.?\d+)\s*(?:%|[A-Za-z]{1,12})?$/u;
const DAY = /^\d{1,2} [A-Z][a-z]{2,8} \d{4}/;

function toNumber(text: string): number | null {
  const match = NUMBER.exec(text);
  if (!match) return null;
  const value = Number(match[3].replace(/,/g, ""));
  return match[1] === "-" || match[1] === "−" || match[2] ? -value : value;
}

function toDay(text: string): number | null {
  const time = DAY.test(text) ? Date.parse(text) : NaN;
  return Number.isNaN(time) ? null : time;
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** Row positions in sorted order. Empty cells stay at the end, equal ones keep their order. */
export function sortedPositions(texts: string[], descending: boolean): number[] {
  const values = texts.map((text) => text.trim());
  const filled = values.filter((v) => !EMPTY.has(v));
  const read = [toNumber, toDay].find((parse) => filled.every((v) => parse(v) !== null));
  const keys = read ? values.map(read) : null;
  const sign = descending ? -1 : 1;
  return values
    .map((_, i) => i)
    .sort((a, b) => {
      const emptyA = EMPTY.has(values[a]);
      const emptyB = EMPTY.has(values[b]);
      if (emptyA || emptyB) return Number(emptyA) - Number(emptyB) || a - b;
      const order = keys
        ? (keys[a] as number) - (keys[b] as number)
        : collator.compare(values[a], values[b]);
      return order * sign || a - b;
    });
}

export interface ServerSort {
  /** Column key, or "" for the usual order of the list. */
  by: string;
  descending: boolean;
  toggle: (key: string) => void;
  /** Value for the `sort` parameter: "sku", "-sku" or "". */
  param: string;
}

/** Sorting of a list that arrives page by page. `onChange`: go back to the first page. */
export function useServerSort(onChange: () => void): ServerSort {
  const [param, setParam] = useState("");
  const descending = param.startsWith("-");
  const by = descending ? param.slice(1) : param;
  const toggle = (key: string) => {
    setParam(by !== key ? key : descending ? "" : `-${key}`);
    onChange();
  };
  return { by, descending, toggle, param };
}
